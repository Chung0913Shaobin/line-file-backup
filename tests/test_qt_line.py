"""Synthetic LINE Qt UI trees. No user diagnostic contents are bundled."""
from __future__ import annotations

import unittest
from types import SimpleNamespace

from linebackup.config import Chat, Profile
from linebackup.core import CompatibilityError
from linebackup.uia import LineUIA, line_role, qt_file_row_hint


class SnapshotNode:
    counter = 0

    def __init__(self, name, control_type, class_name="", rect=(0, 0, 1, 1), children=(), patterns=()):
        SnapshotNode.counter += 1
        self.element_info = SimpleNamespace(name=name, control_type=control_type, class_name=class_name,
                                            automation_id="", runtime_id=(SnapshotNode.counter,), process_id=1)
        self.bounds = rect
        self.nodes = list(children)
        self.owner = None
        self.invocations = 0
        self.on_invoke = lambda: None
        self.minimized = False
        self.visible = True
        for child in children:
            child.owner = self
        if "invoke" in patterns:
            self.iface_invoke = SimpleNamespace(Invoke=self._invoke)
        if "value" in patterns:
            self.iface_value = SimpleNamespace()

    def _invoke(self):
        self.invocations += 1
        self.on_invoke()

    def parent(self):
        return self.owner

    def is_minimized(self):
        return self.minimized

    def is_visible(self):
        return self.visible

    def children(self):
        return self.nodes

    def descendants(self, control_type=None):
        found = []
        for child in self.nodes:
            found.append(child)
            found.extend(child.descendants())
        return [c for c in found if not control_type or c.element_info.control_type == control_type]

    def rectangle(self):
        left, top, right, bottom = self.bounds
        return SimpleNamespace(left=left, top=top, right=right, bottom=bottom,
                               width=lambda: right-left, height=lambda: bottom-top)


def build_qt_tree(names=("測試聊天室 A", "測試聊天室 B"), messages=("測試訊息, 下午 7:10",)):
    rows = [SnapshotNode(name + ", SAMPLE_PREVIEW, 2026年11月13日", "Button", rect=(61, 109+i*71, 363, 180+i*71),
                         patterns=("invoke", "value")) for i, name in enumerate(names)]
    chat_list = SnapshotNode("", "List", "LcListView", (61, 109, 363, 1000), rows)
    left = SnapshotNode("", "Group", "MainChatPanel", children=[chat_list])
    header = SnapshotNode(names[0], "Button", "LcButton", (376, 71, 600, 90), patterns=("invoke",))
    toolbar = SnapshotNode("", "Group", "LcWidget", (364, 55, 1919, 107), [header])
    text_rows = [SnapshotNode(text, "Text", rect=(364, 200+i*60, 1912, 245+i*60), patterns=("invoke",))
                 for i, text in enumerate(messages)]
    message_list = SnapshotNode("", "List", "LcListView", (364, 164, 1919, 958), text_rows)
    view = SnapshotNode("", "Group", "ChatMessageView", children=[message_list])
    draft = SnapshotNode("SAMPLE_PRIVATE_DRAFT", "Edit", "AutoSuggestTextArea")
    input_panel = SnapshotNode("", "Group", "MessageInputPanel", children=[draft])
    right = SnapshotNode("", "Group", "ChatMessagePanel", children=[toolbar, view, input_panel])
    shadow = SnapshotNode("", "Pane", "shadow_side_example", (-12, 0, -1, 1080))
    root = SnapshotNode("LINE", "Window", "AllInOneWindow", (-1, 0, 1919, 1080), [shadow, left, right])
    for row, name in zip(rows, names):
        row.on_invoke = lambda name=name: setattr(header.element_info, "name", name)
    return root, chat_list, message_list, header


def adapter_for_tree(root):
    adapter = object.__new__(LineUIA)
    adapter.profile = Profile()
    adapter.main, adapter.pid = root, 1
    adapter.cancelled = lambda: False
    adapter.warnings = []
    adapter.allow_chat_switching = False
    adapter.interaction_idle_seconds = 10
    adapter._windows = [root]
    adapter.connect = lambda: root
    adapter.delay = lambda seconds: None
    adapter._native_popup_roots = lambda: []
    return adapter


class QtLineTests(unittest.TestCase):
    def setUp(self):
        self.root, self.chats, self.messages, self.header = build_qt_tree()
        self.adapter = adapter_for_tree(self.root)

    def test_roles_match_qt_lists_and_button_header(self):
        self.assertEqual(line_role(self.chats), "聊天室列表")
        self.assertEqual(line_role(self.messages), "訊息區域")
        self.assertEqual(line_role(self.header), "聊天標題")

    def test_auto_discovery_accepts_button_chat_rows(self):
        self.assertIs(self.adapter.chat_list(), self.chats)
        self.assertIs(self.adapter.message_list(), self.messages)

    def test_chat_names_exclude_preview_and_date(self):
        names = [c.name for c in self.adapter.list_chats()]
        self.assertEqual(names, ["測試聊天室 A", "測試聊天室 B"])
        self.assertTrue(all("SAMPLE_PREVIEW" not in name for name in names))

    def test_open_chat_invokes_exact_row_and_verifies_button_title(self):
        self.adapter.open_chat(Chat("測試聊天室 B"))
        self.assertEqual(self.header.element_info.name, "測試聊天室 B")
        self.assertEqual([c.invocations for c in self.chats.children()], [0, 1])

    def test_wrong_chat_title_is_rejected(self):
        with self.assertRaises(CompatibilityError):
            self.adapter.assert_chat(Chat("不存在的聊天室"))

    def test_comma_in_full_name_can_be_entered_manually(self):
        root, rows, _, header = build_qt_tree(names=("資料, 版本群", "測試聊天室"))
        adapter_for_tree(root).open_chat(Chat("資料, 版本群"))
        self.assertEqual(header.element_info.name, "資料, 版本群")
        self.assertEqual(rows.children()[0].invocations, 0)

    def test_ambiguous_short_names_are_omitted_and_can_use_full_name(self):
        root, _, _, header = build_qt_tree(names=("專案, A", "專案, B", "其他聊天室"))
        adapter = adapter_for_tree(root)
        self.assertEqual([c.name for c in adapter.list_chats()], ["其他聊天室"])
        self.assertTrue(adapter.warnings)
        with self.assertRaises(CompatibilityError):
            adapter.open_chat(Chat("專案"))
        adapter.open_chat(Chat("專案, B"))
        self.assertEqual(header.element_info.name, "專案, B")

    def test_connection_probe_does_not_activate_chat_rows(self):
        report = self.adapter.probe()
        self.assertEqual(report["readable_chat_rows"], 2)
        self.assertEqual(report["chat_row_types"], ["Button"])
        self.assertTrue(report["header_found"])
        self.assertEqual(report["header_type"], "Button")
        self.assertEqual(sum(c.invocations for c in self.chats.children()), 0)

    def test_scoped_diagnostic_excludes_other_chat_previews_and_draft(self):
        report = self.adapter.inspect(current_chat_only=True)
        names = [c["name"] for c in report["controls"]]
        self.assertEqual(report["scope"], "current_chat")
        self.assertTrue(any("測試訊息" in name for name in names))
        self.assertFalse(any("SAMPLE_PREVIEW" in name or "SAMPLE_PRIVATE_DRAFT" in name for name in names))
        self.assertFalse(any(c["class_name"] == "MessageInputPanel" for c in report["controls"]))

    def test_diagnostic_contains_title_role_for_manual_mapping(self):
        report = self.adapter.inspect()
        titles = [c for c in report["controls"] if c["role_hint"] == "聊天標題"]
        self.assertEqual(len(titles), 1)
        self.assertEqual(titles[0]["control_type"], "Button")

    def test_flat_file_row_requires_size_and_time(self):
        self.assertEqual(qt_file_row_hint("發送者, report.pdf, 12.5 KB, 下午 7:10", Profile()), "report.pdf")
        self.assertIsNone(qt_file_row_hint("請看 report.pdf, 下午 7:10", Profile()))

    def test_unverified_file_action_does_not_open_attachment(self):
        root, _, messages, _ = build_qt_tree(messages=("發送者, report.pdf, 12.5 KB, 下午 7:10",))
        adapter = adapter_for_tree(root)
        with self.assertRaisesRegex(CompatibilityError, "目前沒有備份此檔案"):
            adapter.scan(Chat("測試聊天室 A"))
        self.assertEqual(messages.children()[0].invocations, 0)

    def test_regular_qt_messages_are_read_without_activation(self):
        self.assertEqual(self.adapter.scan(Chat("測試聊天室 A")), [])
        self.assertEqual(self.messages.children()[0].invocations, 0)


if __name__ == "__main__":
    unittest.main()
