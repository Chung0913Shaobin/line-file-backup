from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

from linebackup.config import Chat, Settings
from linebackup.core import Attachment, ObservationDeferred
from linebackup.engine import BackupEngine
from linebackup.uia import LineUIA
from test_qt_line import SnapshotNode, adapter_for_tree, build_qt_tree


class MinimizedTests(unittest.TestCase):
    def setUp(self):
        self.root, self.chats, self.messages, self.header = build_qt_tree()
        self.adapter = adapter_for_tree(self.root)

    def minimize(self, root=None):
        root = root or self.root
        root.minimized, root.visible = True, False
        root.bounds = (-32000, -32000, -32000, -32000)

    def native_connection(self, windows):
        calls = []

        def enumerate_windows(**kwargs):
            calls.append(kwargs)
            return windows

        self.adapter.psutil = SimpleNamespace(process_iter=lambda attrs:[SimpleNamespace(info={"pid":1,"name":"LINE.exe"})])
        self.adapter.desktop = SimpleNamespace(windows=enumerate_windows)
        return calls

    def test_connect_includes_minimized_window_without_restore(self):
        self.minimize()
        calls = self.native_connection([self.root])
        self.assertIs(LineUIA.connect(self.adapter), self.root)
        self.assertFalse(calls[0]["visible_only"])
        self.assertFalse(calls[0]["enabled_only"])
        self.assertTrue(self.root.minimized)
        self.assertEqual(sum(c.invocations for c in self.root.descendants()), 0)

    def test_main_window_priority_does_not_depend_on_minimized_rectangle(self):
        self.minimize()
        settings = SnapshotNode("設定", "Window", "SettingsWindow", (0,0,2000,1200),
                                [SnapshotNode("", "Text") for _ in range(6)])
        self.native_connection([settings,self.root])
        self.assertIs(LineUIA.connect(self.adapter), self.root)

    def test_connect_reports_unavailable_controls_as_wait(self):
        self.minimize()
        self.root.nodes.clear()
        self.native_connection([self.root])
        with self.assertRaisesRegex(ObservationDeferred,"不會自動還原"):
            LineUIA.connect(self.adapter)

    def test_minimized_scan_reads_without_switching_or_scrolling(self):
        self.minimize()
        self.adapter.allow_chat_switching = True
        scroll_calls = []
        self.messages.iface_scroll = SimpleNamespace(CurrentVerticallyScrollable=True,
            CurrentVerticalScrollPercent=20,SetScrollPercent=lambda *args:scroll_calls.append(args))
        self.assertEqual(self.adapter.scan(Chat("測試聊天室 A")), [])
        self.assertFalse(scroll_calls)
        self.assertTrue(self.root.minimized)
        self.assertEqual(sum(c.invocations for c in self.root.descendants()), 0)
        self.assertEqual(self.adapter.last_observation["window_state"], "minimized")

    def test_minimized_window_is_never_switched_even_when_opted_in(self):
        self.minimize()
        self.adapter.allow_chat_switching = True
        self.adapter.interaction_allowed = lambda:(True, "")
        with self.assertRaises(ObservationDeferred):
            self.adapter.scan(Chat("測試聊天室 B"))
        self.assertEqual(sum(c.invocations for c in self.root.descendants()), 0)

    def test_minimized_download_waits_even_when_idle_check_would_allow_it(self):
        self.minimize()
        self.adapter.interaction_allowed = lambda:(True, "")
        button = self.chats.children()[0]
        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp)/"download"
            with self.assertRaisesRegex(ObservationDeferred,"不會自動還原"):
                self.adapter.download(Chat("測試聊天室 A"),Attachment("id","sample.pdf",button=button),destination,30)
            self.assertFalse(destination.exists())
        self.assertEqual(button.invocations, 0)

    def test_unchanged_snapshot_does_not_claim_background_updates(self):
        self.adapter.scan(Chat("測試聊天室 A"))
        self.minimize()
        self.adapter.scan(Chat("測試聊天室 A"))
        self.adapter.scan(Chat("測試聊天室 A"))
        self.assertFalse(self.adapter.last_observation["background_change_observed"])

    def test_changed_snapshot_is_recorded_without_activation(self):
        self.adapter.scan(Chat("測試聊天室 A"))
        self.minimize()
        row = SnapshotNode("新測試訊息, 下午 8:00", "Text", patterns=("invoke",))
        row.owner = self.messages
        self.messages.nodes.append(row)
        self.adapter.scan(Chat("測試聊天室 A"))
        self.assertTrue(self.adapter.last_observation["background_change_observed"])
        self.assertEqual(sum(c.invocations for c in self.root.descendants()), 0)

    def test_disappeared_message_rows_are_not_replaced_with_previous_rows(self):
        self.adapter.scan(Chat("測試聊天室 A"))
        self.minimize()
        self.messages.nodes.clear()
        with self.assertRaisesRegex(ObservationDeferred,"不會重用"):
            self.adapter.scan(Chat("測試聊天室 A"))

    def test_new_accessible_file_card_is_detected_without_opening_it(self):
        self.adapter.scan(Chat("測試聊天室 A"))
        self.minimize()
        button = SnapshotNode("下載", "Button", patterns=("invoke",))
        card = SnapshotNode("", "ListItem", children=[SnapshotNode("sample.pdf","Text"),
            SnapshotNode("18:30","Text"),SnapshotNode("20 bytes","Text"),button])
        card.owner = self.messages
        self.messages.nodes.append(card)
        result = self.adapter.scan(Chat("測試聊天室 A"))
        self.assertEqual([a.filename for a in result],["sample.pdf"])
        self.assertEqual(button.invocations, 0)

    def test_existing_minimized_separate_window_remains_readable(self):
        popup, _, messages, _ = build_qt_tree(names=("測試聊天室 B",))
        popup.nodes = [popup.nodes[-1]]
        self.minimize(popup)
        self.adapter._windows = [self.root,popup]
        self.assertEqual(self.adapter.scan(Chat("測試聊天室 B")),[])
        self.assertIs(self.adapter.message_list(),messages)
        self.assertTrue(popup.minimized)

    def test_hidden_main_window_can_be_enumerated_for_read_only_access(self):
        self.root.visible = False
        self.native_connection([self.root])
        self.assertIs(LineUIA.connect(self.adapter),self.root)
        self.adapter.scan(Chat("測試聊天室 A"))
        self.assertEqual(self.adapter.last_observation["window_state"],"hidden")

    def test_diagnostic_reports_minimized_state(self):
        self.minimize()
        self.assertEqual(self.adapter.probe()["window_state"],"minimized")
        self.assertEqual(self.adapter.inspect(current_chat_only=True)["window_state"],"minimized")


class BackgroundStatusTests(unittest.TestCase):
    def test_engine_labels_unverified_minimized_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            events = []
            adapter = SimpleNamespace(warnings=[],scan=lambda chat:[],last_observation={
                "window_state":"minimized","loaded_rows":1,"background_change_observed":False})
            settings = Settings(backup_root=str(base/"backup"),chats=[Chat("測試")])
            engine = BackupEngine(settings,base/"state",adapter,threading.Event(),lambda event,data:events.append((event,data)))
            engine.run(once=True)
            self.assertTrue(any("新訊息更新尚未驗證" in value for event,value in events if event=="activity"))
            self.assertTrue(any("唯讀快照" in value for event,value in events if event=="status"))
            self.assertFalse(any(event=="backup" for event,_ in events))


if __name__ == "__main__":
    unittest.main()
