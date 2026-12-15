"""Background receiver UI. Setup dialogs are opened only by the user's actions."""
from __future__ import annotations

import copy
import importlib.metadata
import json
import os
import queue
import shutil
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from . import __version__
from .background import BackgroundClient, MID, public_error
from .config import Chat
from .core import BackupStore, Cancelled
from .engine import BackupEngine, DemoAdapter
from .gui import BackupApp as LegacyWindow
from .appearance import BackgroundView
from .sync import BackgroundEngine, DATABASE
from .vault import SESSION_FILE
from .identity import canonical_mid, read_identity_diagnostic


class BackupApp(BackgroundView,LegacyWindow):
    def __init__(self,data,demo=False,client_factory=BackgroundClient):
        self.extra_events = queue.Queue()
        self.client_factory = client_factory
        self.login_window = None
        self.qr_canvas = None
        self.pin_label = None
        super().__init__(data,demo)
        self.title(f'LINE 背景檔案備份 v{__version__}'+(' · 示範模式' if demo else ''))
        if not demo and any(not MID.fullmatch(c.automation_id) for c in self.chats):
            self._log('舊版聊天室只記錄名稱。請先登入備份服務，再讀取聊天室並重新勾選。')
        if (not demo and self.settings.auto_start and self.settings.chats
                and all(MID.fullmatch(c.automation_id) for c in self.settings.chats)
                and (data/'private'/SESSION_FILE).exists()):
            self.after(700,self._start)

    def _collect(self,validate=False):
        result = copy.deepcopy(self.settings)
        result.backup_root = str(Path(self.root_var.get()).expanduser())
        result.poll_seconds = float(self.poll_var.get())
        result.include_existing = self.existing_var.get()
        result.notify = self.notify_var.get()
        result.allow_chat_switching = False
        result.auto_start = self.auto_start_var.get()
        result.chats = [chat for chat in self.chats if chat.key in self.checked]
        if validate:
            result.validate(background=not self.demo)
        return result

    def _set_busy(self,busy,monitoring=False):
        self.busy,self.monitoring = busy,monitoring
        for widget in (self.start_button,self.path_entry,self.poll_entry,self.login_button,self.chats_button,
                       *self.setup_controls):
            widget.configure(state='disabled' if busy else 'normal')
        self.stop_button.configure(state='normal' if busy else 'disabled')

    def _add_chat(self):
        if self.busy:
            return
        value = simpledialog.askstring('加入聊天室','輸入完整聊天室 ID（u、c 或 r 開頭）：',parent=self)
        if value:
            value = canonical_mid(value)
            if not value:
                messagebox.showerror('ID 格式不符','請使用「讀取聊天室」取得的穩定 ID。')
                return
            if value not in {c.key for c in self.chats}:
                self.chats.append(Chat(value,value))
            self.checked.add(value)
            self._render_chats()

    def _task(self,operation,argument=None):
        if self.busy:
            return
        if self.demo and operation!='monitor':
            self._log('示範模式不連接帳號；請啟動正式背景版以登入。')
            return
        self.stop_event.clear()
        self.operation_error = False
        self._set_busy(True,operation=='monitor')
        self.badge_var.set('背景接收中' if operation=='monitor' else '連線中')
        if operation=='login':
            self._login_dialog()
        def emit(kind,value):
            (self.extra_events if kind in ('qr','pin','account') else self.events).put((kind,value))
        def work():
            client = None
            try:
                if self.demo:
                    BackupEngine(copy.deepcopy(self.settings),self.data,DemoAdapter(),self.stop_event,emit).run()
                    return
                client = self.client_factory(self.data,self.stop_event.is_set)
                if operation=='login':
                    emit('account',client.login(lambda url:emit('qr',url),lambda pin:emit('pin',pin)))
                elif operation=='chats':
                    chats = client.list_chats()
                    emit('account',{'mid':client.own_mid,'display_name':'已連接 LINE 帳號'})
                    emit('chats',chats)
                elif operation=='probe':
                    account = client.connect()
                    emit('account',account)
                    emit('diagnostic',json.dumps({'version':__version__,'mode':'background-network',
                        'connected':True,'requires_idle':False,'requires_open_chat':False},ensure_ascii=False,indent=2))
                elif operation=='monitor':
                    BackgroundEngine(copy.deepcopy(self.settings),self.data,client,self.stop_event,emit).run()
            except Cancelled:
                pass
            except Exception as exc:
                # Do not dump SDK exception bodies or login material to logs.
                emit('warning',public_error(exc))
                emit('diagnostic',public_error(exc))
                self.operation_error = True
            finally:
                if client is not None:
                    try:
                        client.close()
                    except Exception:
                        pass
                self.extra_events.put(('login_finished',None))
                self.events.put(('finished',operation))
        self.worker = threading.Thread(target=work,daemon=True)
        self.worker.start()

    def _login_dialog(self):
        window = tk.Toplevel(self)
        window.title('登入 LINE 備份服務')
        window.configure(bg=self.BG)
        height = min(700,self.winfo_screenheight()-60)
        window.geometry(f'460x{height}')
        window.resizable(False,False)
        body = ttk.Frame(window,padding=24)
        body.pack(fill='both',expand=True)
        ttk.Label(body,text='連接你的 LINE',font=(self.ui_font,18,'bold')).pack(anchor='w')
        ttk.Label(body,text='用手機 LINE 掃碼，依手機提示確認登入。',
                  style='Sub.TLabel',wraplength=410).pack(anchor='w',pady=(8,15))
        card = ttk.Frame(body,style='Card.TFrame',padding=10)
        card.pack(fill='x')
        self.qr_size = max(230,min(340,height-320))
        self.qr_canvas = tk.Canvas(card,width=self.qr_size,height=self.qr_size,bg='white',highlightthickness=0)
        self.qr_canvas.pack()
        self.qr_canvas.create_text(self.qr_size//2,self.qr_size//2,text='正在取得登入 QR Code…')
        self.pin_label = ttk.Label(body,text='請依手機提示確認登入',wraplength=410,style='Sub.TLabel')
        self.pin_label.pack(anchor='w',pady=(12,10))
        def cancel():
            self.stop_event.set()
            window.destroy()
            self.login_window = None
        window.protocol('WM_DELETE_WINDOW',cancel)
        ttk.Button(body,text='取消登入',command=cancel).pack(anchor='e')
        self.login_window = window

    def _drain(self):
        for _ in range(100):
            try:
                event,value = self.extra_events.get_nowait()
            except queue.Empty:
                break
            if event=='qr' and self.login_window is not None:
                import qrcode
                qr = qrcode.QRCode(border=4)
                qr.add_data(value)
                qr.make(fit=True)
                matrix = qr.get_matrix()
                unit = max(1,self.qr_size//len(matrix))
                size = len(matrix)*unit
                offset = (self.qr_size-size)//2
                self.qr_canvas.delete('all')
                for y,row in enumerate(matrix):
                    for x,black in enumerate(row):
                        if black:
                            self.qr_canvas.create_rectangle(offset+x*unit,offset+y*unit,
                                offset+(x+1)*unit,offset+(y+1)*unit,fill='black',outline='')
            elif event=='pin' and self.login_window is not None:
                self.pin_label.configure(text=f'請在手機確認驗證碼：{value}')
            elif event=='account':
                old = canonical_mid(self.settings.account_mid)
                mid = value['mid']
                if old and old!=mid:
                    self.chats,self.checked = [],set()
                    self.settings.chats = []
                    self._render_chats()
                    self._log('登入帳號已變更，請重新讀取聊天室並勾選。')
                self.settings.account_mid = mid
                self.settings.save(self.settings_path)
                self.account_var.set('已連接：'+value['display_name'])
                # Old display-name selections cannot silently become new-ID selections.
                stale = {c.key for c in self.chats if not MID.fullmatch(c.automation_id)}
                self.checked.difference_update(stale)
                self.chats = [c for c in self.chats if c.key not in stale]
            elif event=='login_finished' and self.login_window is not None:
                self.login_window.destroy()
                self.login_window = None
        super()._drain()

    def _load_history(self):
        database = self.data/('backups.sqlite3' if self.demo else DATABASE)
        store = BackupStore(database)
        try:
            self._render_history(store.recent())
        finally:
            store.close()

    def _close(self):
        if self.worker is None or not self.worker.is_alive():
            for task in self.tk.call('after','info'):
                self.after_cancel(task)
        super()._close()

    def _export_history(self):
        path = filedialog.asksaveasfilename(title='匯出備份紀錄',defaultextension='.json',
                    initialfile='LINE背景備份紀錄.json',filetypes=[('JSON','*.json')])
        if path:
            store = BackupStore(self.data/('backups.sqlite3' if self.demo else DATABASE))
            try:
                Path(path).write_text(json.dumps(store.recent(1000000),ensure_ascii=False,indent=2),encoding='utf-8')
                self._log('備份紀錄已匯出：'+str(path))
            finally:
                store.close()

    def _export_diagnostic(self):
        path = filedialog.asksaveasfilename(title='匯出背景連線診斷',defaultextension='.json',
                    initialfile='LINE背景連線診斷.json',filetypes=[('JSON','*.json')])
        if path:
            try:
                version = importlib.metadata.version('okline')
            except importlib.metadata.PackageNotFoundError:
                version = '尚未安裝'
            report = {'version':__version__,'mode':'background-network','sdk_version':version,
                'node_available':bool(shutil.which('node')),
                'saved_login':(self.data/'private'/SESSION_FILE).exists(),
                'selected_chat_count':len(self.checked),'requires_idle':False,'requires_open_chat':False}
            report['account_identity'] = read_identity_diagnostic(self.data)
            Path(path).write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
            self._diagnostic(json.dumps(report,ensure_ascii=False,indent=2))
            self._log('連線診斷已匯出：'+str(path))
