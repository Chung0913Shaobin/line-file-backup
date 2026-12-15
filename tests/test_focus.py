from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from linebackup.activity import Activity, elapsed_idle_seconds, interaction_permission
from linebackup.config import Chat, Settings
from linebackup.core import Attachment, BackupStore, ObservationDeferred
from linebackup.engine import BackupEngine
from linebackup.locking import InstanceLock
from test_qt_line import adapter_for_tree, build_qt_tree


class FocusTests(unittest.TestCase):
    def setUp(self):
        self.root, self.rows, self.messages, self.header = build_qt_tree()
        self.adapter = adapter_for_tree(self.root)

    def test_repeated_quiet_scans_never_reselect_or_scroll(self):
        scroll_calls = []
        self.messages.iface_scroll = SimpleNamespace(
            CurrentVerticallyScrollable=True, CurrentVerticalScrollPercent=40,
            SetScrollPercent=lambda *args: scroll_calls.append(args))
        for _ in range(5):
            self.assertEqual(self.adapter.scan(Chat("測試聊天室 A")), [])
        self.assertFalse(scroll_calls)
        self.assertEqual(sum(n.invocations for n in self.root.descendants()), 0)
        self.assertFalse(self.adapter.warnings)

    def test_open_current_chat_does_not_require_sidebar_entry(self):
        self.rows.nodes.clear()
        self.adapter.open_chat(Chat("測試聊天室 A"))
        self.assertEqual(self.header.element_info.name, "測試聊天室 A")
        self.assertEqual(sum(n.invocations for n in self.root.descendants()), 0)

    def test_quiet_mode_waits_for_unopened_chat_without_activation(self):
        with self.assertRaises(ObservationDeferred):
            self.adapter.scan(Chat("測試聊天室 B"))
        self.assertEqual(self.header.element_info.name, "測試聊天室 A")
        self.assertEqual(sum(n.invocations for n in self.root.descendants()), 0)

    def test_quiet_mode_can_read_existing_separate_window_without_activation(self):
        popup, _, popup_messages, _ = build_qt_tree(names=("測試聊天室 B",))
        popup.nodes = [popup.nodes[-1]]  # A separate chat window has no sidebar.
        self.adapter._windows = [self.root, popup]
        self.assertEqual(self.adapter.scan(Chat("測試聊天室 B")), [])
        self.assertIs(self.adapter.message_list(), popup_messages)
        self.assertEqual(sum(n.invocations for n in self.root.descendants()+popup.descendants()), 0)

    def test_opt_in_switching_is_deferred_while_typing(self):
        self.adapter.allow_chat_switching = True
        self.adapter.interaction_allowed = lambda: (False, "正在輸入")
        with self.assertRaisesRegex(ObservationDeferred, "正在輸入"):
            self.adapter.scan(Chat("測試聊天室 B"))
        self.assertEqual(sum(n.invocations for n in self.root.descendants()), 0)

    def test_opt_in_switching_requires_idle_gate_and_invokes_once(self):
        self.adapter.allow_chat_switching = True
        self.adapter.interaction_allowed = lambda: (True, "")
        self.assertEqual(self.adapter.scan(Chat("測試聊天室 B")), [])
        self.assertEqual([n.invocations for n in self.rows.children()], [0, 1])

    def test_download_does_not_open_save_dialog_while_typing(self):
        self.adapter.interaction_allowed = lambda: (False, "正在輸入")
        button = self.rows.children()[0]
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp)/"download"
            with self.assertRaises(ObservationDeferred):
                self.adapter.download(Chat("測試聊天室 A"), Attachment("id", "test.pdf", button=button), target, 30)
            self.assertFalse(target.exists())
        self.assertEqual(button.invocations, 0)


class ActivityTests(unittest.TestCase):
    def test_recent_input_defers_even_if_line_is_foreground(self):
        self.assertFalse(interaction_permission(Activity(1, 42), {42})[0])

    def test_idle_other_app_does_not_allow_focus_stealing(self):
        self.assertFalse(interaction_permission(Activity(60, 99), {42})[0])

    def test_only_idle_line_foreground_allows_ui_operation(self):
        self.assertTrue(interaction_permission(Activity(10, 42), {42})[0])

    def test_tick_wrap_is_handled_without_false_idle(self):
        self.assertAlmostEqual(elapsed_idle_seconds(0x100000040, 0xFFFFFFF0), .080)
        self.assertEqual(elapsed_idle_seconds(1000, 1010), 0)

    def test_existing_settings_migrate_to_quiet_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"settings.json"
            path.write_text(json.dumps({"backup_root":tmp,"chats":[{"name":"測試"}]}),encoding="utf-8")
            settings = Settings.load(path)
            self.assertFalse(settings.allow_chat_switching)
            settings.validate()


class WaitingEngineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.events = []
        self.settings = Settings(backup_root=str(self.base/"backup"),chats=[Chat("測試")],include_existing=True)

    def tearDown(self):
        self.temp.cleanup()

    def engine(self, adapter):
        return BackupEngine(self.settings,self.base/"state",adapter,threading.Event(),
                            lambda event,value:self.events.append((event,value)))

    def test_static_adapter_warning_is_logged_once_across_long_intervals(self):
        adapter = SimpleNamespace(warnings=["僅能讀取已載入訊息"],scan=lambda chat:[])
        engine = self.engine(adapter)
        with patch("linebackup.engine.time.monotonic",return_value=100):
            engine.run(once=True)
        with patch("linebackup.engine.time.monotonic",return_value=1000):
            engine.run(once=True)
        self.assertEqual([value for event,value in self.events if event=="warning"],["僅能讀取已載入訊息"])

    def test_normal_chat_wait_is_not_an_error_and_does_not_repeat_log(self):
        def wait(chat):
            raise ObservationDeferred("等待測試聊天室開啟")
        engine = self.engine(SimpleNamespace(warnings=[],scan=wait))
        engine.run(once=True)
        engine.run(once=True)
        self.assertFalse([e for e,_ in self.events if e=="warning"])
        self.assertEqual(len([v for e,v in self.events if e=="activity" and v=="等待測試聊天室開啟"]),1)
        self.assertTrue(any(e=="status" and "0/1" in v for e,v in self.events))

    def test_deferred_download_remains_pending_without_failed_attempt(self):
        def wait(*args):
            raise ObservationDeferred("等待閒置")
        adapter = SimpleNamespace(warnings=[],scan=lambda chat:[Attachment("id","test.pdf")],download=wait)
        self.engine(adapter).run(once=True)
        store = BackupStore(self.base/"state"/"backups.sqlite3")
        try:
            row = store.get("測試","id")
            self.assertEqual((row["status"],row["attempts"]),("pending",0))
        finally:
            store.close()
        self.assertFalse([event for event,_ in self.events if event in ("backup","warning")])


class CrashLoggingTests(unittest.TestCase):
    def test_startup_error_is_recorded_and_instance_lock_is_released(self):
        import main as entry
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(sys,"argv",["main.py","--demo","--data-dir",tmp]), \
                    patch("linebackup.background_gui.BackupApp",side_effect=RuntimeError("SAMPLE_STARTUP_FAILURE")):
                with self.assertRaisesRegex(RuntimeError,"SAMPLE_STARTUP_FAILURE"):
                    entry.main()
            data = Path(tmp)/"demo"
            self.assertIn("SAMPLE_STARTUP_FAILURE",(data/"崩潰診斷.log").read_text(encoding="utf-8"))
            lock = InstanceLock(data/".instance.lock")
            lock.close()


if __name__ == "__main__":
    unittest.main()
