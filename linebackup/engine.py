from __future__ import annotations

import json
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Callable

from .config import Settings
from . import __version__
from .core import BackupStore, BackupWriter, Cancelled, ObservationDeferred, append_manifest


class BackupEngine:
    def __init__(self, settings: Settings, data: Path, adapter, stop: threading.Event,
                 emit: Callable[[str, object], None]):
        self.settings = settings
        self.data = data
        self.adapter = adapter
        self.stop = stop
        self.emit = emit
        self.initialized = set()
        self.last_error = {}
        self.adapter_warnings_seen = set()
        self.wait_reasons = {}

    def run(self, once=False) -> None:
        self.settings.validate()
        root = Path(self.settings.backup_root).expanduser()
        root.mkdir(parents=True, exist_ok=True)
        # An actual exclusive probe catches inaccessible destinations before LINE is touched.
        probe = root / (".寫入測試_" + uuid.uuid4().hex)
        try:
            with probe.open("xb") as out:
                out.write(b"LINE backup destination check")
        finally:
            probe.unlink(missing_ok=True)
        store = BackupStore(self.data / "backups.sqlite3")
        writer = BackupWriter(root, store)
        try:
            self.emit("status", "正在偵測指定聊天室")
            self.emit("activity", f"開始偵測 v{__version__}；檔案辨識、等待與備份結果會分別記錄。")
            if not self.settings.allow_chat_switching:
                self.emit("activity", "安靜模式：只讀已開啟且勾選的聊天室，不自動切換或捲動；未開啟的聊天室會等待。")
            while not self.stop.is_set():
                cycle_started = time.monotonic()
                observed_count = 0
                background_count = 0
                for chat in self.settings.chats:
                    if self.stop.is_set():
                        break
                    try:
                        self.emit("status", f"偵測中：{chat.name}")
                        attachments = self.adapter.scan(chat)
                        observed_count += 1
                        observation = getattr(self.adapter, "last_observation", {})
                        if observation.get("window_state") in ("minimized", "hidden"):
                            background_count += 1
                            refresh = ("曾觀察到快照內容變動，仍不保證即時更新" if observation.get("background_change_observed")
                                       else "新訊息更新尚未驗證")
                            self._wait_notice("view:"+chat.key, f"背景唯讀｜{chat.name}｜{observation['loaded_rows']} 筆已載入訊息｜{refresh}；不還原視窗")
                        else:
                            self.wait_reasons.pop("view:"+chat.key, None)
                        self.wait_reasons.pop(chat.key, None)
                        first_scan = chat.key not in self.initialized
                        for message in getattr(self.adapter, "warnings", []):
                            if message not in self.adapter_warnings_seen:
                                self.adapter_warnings_seen.add(message)
                                self.emit("warning", message)
                        for item in attachments:
                            existing = store.get(chat.key, item.key)
                            if existing is None:
                                self.emit("activity",f"辨識到檔案｜{chat.name}｜{item.filename}")
                                store.discover(chat.key, chat.name, item,
                                               ignore=first_scan and not self.settings.include_existing)
                            elif existing["status"] == "ignored" and self.settings.include_existing:
                                store.discover(chat.key, chat.name, item)
                            row = store.get(chat.key,item.key)
                            if first_scan and row and row["status"]=="ignored":
                                self._wait_notice("ignored:"+chat.key+":"+item.key,
                                    f"略過首次掃描的既有檔案｜{item.filename}｜若要備份，請停止後勾選「也備份首次掃描的既有檔案」再開始。")
                            if not store.retry_ready(chat.key, item.key):
                                continue
                            self.emit("activity", f"準備下載｜{chat.name}｜{item.filename}")
                            staging = self.data / "downloads" / uuid.uuid4().hex
                            try:
                                source = self.adapter.download(chat, item, staging, self.settings.download_timeout)
                                result = writer.write(chat.key, chat.name, item, source, cancelled=self.stop.is_set)
                                store.success(chat.key, item.key, result)
                            except Cancelled:
                                raise
                            except ObservationDeferred as exc:
                                store.defer(chat.key, item.key, str(exc))
                                self._wait_notice(chat.key+":"+item.key, f"下載等待｜{chat.name}｜{item.filename}｜{exc}")
                                continue
                            except Exception as exc:
                                message = str(exc)
                                diagnostic = getattr(self.adapter,"last_download_diagnostic",None)
                                if diagnostic:
                                    try:
                                        target = self.data / "LINE下載診斷.json"
                                        report = {"app_version":__version__,"chat":chat.name,"filename":item.filename,
                                                  "error":message,"menu":diagnostic}
                                        target.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
                                        message += f"；下載診斷：{target}"
                                    except OSError as diagnostic_error:
                                        message += f"；下載診斷寫入失敗：{diagnostic_error}"
                                store.failed(chat.key, item.key, message)
                                self._warn(chat.key + ":" + item.key, f"尚未備份｜{chat.name}｜{item.filename}｜{message}")
                                continue
                            finally:
                                # Remove only the unique temporary directory owned by this job.
                                # A Windows sharing lock may retain a failed partial file for diagnosis.
                                shutil.rmtree(staging, ignore_errors=True)
                            try:
                                append_manifest(root, result)
                            except OSError as exc:
                                self._warn("manifest", f"檔案已備份，但文字紀錄暫時無法寫入：{exc}")
                            self.emit("backup", result)
                            self.emit("history", store.recent())
                        self.initialized.add(chat.key)
                        pending = store.pending_count()
                        if pending:
                            self._wait_notice("pending", f"尚有 {pending} 份檔案未完成，請查看備份紀錄；處理時需要原訊息仍可讀取。")
                    except Cancelled:
                        return
                    except ObservationDeferred as exc:
                        self._wait_notice(chat.key, str(exc))
                    except Exception as exc:
                        self._warn(chat.key, f"偵測暫停｜{chat.name}｜{exc}")
                self.emit("history", store.recent())
                elapsed = time.monotonic() - cycle_started
                background_note = f" · {background_count} 個為最小化／隱藏唯讀快照，更新狀態請看紀錄" if background_count else ""
                self.emit("status", f"本輪完成掃描 {observed_count}/{len(self.settings.chats)} 個聊天室{background_note} · 未完成原因請看紀錄 · 花費 {elapsed:.1f} 秒")
                if once:
                    break
                self.stop.wait(max(.2, self.settings.poll_seconds - elapsed))
        finally:
            store.close()

    def _warn(self, key: str, message: str) -> None:
        now = time.monotonic()
        if now - self.last_error.get(key, -1000) >= 60:
            self.last_error[key] = now
            self.emit("warning", message)

    def _wait_notice(self, key: str, message: str) -> None:
        self.emit("status", message)
        if self.wait_reasons.get(key) != message:
            self.wait_reasons[key] = message
            self.emit("activity", message)


class DemoAdapter:
    """Creates real sample backup files, without accessing LINE."""
    warnings = []

    def __init__(self):
        from .core import Attachment
        self.started = time.monotonic()
        self.items = []
        self.Attachment = Attachment

    def scan(self, chat):
        if time.monotonic() - self.started > 6 and not self.items:
            data = "這是一份示範文件。\n正式模式只備份你勾選的 LINE 聊天室檔案。\n".encode("utf-8")
            self.items = [self.Attachment("demo:" + uuid.uuid4().hex, "備份功能測試.txt",
                                          "示範檔案", len(data), data)]
        return self.items

    def download(self, chat, item, target_dir, timeout):
        target_dir.mkdir(parents=True, exist_ok=True)
        path = target_dir / item.filename
        path.write_bytes(item.control)
        return path
