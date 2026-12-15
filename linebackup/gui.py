from __future__ import annotations

import copy
import json
import logging
import os
import queue
import threading
import tkinter as tk
from dataclasses import asdict
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from tkinter.scrolledtext import ScrolledText

from . import __version__
from .config import Chat, Settings, documents_directory
from .core import BackupStore, Cancelled
from .engine import BackupEngine, DemoAdapter


class BackupApp(tk.Tk):
    BG = "#f3f7f5"
    INK = "#18372b"
    GREEN = "#06a94f"

    def __init__(self, data: Path, demo=False):
        super().__init__()
        self.data, self.demo = data, demo
        self.settings_path = data / "settings.json"
        self.title(f"LINE 檔案自動備份 v{__version__}" + (" · 示範模式" if demo else ""))
        self.geometry("1100x900")
        self.minsize(980, 820)
        self.configure(bg=self.BG)
        self.events = queue.Queue()
        self.stop_event = threading.Event()
        self.busy = False
        self.monitoring = False
        self.worker = None
        self.inspection = None
        self.toast_queue = queue.Queue()
        self.logger = logging.getLogger("linebackup." + str(id(self)))
        self.logger.setLevel(logging.INFO)
        handler = RotatingFileHandler(data / "程式紀錄.log", maxBytes=2_000_000,
                                      backupCount=3, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        self.logger.addHandler(handler)
        initial_error = None
        try:
            self.settings = Settings.load(self.settings_path)
        except Exception as exc:
            self.settings = Settings()
            initial_error = f"無法讀取原有設定，請重新設定：{exc}"
        if demo and not self.settings_path.exists():
            self.settings.backup_root = str(documents_directory() / "LINE備份_示範")
            self.settings.chats = [Chat("範例私人聊天室"), Chat("研究討論群")]
        self.chats = list(self.settings.chats)
        self.checked = {c.key for c in self.settings.chats}
        self.root_var = tk.StringVar(value=self.settings.backup_root)
        self.poll_var = tk.StringVar(value=str(self.settings.poll_seconds).removesuffix(".0"))
        self.existing_var = tk.BooleanVar(value=self.settings.include_existing)
        self.notify_var = tk.BooleanVar(value=self.settings.notify)
        self.switch_var = tk.BooleanVar(value=self.settings.allow_chat_switching)
        self.status_var = tk.StringVar(value="示範模式：不會連接 LINE" if demo else "尚未開始")
        self.badge_var = tk.StringVar(value="示範" if demo else "待命")
        self._style()
        self._layout()
        self._render_chats()
        self._load_history()
        self.logger.info("Program v%s; module=%s",__version__,Path(__file__).resolve())
        self._log(f"程式已啟動 v{__version__}；請確認使用此版本測試檔案備份。")
        threading.Thread(target=self._toast_worker, daemon=True).start()
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.after(100, self._drain)
        if initial_error:
            self.after(200, lambda: messagebox.showerror("設定讀取問題", initial_error))

    def _style(self):
        style = ttk.Style(self)
        style.theme_use("clam")
        font = "Microsoft JhengHei UI" if os.name == "nt" else "Noto Sans CJK TC"
        self.option_add("*Font", (font, 10))
        style.configure("TFrame", background=self.BG)
        style.configure("TLabel", background=self.BG, foreground=self.INK, font=(font, 10))
        style.configure("Title.TLabel", font=(font, 23, "bold"))
        style.configure("Sub.TLabel", foreground="#657a6f")
        style.configure("TButton", padding=(12, 7), font=(font, 10))
        style.configure("Go.TButton", background=self.GREEN, foreground="white", font=(font, 11, "bold"))
        style.map("Go.TButton", background=[("active", "#068e43"), ("disabled", "#b1c6ba")])
        style.configure("Treeview", rowheight=31, font=(font, 10), borderwidth=0,
                        background="white", fieldbackground="white", foreground=self.INK)
        style.configure("Treeview.Heading", font=(font, 10, "bold"), padding=7)
        style.configure("TNotebook", background=self.BG, borderwidth=0)
        style.configure("TNotebook.Tab", padding=(18, 9), font=(font, 10))
        style.configure("TCheckbutton", background=self.BG, font=(font, 10))

    def _layout(self):
        outer = ttk.Frame(self, padding=24)
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(2, weight=1)
        heading = ttk.Frame(outer)
        heading.grid(row=0, column=0, sticky="ew", pady=(0, 14))
        ttk.Label(heading, text="LINE 檔案自動備份", style="Title.TLabel").pack(side="left")
        tk.Label(heading, textvariable=self.badge_var, bg="#d9f6e6", fg="#067e3b",
                 padx=14, pady=6).pack(side="right", padx=4)
        ttk.Label(outer, text="指定聊天室，自動保存檔案。每一份備份都有檔名、位置與紀錄。",
                  style="Sub.TLabel").grid(row=1, column=0, sticky="w", pady=(0, 16))
        notebook = ttk.Notebook(outer)
        notebook.grid(row=2, column=0, sticky="nsew")
        setup = ttk.Frame(notebook, padding=18)
        history = ttk.Frame(notebook, padding=18)
        compatibility = ttk.Frame(notebook, padding=18)
        notebook.add(setup, text="備份設定")
        notebook.add(history, text="備份紀錄")
        notebook.add(compatibility, text="相容性檢查")

        ttk.Label(setup, text="1  選擇備份位置").pack(anchor="w", pady=(0, 8))
        row = ttk.Frame(setup)
        row.pack(fill="x")
        self.path_entry = ttk.Entry(row, textvariable=self.root_var)
        self.path_entry.pack(side="left", fill="x", expand=True)
        ttk.Button(row, text="選擇資料夾", command=self._browse).pack(side="left", padx=(8, 0))
        ttk.Label(setup, text="預設為 Windows「文件」；自動建立：日期／聊天室／檔案",
                  style="Sub.TLabel").pack(anchor="w", pady=(5, 14))

        row = ttk.Frame(setup)
        row.pack(fill="x", pady=(0, 8))
        ttk.Label(row, text="2  勾選要偵測的私人或群組聊天室").pack(side="left")
        ttk.Button(row, text="偵測聊天室", command=self._scan_chats).pack(side="right")
        self.chat_tree = ttk.Treeview(setup, columns=("on", "name"), show="headings", height=5,
                                     selectmode="browse")
        self.chat_tree.heading("on", text="備份")
        self.chat_tree.heading("name", text="聊天室名稱")
        self.chat_tree.column("on", width=65, stretch=False, anchor="center")
        self.chat_tree.column("name", width=670)
        self.chat_tree.pack(fill="both", expand=True)
        self.chat_tree.bind("<ButtonRelease-1>", self._toggle_chat)
        row = ttk.Frame(setup)
        row.pack(fill="x", pady=(6, 12))
        ttk.Button(row, text="全部勾選", command=lambda: self._select_all(True)).pack(side="left")
        ttk.Button(row, text="全部取消", command=lambda: self._select_all(False)).pack(side="left", padx=6)
        ttk.Button(row, text="輸入聊天室名稱", command=self._add_chat).pack(side="left")
        ttk.Label(row, text="點選列表切換勾選；未勾選的聊天室不會下載。", style="Sub.TLabel").pack(side="right")
        prefs = ttk.Frame(setup)
        prefs.pack(fill="x", pady=(0, 8))
        ttk.Label(prefs, text="輪詢間隔").pack(side="left")
        self.poll_entry = ttk.Spinbox(prefs, from_=2, to=300, width=5, textvariable=self.poll_var)
        self.poll_entry.pack(side="left", padx=8)
        ttk.Label(prefs, text="秒（多個聊天室會依序處理）").pack(side="left")
        ttk.Checkbutton(prefs, text="備份完成時通知", variable=self.notify_var).pack(side="right")
        ttk.Checkbutton(setup, text="也備份首次掃描時，LINE 目前已載入的既有檔案", variable=self.existing_var).pack(anchor="w")
        self.switch_check = ttk.Checkbutton(setup,
            text=f"允許切換其他聊天室（會影響 LINE 畫面；僅在 LINE 位於前景且閒置 {self.settings.interaction_idle_seconds:g} 秒時執行）",
            variable=self.switch_var)
        self.switch_check.pack(anchor="w", pady=(5, 0))
        ttk.Label(setup, text="安靜模式只讀已開啟聊天室；LINE 最小化後也嘗試背景讀取，不還原、不切換、不捲動。\n最小化時訊息是否持續更新需實測；下載需等 LINE 還原、位於前景且閒置後才操作。",
                  style="Sub.TLabel", wraplength=850).pack(anchor="w", pady=(10, 0))
        if self.demo:
            ttk.Label(setup, text="示範模式會在開始約 6 秒後產生範例檔案，並實際存入你選擇的目錄。",
                      foreground="#a36a00").pack(anchor="w", pady=(5, 0))

        self.history_tree = ttk.Treeview(history, columns=("status", "chat", "name", "path"),
                                        show="headings", height=12)
        for column, label, width in [("status", "狀態", 90), ("chat", "聊天室", 150),
                                     ("name", "檔名", 230), ("path", "備份位置／錯誤原因", 440)]:
            self.history_tree.heading(column, text=label)
            self.history_tree.column(column, width=width, minwidth=60, stretch=column == "path")
        self.history_tree.pack(fill="both", expand=True)
        bar = ttk.Scrollbar(history, orient="horizontal", command=self.history_tree.xview)
        self.history_tree.configure(xscrollcommand=bar.set)
        bar.pack(fill="x")
        self.history_tree.bind("<Double-1>", self._open_record_folder)
        ttk.Label(history, text="顯示最近 200 筆；雙擊成功紀錄可開啟所在資料夾。完整路徑另存於備份紀錄。",
                  style="Sub.TLabel").pack(anchor="w", pady=9)
        ttk.Button(history, text="匯出全部紀錄 JSON", command=self._export_history).pack(anchor="w")

        ttk.Label(compatibility, text="先檢查這台電腦的 LINE 是否提供可讀取與下載的介面。").pack(anchor="w")
        ttk.Label(compatibility, text="如果自動辨識失敗，可指定聊天室列表、訊息區域與聊天標題。首次需用實際檔案驗證下載。",
                  style="Sub.TLabel", wraplength=850).pack(anchor="w", pady=8)
        row = ttk.Frame(compatibility)
        row.pack(fill="x", pady=5)
        ttk.Button(row, text="檢查 LINE 連線", command=lambda: self._task("probe")).pack(side="left")
        ttk.Button(row, text="介面配對", command=lambda: self._task("mapping")).pack(side="left", padx=8)
        ttk.Button(row, text="恢復自動辨識", command=self._reset_automatic).pack(side="left", padx=(0, 8))
        ttk.Button(row, text="匯出診斷", command=self._export_diagnostic).pack(side="left")
        self.diagnostic_text = ScrolledText(compatibility, height=16, wrap="word", bg="white", relief="flat")
        self.diagnostic_text.pack(fill="both", expand=True, pady=10)
        self._diagnostic("尚未執行檢查。正式模式僅使用 Windows UI Automation，不模擬滑鼠或鍵盤。\n\n若 LINE 不提供必要控制項，此版本會顯示無法備份的原因。")

        actions = ttk.Frame(outer)
        actions.grid(row=3, column=0, sticky="ew", pady=(16, 10))
        self.start_button = ttk.Button(actions, text="開始自動備份", style="Go.TButton", command=self._start)
        self.start_button.pack(side="left")
        self.stop_button = ttk.Button(actions, text="停止", command=self._stop, state="disabled")
        self.stop_button.pack(side="left", padx=8)
        ttk.Button(actions, text="開啟備份資料夾", command=self._open_root).pack(side="right")
        ttk.Button(actions, text="最小化", command=self.iconify).pack(side="right", padx=8)
        ttk.Label(outer, textvariable=self.status_var, wraplength=950).grid(row=4, column=0, sticky="w")
        self.activity = tk.Text(outer, height=3, wrap="word", bg="#e8efea", foreground="#466253",
                                relief="flat", padx=8, pady=6)
        self.activity.grid(row=5, column=0, sticky="ew", pady=(8, 0))
        self.activity.configure(state="disabled")

    def _log(self, text: str, warning=False):
        getattr(self.logger, "warning" if warning else "info")(text)
        self.activity.configure(state="normal")
        self.activity.insert("end", datetime.now().strftime("%H:%M:%S") + "  " + text + "\n")
        if int(self.activity.index("end-1c").split(".")[0]) > 120:
            self.activity.delete("1.0", "30.0")
        self.activity.see("end")
        self.activity.configure(state="disabled")

    def _render_chats(self):
        self.chat_tree.delete(*self.chat_tree.get_children())
        for i, chat in enumerate(self.chats):
            self.chat_tree.insert("", "end", iid=str(i), values=("✓" if chat.key in self.checked else "", chat.name))

    def _toggle_chat(self, event):
        if self.busy:
            return
        iid = self.chat_tree.identify_row(event.y)
        if iid:
            key = self.chats[int(iid)].key
            self.checked.discard(key) if key in self.checked else self.checked.add(key)
            self._render_chats()

    def _select_all(self, yes):
        if not self.busy:
            self.checked = {c.key for c in self.chats} if yes else set()
            self._render_chats()

    def _add_chat(self):
        if self.busy:
            return
        name = simpledialog.askstring("加入聊天室", "輸入 LINE 上顯示的完整聊天室名稱：", parent=self)
        if name and name.strip() not in {c.name for c in self.chats}:
            chat = Chat(name.strip())
            self.chats.append(chat)
            self.checked.add(chat.key)
            self._render_chats()

    def _browse(self):
        if self.busy:
            return
        path = filedialog.askdirectory(title="選擇 LINE 備份資料夾", initialdir=str(documents_directory()))
        if path:
            self.root_var.set(path)

    def _collect(self, validate=False):
        result = copy.deepcopy(self.settings)
        result.backup_root = str(Path(self.root_var.get()).expanduser())
        result.poll_seconds = float(self.poll_var.get())
        result.include_existing = self.existing_var.get()
        result.notify = self.notify_var.get()
        result.allow_chat_switching = self.switch_var.get()
        result.chats = [c for c in self.chats if c.key in self.checked]
        if validate:
            result.validate()
        return result

    def _set_busy(self, busy, monitoring=False):
        self.busy, self.monitoring = busy, monitoring
        self.start_button.configure(state="disabled" if busy else "normal")
        self.stop_button.configure(state="normal" if monitoring else "disabled")
        self.path_entry.configure(state="disabled" if busy else "normal")
        self.poll_entry.configure(state="disabled" if busy else "normal")
        self.switch_check.configure(state="disabled" if busy else "normal")

    def _scan_chats(self):
        if self.demo:
            self._log("示範聊天室已載入；正式模式才會讀取 LINE。")
            return
        self._task("chats")

    def _start(self):
        if self.busy:
            return
        try:
            self.settings = self._collect(validate=True)
            self.settings.save(self.settings_path)
        except Exception as exc:
            messagebox.showerror("請檢查設定", str(exc))
            return
        self._task("monitor")

    def _task(self, operation, argument=None):
        if self.busy:
            messagebox.showinfo("正在執行", "請先停止自動備份，再進行此操作。")
            return
        if self.demo and operation != "monitor":
            self._diagnostic("目前為示範模式，不連接 LINE。請使用 START_WINDOWS.cmd 啟動正式模式。")
            return
        self.stop_event.clear()
        self.operation_error = False
        self._set_busy(True, operation == "monitor")
        self.badge_var.set("偵測中" if operation == "monitor" else "檢查中")
        profile = copy.deepcopy(self.settings.profile)

        def work():
            com_ready = False
            try:
                if os.name == "nt" and not self.demo:
                    import pythoncom
                    pythoncom.CoInitializeEx(0)
                    com_ready = True
                from .uia import LineUIA
                adapter = DemoAdapter() if self.demo else LineUIA(
                    profile, self.stop_event.is_set,
                    allow_chat_switching=self.settings.allow_chat_switching,
                    interaction_idle_seconds=self.settings.interaction_idle_seconds)
                emit = lambda kind, data: self.events.put((kind, data))
                if operation == "monitor":
                    BackupEngine(copy.deepcopy(self.settings), self.data, adapter, self.stop_event, emit).run()
                elif operation == "chats":
                    emit("chats", adapter.list_chats())
                    for warning in adapter.warnings:
                        emit("warning", warning)
                elif operation == "probe":
                    emit("diagnostic", adapter.probe())
                elif operation == "mapping":
                    emit("mapping", adapter.inspect())
                elif operation == "export_diagnostic":
                    report = adapter.inspect(current_chat_only=True)
                    Path(argument).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
                    emit("diagnostic", f"診斷已儲存：{argument}\n僅包含目前 LINE 聊天室已載入的訊息與控制項；不匯出其他聊天室預覽或輸入草稿。")
            except Cancelled:
                pass
            except Exception as exc:
                self.logger.exception("Operation failed: %s", operation)
                self.events.put(("error", str(exc)))
            finally:
                if com_ready:
                    import pythoncom
                    pythoncom.CoUninitialize()
                self.events.put(("finished", operation))
        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()

    def _stop(self):
        self.stop_event.set()
        self.status_var.set("正在停止，等待目前的檔案操作結束…")
        self.stop_button.configure(state="disabled")

    def _drain(self):
        for _ in range(100):
            try:
                event, data = self.events.get_nowait()
            except queue.Empty:
                break
            if event == "status":
                self.status_var.set(data)
            elif event in ("activity", "warning"):
                self._log(data, warning=event == "warning")
                if event == "warning":
                    self.badge_var.set("請查看紀錄")
            elif event == "history":
                self._render_history(data)
            elif event == "backup":
                self._log(f"備份完成｜{data.chat}｜{data.filename} → {data.destination}")
                if self.settings.notify:
                    message = f"{data.filename}\n聊天室：{data.chat}\n備份位置：{data.destination}"
                    if os.name == "nt":
                        self.toast_queue.put(("LINE 檔案已備份", message))
            elif event == "chats":
                # Preserve previously selected chats even if currently virtualized/absent.
                known = {c.key: c for c in data}
                for chat in self.chats:
                    if chat.key in self.checked:
                        known.setdefault(chat.key, chat)
                self.chats = sorted(known.values(), key=lambda c: c.name)
                self._render_chats()
                self._log(f"已讀取 {len(data)} 個聊天室，請勾選要備份的項目。")
            elif event == "diagnostic":
                self._diagnostic(data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2))
            elif event == "mapping":
                self.inspection = data
                self._mapping_dialog(data)
            elif event == "error":
                self.operation_error = True
                self._log(data, warning=True)
                self._diagnostic(data)
                self.status_var.set("未完成操作；請查看相容性檢查")
                messagebox.showerror("無法完成操作", data)
            elif event == "finished":
                self._set_busy(False)
                self.badge_var.set("待命" if not self.demo else "示範")
                if not self.operation_error:
                    if data == "monitor":
                        self.status_var.set("已停止；設定與備份紀錄已保留")
                    elif data == "chats":
                        self.status_var.set("聊天室列表已更新，請勾選要備份的聊天室")
                    else:
                        self.status_var.set("檢查已完成，請查看相容性檢查結果")
        self.after(100, self._drain)

    def _diagnostic(self, value):
        self.diagnostic_text.configure(state="normal")
        self.diagnostic_text.delete("1.0", "end")
        self.diagnostic_text.insert("end", value)
        self.diagnostic_text.configure(state="disabled")

    def _mapping_dialog(self, report):
        window = tk.Toplevel(self)
        window.title("LINE 介面配對")
        window.geometry("940x690")
        body = ttk.Frame(window, padding=20)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="請先在 LINE 開啟任一聊天室，再配對下列區域。空白表示自動辨識。",
                  wraplength=870).pack(anchor="w", pady=(0, 12))
        controls = report["controls"]
        mapping = {"（自動辨識）": None}
        for item in sorted(controls, key=lambda c: (not bool(c.get("role_hint")), len(c["path"]))):
            if (item["control_type"] in ("List", "Tree", "Document", "Pane", "Group", "Custom", "Text", "Header")
                    or item.get("role_hint") == "聊天標題"):
                hint = f'【{item["role_hint"]}】' if item.get("role_hint") else ""
                label = (f'{hint}{item["control_type"]} / {item["class_name"]} | ID={item["automation_id"] or "-"} | '
                         f'{item["name"][:60]} | 路徑={item["path"]}')
                mapping[label] = {key: item[key] for key in ("control_type", "class_name", "automation_id", "path")}
        variables = {}
        for role, label in [("chat_list", "聊天室列表"), ("messages", "訊息區域"), ("header", "聊天標題")]:
            ttk.Label(body, text=label).pack(anchor="w")
            current = getattr(self.settings.profile, role)
            chosen = next((label for label, value in mapping.items() if value == current), "（自動辨識）")
            variables[role] = tk.StringVar(value=chosen)
            ttk.Combobox(body, values=list(mapping), textvariable=variables[role], state="readonly").pack(fill="x", pady=(4, 12))
        ttk.Label(body, text="進階配對（可保留預設值）").pack(anchor="w", pady=(4, 5))
        advanced = {}
        for name, label in [("filename_auto_id", "檔名控制項的 Automation ID（無副檔名檔案需設定）"),
                            ("message_id_regex", "真正訊息 ID 的完整比對規則（確認為訊息 ID 才填）"),
                            ("chat_name_regex", "聊天室名稱擷取規則"),
                            ("outgoing_regex", "自己傳送訊息的識別規則（留空會備份雙方檔案）")]:
            ttk.Label(body, text=label).pack(anchor="w")
            advanced[name] = tk.StringVar(value=getattr(self.settings.profile, name))
            ttk.Entry(body, textvariable=advanced[name]).pack(fill="x", pady=(3, 8))
        ttk.Label(body, text="僅作用於 LINE 公開的控制項；不提供必要資訊的版本無法靠配對補足。",
                  style="Sub.TLabel").pack(anchor="w", pady=10)

        def save():
            try:
                import re
                profile = copy.deepcopy(self.settings.profile)
                for role, var in variables.items():
                    setattr(profile, role, mapping[var.get()])
                for key, var in advanced.items():
                    value = var.get()
                    if value and key.endswith("regex"):
                        re.compile(value)
                    setattr(profile, key, value)
                self.settings.profile = profile
                self.settings.save(self.settings_path)
                self._log("介面配對已儲存。請先檢查連線，再以實際檔案測試下載。")
                window.destroy()
            except Exception as exc:
                messagebox.showerror("配對無法儲存", str(exc), parent=window)
        ttk.Button(body, text="儲存介面配對", style="Go.TButton", command=save).pack(anchor="e")
        window.transient(self)

    def _reset_automatic(self):
        if self.busy:
            messagebox.showinfo("正在執行", "請先停止備份或等待目前操作結束。")
            return
        try:
            self.settings.profile.chat_list = None
            self.settings.profile.messages = None
            self.settings.profile.header = None
            self.settings.save(self.settings_path)
            self._diagnostic("已恢復聊天室列表、訊息區域與聊天標題的自動辨識。請按「檢查 LINE 連線」，再按「偵測聊天室」。")
            self._log("已恢復自動辨識；請重新檢查 LINE 連線。")
        except OSError as exc:
            messagebox.showerror("無法儲存設定", str(exc))

    def _render_history(self, rows):
        labels = {"pending": "待處理", "downloading": "處理中", "success": "已備份",
                  "failed": "待重試", "ignored": "既有檔案"}
        self.history_tree.delete(*self.history_tree.get_children())
        for row in rows:
            self.history_tree.insert("", "end", values=(labels.get(row["status"], row["status"]),
                                     row["chat_name"], row["filename"],
                                     row["destination"] if row["status"] == "success" else (row["error"] or "")))

    def _load_history(self):
        store = BackupStore(self.data / "backups.sqlite3")
        try:
            self._render_history(store.recent())
        finally:
            store.close()

    def _export_history(self):
        path = filedialog.asksaveasfilename(title="匯出備份紀錄", defaultextension=".json",
                                          initialfile="LINE備份紀錄.json", filetypes=[("JSON", "*.json")])
        if path:
            store = BackupStore(self.data / "backups.sqlite3")
            try:
                Path(path).write_text(json.dumps(store.recent(1_000_000), ensure_ascii=False, indent=2), encoding="utf-8")
                self._log(f"紀錄已匯出：{path}")
            except OSError as exc:
                messagebox.showerror("無法匯出", str(exc))
            finally:
                store.close()

    def _export_diagnostic(self):
        if self.busy:
            return
        path = filedialog.asksaveasfilename(title="匯出目前聊天室診斷（含已載入訊息，請先切到測試聊天室）", defaultextension=".json",
                                          initialfile="LINE相容性診斷.json", filetypes=[("JSON", "*.json")])
        if path:
            self._task("export_diagnostic", path)

    def _open_directory(self, path: Path):
        try:
            path.mkdir(parents=True, exist_ok=True)
            if os.name == "nt":
                os.startfile(str(path))
            else:
                self._log("資料夾：" + str(path))
        except OSError as exc:
            messagebox.showerror("無法開啟資料夾", str(exc))

    def _open_root(self):
        path = Path(self.root_var.get()).expanduser()
        if not path.is_absolute():
            messagebox.showerror("路徑不正確", "請先選擇完整的備份路徑。")
            return
        self._open_directory(path)

    def _open_record_folder(self, event):
        selection = self.history_tree.selection()
        if selection:
            values = self.history_tree.item(selection[0], "values")
            if values[0] == "已備份" and Path(values[3]).is_file():
                self._open_directory(Path(values[3]).parent)

    def report_callback_exception(self, exception_type, value, traceback):
        self.logger.error("GUI callback failed", exc_info=(exception_type, value, traceback))
        try:
            self.badge_var.set("請查看紀錄")
            self.status_var.set("介面操作發生錯誤，已寫入程式紀錄；請先停止備份")
            self._log(f"介面錯誤：{value}", warning=True)
        except tk.TclError:
            pass

    def _toast_worker(self):
        from .notify import windows_toast
        while True:
            title, message = self.toast_queue.get()
            try:
                windows_toast(title, message)
            except Exception as exc:
                self.events.put(("warning", str(exc)))

    def _close(self):
        self.stop_event.set()
        if self.worker is not None and self.worker.is_alive():
            self.status_var.set("正在停止目前操作，完成後關閉程式…")
            self.start_button.configure(state="disabled")
            self.stop_button.configure(state="disabled")
            self.after(100, self._close)
            return
        try:
            self._collect().save(self.settings_path)
        except (ValueError, OSError):
            pass
        self.destroy()
