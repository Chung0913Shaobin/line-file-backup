"""Durable polling of selected server chats; independent of the desktop client."""
from __future__ import annotations

import json
import shutil
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path

from . import __version__
from .background import MID, ServiceError, created_ms, is_incoming, public_error
from .identity import canonical_mid
from .core import BackupStore, BackupWriter, Cancelled, append_manifest


DATABASE = 'background_backups.sqlite3'


class NetworkStore(BackupStore):
    def __init__(self, path: Path, vault):
        super().__init__(path)
        self.vault = vault
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS message_queue (
                chat_key TEXT NOT NULL, message_key TEXT NOT NULL, payload BLOB NOT NULL,
                PRIMARY KEY(chat_key,message_key));
            CREATE TABLE IF NOT EXISTS checkpoints (
                chat_key TEXT PRIMARY KEY, last_id TEXT, updated_at TEXT NOT NULL);
        ''')
        self.db.commit()

    def anchor(self, key):
        row = self.db.execute('SELECT last_id FROM checkpoints WHERE chat_key=?',(key,)).fetchone()
        return (row is not None,row['last_id'] if row else None)

    def checkpoint(self,key,last_id):
        self.db.execute('INSERT INTO checkpoints VALUES (?,?,?) ON CONFLICT(chat_key) DO UPDATE '
                        'SET last_id=excluded.last_id,updated_at=excluded.updated_at',
                        (key,last_id,datetime.now().astimezone().isoformat()))
        self.db.commit()

    def enqueue(self,key,name,message,ignore=False):
        message_key = 'id:'+str(message['id'])
        existing = self.get(key,message_key)
        if existing and existing['status']=='success':
            return False
        # Persist raw selected file messages, including sealed metadata, under DPAPI.
        sealed = self.vault.seal(message)
        filename = (message.get('contentMetadata') or {}).get('FILE_NAME') or '等待解密的檔案'
        now = datetime.now().astimezone().isoformat()
        with self.db:
            self.db.execute('INSERT OR IGNORE INTO jobs '
                            '(chat_key,message_key,chat_name,filename,status,updated_at) VALUES (?,?,?,?,?,?)',
                            (key,message_key,name,filename,'ignored' if ignore else 'pending',now))
            if not ignore:
                self.db.execute("UPDATE jobs SET status='pending' WHERE chat_key=? AND message_key=? AND status='ignored'",
                                (key,message_key))
            self.db.execute('INSERT OR IGNORE INTO message_queue VALUES (?,?,?)',(key,message_key,sealed))
        return existing is None

    def ready(self,keys):
        now = time.time()
        for key in keys:
            yield from self.db.execute("SELECT j.*,q.payload FROM jobs j JOIN message_queue q USING(chat_key,message_key) "
                        "WHERE j.chat_key=? AND j.status NOT IN ('success','ignored') AND j.retry_after<=? "
                        "ORDER BY j.updated_at LIMIT 100",(key,now)).fetchall()

    def completed(self,key,message_key,result):
        self.success(key,message_key,result)
        self.db.execute('DELETE FROM message_queue WHERE chat_key=? AND message_key=?',(key,message_key))
        self.db.commit()


class BackgroundEngine:
    def __init__(self,settings,data,client,stop: threading.Event,emit):
        self.settings,self.data,self.client,self.stop,self.emit = settings,data,client,stop,emit
        self.notices = {}

    def notice(self,key,message,warning=False):
        if self.notices.get(key)!=message:
            self.notices[key]=message
            self.emit('warning' if warning else 'activity',message)

    def run(self,once=False):
        self.settings.validate(background=True)
        if any(not MID.fullmatch(chat.automation_id) for chat in self.settings.chats):
            raise ServiceError('背景版使用穩定聊天室 ID。請先登入，按「讀取聊天室」並重新勾選；舊版名稱不會直接套用。')
        root = Path(self.settings.backup_root).expanduser()
        root.mkdir(parents=True,exist_ok=True)
        probe = root / ('.寫入測試_'+uuid.uuid4().hex)
        with probe.open('xb') as stream:
            stream.write(b'LINE background backup')
        probe.unlink()
        profile = self.client.connect()
        self.emit('account',profile)
        own_mid = profile['mid']
        if self.settings.account_mid and canonical_mid(self.settings.account_mid)!=canonical_mid(own_mid):
            raise ServiceError('登入帳號已變更，請重新讀取聊天室並勾選後再開始。')
        selected = {f'{own_mid}:{chat.key}':chat for chat in self.settings.chats}
        store = NetworkStore(self.data/DATABASE,self.client.vault)
        writer = BackupWriter(root,store)
        started_ms = int(time.time()*1000)
        try:
            self.emit('activity',f'背景接收 v{__version__} 已啟動；不開啟聊天室、不檢查鍵鼠閒置、不操作 LINE 視窗。')
            while not self.stop.is_set():
                began = time.monotonic()
                scanned = 0
                for key,chat in selected.items():
                    if self.stop.is_set():
                        break
                    try:
                        initialized,anchor = store.anchor(key)
                        snapshot = self.client.snapshot(chat.key,anchor,self.settings.recent_count,self.settings.max_history_pages)
                        for message in snapshot.messages:
                            if not is_incoming(message,chat.key,own_mid) or int(message.get('contentType') or 0)!=14:
                                continue
                            previous = store.get(key,'id:'+str(message['id']))
                            ignore = (not self.settings.include_existing and
                                      ((not initialized and created_ms(message)<started_ms) or
                                       (previous is not None and previous['status']=='ignored')))
                            fresh = store.enqueue(key,chat.name,message,ignore)
                            if fresh:
                                self.notice(key+':'+str(message['id']),
                                    f'{"既有檔案略過" if ignore else "收到檔案，已排入備份"}｜{chat.name}')
                        if snapshot.complete:
                            # Only advance after every selected file is durably queued.
                            store.checkpoint(key,snapshot.newest_id)
                        if snapshot.warning:
                            self.notice('history:'+key,f'{chat.name}｜{snapshot.warning}')
                        scanned += 1
                        self.notices.pop('scan:'+key,None)
                    except Cancelled:
                        raise
                    except Exception as exc:
                        self.notice('scan:'+key,f'背景讀取等待｜{chat.name}｜{public_error(exc)}',warning=True)
                for row in store.ready(selected):
                    if self.stop.is_set():
                        break
                    key,message_key = row['chat_key'],row['message_key']
                    chat = selected[key]
                    staging = self.data/'downloads'/uuid.uuid4().hex
                    try:
                        message = self.client.vault.open(row['payload'])
                        item = self.client.attachment(message,chat.key)
                        if item is None:
                            raise ServiceError('待處理訊息與目前選定的接收方向不符。')
                        store.db.execute('UPDATE jobs SET filename=? WHERE chat_key=? AND message_key=?',
                                         (item.filename,key,message_key))
                        store.db.commit()
                        self.emit('status',f'正在背景備份：{chat.name}｜{item.filename}')
                        source = self.client.download(item,staging)
                        result = writer.write(key,chat.name,item,source,cancelled=self.stop.is_set)
                        store.completed(key,message_key,result)
                        try:
                            append_manifest(root,result)
                        except OSError:
                            self.emit('warning','檔案已備份；文字紀錄暫時無法寫入，SQLite 紀錄已保留。')
                        self.emit('backup',result)
                        self.notices.pop('download:'+key+message_key,None)
                    except Cancelled:
                        raise
                    except Exception as exc:
                        reason = public_error(exc)
                        store.failed(key,message_key,reason)
                        self.notice('download:'+key+message_key,f'尚未備份，稍後重試｜{chat.name}｜{reason}',warning=True)
                    finally:
                        shutil.rmtree(staging,ignore_errors=True)
                self.emit('history',store.recent())
                self.emit('status',f'背景接收中 · 本輪讀取 {scanned}/{len(selected)} 個聊天室 · 未完成 {store.pending_count()} 份')
                if once:
                    break
                self.stop.wait(max(.2,self.settings.poll_seconds-(time.monotonic()-began)))
        except Cancelled:
            pass
        finally:
            store.close()
