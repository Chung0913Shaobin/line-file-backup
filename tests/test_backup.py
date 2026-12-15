from __future__ import annotations

import ast
import json
import sqlite3
import tempfile
import threading
import time
import unittest
import xml.etree.ElementTree as ET
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from linebackup.config import Chat, Profile, Settings
from linebackup.core import (Attachment, BackupStore, BackupWriter, Cancelled,
                             CompatibilityError, digest_file, safe_name, wait_until_complete)
from linebackup.engine import BackupEngine
from linebackup.locking import InstanceLock
from linebackup.notify import toast_payload
from linebackup.uia import LineUIA, parse_file_metadata


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.store = BackupStore(self.base / "state" / "jobs.sqlite3")
        self.writer = BackupWriter(self.base / "backup", self.store)
        self.now = datetime(2026, 11, 13, 18, 30, tzinfo=timezone(timedelta(hours=8)))

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def source(self, data=b"example", name="report.pdf", key="message-1"):
        path = self.base / "download.tmp"
        path.write_bytes(data)
        item = Attachment(key, name, expected_size=len(data))
        self.store.discover("room-1", "研究群", item)
        return item, path

    def test_date_folder_and_hash(self):
        item, source = self.source()
        result = self.writer.write("room-1", "研究群", item, source, self.now)
        destination = Path(result.destination)
        self.assertEqual(destination.parent.parent.name, "2026-11-13")
        self.assertTrue(destination.parent.name.startswith("研究群_"))
        self.assertEqual(destination.read_bytes(), source.read_bytes())
        self.assertEqual(result.sha256, digest_file(source))
        self.assertEqual(list(destination.parent.glob("*.part")), [])

    def test_same_filename_preserves_both_contents(self):
        item, source = self.source(data=b"one")
        first = self.writer.write("room-1", "研究群", item, source, self.now)
        self.store.success("room-1", item.key, first)
        second_item, source = self.source(data=b"different", key="message-2")
        second = self.writer.write("room-1", "研究群", second_item, source, self.now)
        self.assertEqual(Path(first.destination).read_bytes(), b"one")
        self.assertEqual(Path(second.destination).read_bytes(), b"different")
        self.assertNotEqual(first.destination, second.destination)

    def test_crash_after_publish_recovers_without_duplicate(self):
        item, source = self.source()
        first = self.writer.write("room-1", "研究群", item, source, self.now)
        self.assertEqual(self.store.get("room-1", item.key)["status"], "downloading")
        restarted = self.writer.write("room-1", "研究群", item, source, self.now)
        self.assertTrue(restarted.reused)
        self.assertEqual(first.destination, restarted.destination)
        self.assertEqual(len(list(Path(first.destination).parent.glob("*.pdf"))), 1)

    def test_partial_size_is_never_published(self):
        item, source = self.source()
        item.expected_size += 1
        with self.assertRaises(OSError):
            self.writer.write("room-1", "研究群", item, source, self.now)
        self.assertNotEqual(self.store.get("room-1", item.key)["status"], "success")
        self.assertFalse(list((self.base / "backup").rglob("*.pdf")))

    def test_failed_checksum_cleans_temporary_file(self):
        item, source = self.source()
        with patch("linebackup.core.digest_file", return_value="not-the-hash"):
            with self.assertRaises(OSError):
                self.writer.write("room-1", "研究群", item, source, self.now)
        self.assertFalse(list((self.base / "backup").rglob("*.pdf")))
        self.assertFalse(list((self.base / "backup").rglob("*.part")))

    def test_zero_byte_file_is_valid(self):
        item, source = self.source(data=b"")
        result = self.writer.write("room-1", "研究群", item, source, self.now)
        self.assertEqual(result.size, 0)
        self.assertTrue(Path(result.destination).is_file())

    def test_cancelled_does_not_publish(self):
        item, source = self.source(data=b"x" * 2_000_000)
        calls = iter([False, False, True])
        with self.assertRaises(Cancelled):
            self.writer.write("room-1", "研究群", item, source, self.now,
                              cancelled=lambda: next(calls, True))
        self.assertFalse(list((self.base / "backup").rglob("*.pdf")))
        self.assertFalse(list((self.base / "backup").rglob("*.part")))

    def test_no_hardlink_filesystem_fallback(self):
        item, source = self.source()
        with patch("linebackup.core.os.link", side_effect=OSError("no hardlinks")):
            result = self.writer.write("room-1", "研究群", item, source, self.now)
        self.assertEqual(Path(result.destination).read_bytes(), b"example")

    def test_invalid_windows_names_are_contained(self):
        for name in ["../../evil.exe", "C:\\folder\\data.pdf", "CON", "NUL.txt", "...", "bad:name?.xlsx"]:
            cleaned = safe_name(name)
            self.assertFalse(any(c in cleaned for c in '/\\:*?"<>|'))
            self.assertFalse(cleaned.endswith((" ", ".")))
        self.assertTrue(safe_name("CON.txt").startswith("_"))
        long = safe_name("測試😀" * 100 + ".pdf")
        self.assertLessEqual(len(long.encode("utf-16-le")) // 2, 110)
        self.assertTrue(long.endswith(".pdf"))

    def test_chat_folder_name_collisions_are_distinct(self):
        one = self.writer.folder("研究:群", "room-a", self.now)
        two = self.writer.folder("研究/群", "room-b", self.now)
        self.assertNotEqual(one, two)

    def test_waits_for_expected_size(self):
        path = self.base / "incomplete.pdf"
        path.write_bytes(b"small")
        with self.assertRaises(TimeoutError):
            wait_until_complete(path, .25, lambda: False, expected_size=20, stable_seconds=.02)

    def test_wait_cancel_is_responsive(self):
        with self.assertRaises(Cancelled):
            wait_until_complete(self.base / "missing", 100, lambda: True)

    def test_wait_accepts_stable_zero_byte_file(self):
        path = self.base / "zero"
        path.touch()
        self.assertEqual(wait_until_complete(path, 1, lambda: False, 0, .01), path)


class FakeAdapter:
    warnings = []

    def __init__(self, items, fail=False):
        self.items, self.fail = items, fail
        self.downloaded_chats = []

    def scan(self, chat):
        return self.items

    def download(self, chat, item, target_dir, timeout):
        if self.fail:
            raise OSError("simulated download failure")
        self.downloaded_chats.append(chat.name)
        target_dir.mkdir(parents=True)
        target = target_dir / "staged.bin"
        target.write_bytes(item.control)
        return target


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.settings = Settings(backup_root=str(self.base / "backup"), chats=[Chat("指定群")],
                                 include_existing=True)
        self.events = []

    def tearDown(self):
        self.tmp.cleanup()

    def engine(self, adapter, emit=None):
        return BackupEngine(self.settings, self.base / "state", adapter, threading.Event(),
                            emit or (lambda event, data: self.events.append((event, data))))

    def item(self, key="new", name="檔案.pdf"):
        return Attachment(key, name, expected_size=4, control=b"data")

    def test_notify_only_after_verified_copy_and_commit(self):
        def emit(event, data):
            if event == "backup":
                self.assertTrue(Path(data.destination).is_file())
                self.assertEqual(digest_file(Path(data.destination)), data.sha256)
                store = BackupStore(self.base / "state" / "backups.sqlite3")
                try:
                    self.assertEqual(store.get("指定群", "new")["status"], "success")
                finally:
                    store.close()
            self.events.append((event, data))
        adapter = FakeAdapter([self.item()])
        engine = self.engine(adapter, emit)
        engine.run(once=True)
        engine.run(once=True)
        self.assertEqual(len([e for e, _ in self.events if e == "backup"]), 1)
        self.assertEqual(adapter.downloaded_chats, ["指定群"])

    def test_startup_baseline_is_not_backed_up_next_poll(self):
        self.settings.include_existing = False
        adapter = FakeAdapter([self.item("old")])
        engine = self.engine(adapter)
        engine.run(once=True)
        engine.run(once=True)
        adapter.items = [self.item("old"), self.item("new")]
        engine.run(once=True)
        self.assertEqual(len(adapter.downloaded_chats), 1)
        self.assertEqual(len([e for e, _ in self.events if e == "backup"]), 1)

    def _retry_failed_download(self):
        adapter = FakeAdapter([self.item()], fail=True)
        self.engine(adapter).run(once=True)
        self.assertFalse([e for e, _ in self.events if e == "backup"])
        with closing(sqlite3.connect(self.base / "state" / "backups.sqlite3")) as db:
            self.assertEqual(db.execute("SELECT status FROM jobs").fetchone()[0], "failed")
            db.execute("UPDATE jobs SET retry_after=0")
            db.commit()
        adapter.fail = False
        self.engine(adapter).run(once=True)
        self.assertEqual(len([e for e, _ in self.events if e == "backup"]), 1)

    def test_failed_job_is_retried_without_success_notice(self):
        self._retry_failed_download()

    def test_failed_retry_releases_all_database_connections(self):
        connections = []
        connect = sqlite3.connect

        def track_connection(*args, **kwargs):
            connection = connect(*args, **kwargs)
            connections.append(connection)
            return connection

        try:
            # Holding references reproduces delayed GC without relying on Windows
            # unlink semantics. Every connection must be explicitly closed.
            with patch("sqlite3.connect", side_effect=track_connection):
                self._retry_failed_download()
            self.assertTrue(connections)
            for connection in connections:
                with self.assertRaises(sqlite3.ProgrammingError):
                    connection.execute("SELECT 1")
        finally:
            # Also release resources when an assertion fails, so cleanup remains
            # deterministic and preserves the original regression error.
            for connection in connections:
                connection.close()

    def test_selected_chat_allowlist(self):
        adapter = FakeAdapter([self.item()])
        self.engine(adapter).run(once=True)
        self.assertEqual(set(adapter.downloaded_chats), {"指定群"})

    def test_enabling_existing_files_requeues_baseline(self):
        self.settings.include_existing = False
        adapter = FakeAdapter([self.item()])
        self.engine(adapter).run(once=True)
        self.settings.include_existing = True
        self.engine(adapter).run(once=True)
        self.assertEqual(adapter.downloaded_chats, ["指定群"])


class ParserAndConfigurationTests(unittest.TestCase):
    def test_second_instance_is_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            lock = InstanceLock(Path(tmp) / "instance.lock")
            try:
                with self.assertRaises(RuntimeError):
                    InstanceLock(Path(tmp) / "instance.lock")
            finally:
                lock.close()

    def test_instance_lock_releases_after_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "instance.lock"
            lock = InstanceLock(path)
            lock.close()
            restarted = InstanceLock(path)
            restarted.close()

    def test_file_metadata_and_byte_count(self):
        result = parse_file_metadata(["研究報告.pdf", "12,345 bytes", "18:22", "Alice"], Profile())
        self.assertEqual(result[0], "研究報告.pdf")
        self.assertEqual(result[2], 12345)

    def test_url_is_not_filename(self):
        self.assertIsNone(parse_file_metadata(["https://example.com/report.pdf"], Profile()))

    def test_multiple_filenames_are_ambiguous(self):
        self.assertIsNone(parse_file_metadata(["one.pdf", "two.docx"], Profile()))

    def test_extensionless_filename_when_explicitly_mapped(self):
        self.assertEqual(parse_file_metadata(["README", "18:22"], Profile(), "README")[0], "README")

    def test_outgoing_filter(self):
        profile = Profile(outgoing_regex=r"^我傳送")
        self.assertIsNone(parse_file_metadata(["我傳送", "out.pdf", "18:22"], profile))

    def test_status_labels_do_not_change_identity(self):
        before = parse_file_metadata(["a.pdf\n18:22\n下載", "a.pdf", "18:22"], Profile())
        after = parse_file_metadata(["a.pdf\n18:22\n儲存", "a.pdf", "18:22"], Profile())
        self.assertEqual(before, after)

    def test_settings_round_trip_and_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "settings.json"
            settings = Settings(backup_root=tmp, chats=[Chat("私人聊天")])
            settings.profile.messages = {"automation_id": "messages", "control_type": "List"}
            settings.save(path)
            loaded = Settings.load(path)
            loaded.validate()
            self.assertEqual(loaded.chats[0].name, "私人聊天")
            self.assertEqual(loaded.profile.messages, settings.profile.messages)
            loaded.backup_root = "relative/path"
            with self.assertRaises(ValueError):
                loaded.validate()

    def test_notification_treats_filename_as_data(self):
        message = "報告<&> ' \" $(calc.exe) `code`\nC:\\文件\\報告.xlsx"
        xml = toast_payload("完成", message)
        root = ET.fromstring(xml)
        self.assertEqual(root.findall("./visual/binding/text")[1].text, message)

    def test_no_simulated_mouse_keyboard_api_calls(self):
        forbidden = {"click_input", "double_click_input", "type_keys", "send_keys", "SendInput",
                     "mouse_event", "keybd_event", "SetCursorPos", "set_focus", "click",
                     "restore", "SetWindowVisualState", "ShowWindow", "SetForegroundWindow"}
        source_root = Path(__file__).parent.parent / "linebackup"
        for file in source_root.glob("*.py"):
            tree = ast.parse(file.read_text(encoding="utf-8"))
            calls = {node.func.attr for node in ast.walk(tree)
                     if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)}
            self.assertFalse(calls & forbidden, f"{file.name}: {calls & forbidden}")


class FakeNode:
    index = 0

    def __init__(self, name, control_type, children=(), automation_id="", invoke=False):
        FakeNode.index += 1
        self.element_info = SimpleNamespace(name=name, control_type=control_type,
                                            automation_id=automation_id, runtime_id=(FakeNode.index,))
        self.nodes = list(children)
        for child in children:
            child.owner = self
        if invoke:
            self.iface_invoke = SimpleNamespace(Invoke=lambda: None)

    def children(self):
        return self.nodes

    def parent(self):
        return self.owner

    def descendants(self, control_type=None):
        all_nodes = []
        for child in self.nodes:
            all_nodes.append(child)
            all_nodes.extend(child.descendants())
        return [n for n in all_nodes if not control_type or n.element_info.control_type == control_type]


class AdapterContractTests(unittest.TestCase):
    def adapter(self, cards, profile=None):
        container = FakeNode("", "List", cards)
        adapter = object.__new__(LineUIA)
        adapter.profile = profile or Profile()
        adapter.cancelled = lambda: False
        adapter.warnings = []
        adapter.prepare_chat = lambda chat: None
        adapter.allow_chat_switching = False
        adapter.assert_chat = lambda chat: None
        adapter.message_list = lambda: container
        return adapter

    def card(self, name="report.pdf", timestamp="18:22", automation_id="", button="下載"):
        return FakeNode("", "ListItem", [FakeNode(name, "Text"), FakeNode(timestamp, "Text"),
                        FakeNode(button, "Button", invoke=True)], automation_id)

    def test_exact_download_button_is_attached_to_its_own_file(self):
        adapter = self.adapter([self.card()])
        result = adapter.scan(Chat("群組"))
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0].filename, "report.pdf")
        self.assertIsNotNone(result[0].button.iface_invoke)

    def test_regular_chat_text_is_not_downloaded(self):
        card = FakeNode("", "ListItem", [FakeNode("report.pdf", "Text"), FakeNode("18:22", "Text")])
        self.assertEqual(self.adapter([card]).scan(Chat("群組")), [])

    def test_ambiguous_same_file_cards_pause_instead_of_silently_skipping(self):
        with self.assertRaises(CompatibilityError):
            self.adapter([self.card(), self.card()]).scan(Chat("群組"))

    def test_missing_message_identity_is_reported(self):
        with self.assertRaises(CompatibilityError):
            self.adapter([self.card(timestamp="")]).scan(Chat("群組"))

    def test_true_message_id_distinguishes_identical_cards(self):
        profile = Profile(message_id_regex=r"message-\d+")
        result = self.adapter([self.card(automation_id="message-1"), self.card(automation_id="message-2")],
                              profile).scan(Chat("群組"))
        self.assertEqual([r.key for r in result], ["id:message-1", "id:message-2"])


if __name__ == "__main__":
    unittest.main()
