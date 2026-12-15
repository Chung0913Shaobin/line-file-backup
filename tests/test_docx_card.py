from __future__ import annotations

import io
import tempfile
import threading
import types
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from linebackup.config import Chat, Profile, Settings
from linebackup.core import CompatibilityError, ObservationDeferred, digest_file
from linebackup.engine import BackupEngine
from linebackup.uia import normalize_action, parse_qt_file_message
from test_qt_line import SnapshotNode, adapter_for_tree, build_qt_tree


def sample_document():
    stream = io.BytesIO()
    with zipfile.ZipFile(stream,"w") as document:
        document.writestr('[Content_Types].xml','<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>')
        document.writestr('word/document.xml','<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Sample</w:t></w:r></w:p></w:body></w:document>')
    return stream.getvalue()


def download_fixture(proposed_name="安全規則_(含表).docx"):
    filename = "安全規則_(含表).docx"
    root, _, messages, _ = build_qt_tree(messages=("2026年11月13日",f"測試聊天室 A, 檔案, {filename}, 下午 10:02"))
    row = messages.children()[1]
    row.on_invoke = lambda: (_ for _ in ()).throw(AssertionError("Attachment must not be opened"))
    adapter = adapter_for_tree(root)
    adapter.interaction_allowed = lambda:(True,"")
    state = {"menu":False,"dialog":False,"value":proposed_name,"menu_calls":0,"saved":None}
    edit = SnapshotNode("檔案名稱","Edit")
    edit.element_info.automation_id = "1001"
    def set_value(value):
        state["value"] = value
        edit.iface_value.CurrentValue = value
    edit.iface_value = SimpleNamespace(CurrentValue=proposed_name,SetValue=set_value)
    save = SnapshotNode("儲存(&S)","Button",patterns=("invoke",))
    save.element_info.automation_id = "1"
    def write_file():
        state["saved"] = Path(state["value"])
        state["saved"].write_bytes(sample_document())
        state["dialog"] = False
    save.on_invoke = write_file
    cancel = SnapshotNode("取消(&C)","Button",patterns=("invoke",))
    cancel.element_info.automation_id = "2"
    cancel.on_invoke = lambda:state.update(dialog=False)
    dialog = SnapshotNode("另存新檔","Window","#32770",children=[edit,save,cancel])
    open_item = SnapshotNode("開啟檔案","MenuItem",patterns=("invoke",))
    open_item.on_invoke = lambda: (_ for _ in ()).throw(AssertionError("Open menu action must not be invoked"))
    save_item = SnapshotNode("另存新檔(&A)...","MenuItem",patterns=("invoke",))
    save_item.on_invoke = lambda:state.update(menu=False,dialog=True)
    menu = SnapshotNode("","Menu","QMenu",children=[open_item,save_item])
    def windows(**kwargs):
        return [root]+([menu] if state["menu"] else [])+([dialog] if state["dialog"] else [])
    adapter.desktop = SimpleNamespace(windows=windows)
    def show(control):
        assert control is row
        state["menu_calls"] += 1
        state["menu"] = True
    adapter._show_file_context_menu = show
    return adapter,state,row,menu,save_item,cancel


class QtFileParsingTests(unittest.TestCase):
    def test_docx_without_size_is_recognized(self):
        parsed = parse_qt_file_message("測試者, 檔案, 工作規則_(含表).docx, 下午 10:02",Profile())
        self.assertEqual(parsed[0],"工作規則_(含表).docx")
        self.assertIsNone(parsed[2])

    def test_formats_are_not_limited_to_pdf(self):
        for extension in ("docx","pdf","xlsx","pptx","zip","txt"):
            with self.subTest(extension=extension):
                parsed = parse_qt_file_message(f"測試者, 檔案, sample.{extension}, 下午 10:02",Profile())
                self.assertEqual(parsed[0],f"sample.{extension}")

    def test_commas_in_filename_and_sender_are_preserved(self):
        parsed = parse_qt_file_message("測試, 聯絡人, 檔案, 報告, 新版.docx, 下午 10:02",Profile(),"測試, 聯絡人")
        self.assertEqual(parsed[0],"報告, 新版.docx")

    def test_own_file_read_marker_is_accepted(self):
        self.assertEqual(parse_qt_file_message("檔案, sample.docx, 下午 10:02, 已讀",Profile())[0],"sample.docx")

    def test_read_status_change_does_not_change_message_identity(self):
        root,_,messages,_ = build_qt_tree(messages=("2026年11月13日","檔案, sample.docx, 下午 10:02, 已傳送"))
        adapter = adapter_for_tree(root)
        before = adapter.scan(Chat("測試聊天室 A"))[0]
        messages.children()[1].element_info.name = "檔案, sample.docx, 下午 10:02, 已讀"
        after = adapter.scan(Chat("測試聊天室 A"))[0]
        self.assertEqual(before.key,after.key)
        self.assertEqual(before.metadata,after.metadata)

    def test_outgoing_filter_is_respected(self):
        self.assertIsNone(parse_qt_file_message("檔案, sample.docx, 下午 10:02, 已讀",Profile(outgoing_regex=r"^檔案,")))

    def test_plain_text_url_and_missing_time_are_not_file_messages(self):
        for text in ("請看 sample.docx, 下午 10:02","測試者, 檔案, https://example.test/sample.docx, 下午 10:02",
                     "測試者, 檔案, sample.docx", "測試者, 檔案, ../../sample.docx, 下午 10:02"):
            with self.subTest(text=text):
                self.assertIsNone(parse_qt_file_message(text,Profile()))

    def test_same_filename_and_time_on_different_days_have_different_keys(self):
        root,_,_,_ = build_qt_tree(messages=("2026年11月12日","測試者, 檔案, sample.docx, 下午 10:02",
                                           "2026年11月13日","測試者, 檔案, sample.docx, 下午 10:02"))
        files = adapter_for_tree(root).scan(Chat("測試聊天室 A"))
        self.assertEqual(len(files),2)
        self.assertNotEqual(files[0].key,files[1].key)

    def test_identical_ambiguous_file_cards_are_rejected(self):
        root,_,_,_ = build_qt_tree(messages=("測試者, 檔案, sample.docx, 下午 10:02",)*2)
        with self.assertRaises(CompatibilityError):
            adapter_for_tree(root).scan(Chat("測試聊天室 A"))


class ContextMenuTests(unittest.TestCase):
    def test_menu_accelerators_and_ellipsis_are_normalized(self):
        self.assertEqual(normalize_action("另存新檔(&A)..."),"另存新檔")
        self.assertEqual(normalize_action("Save &As…\tCtrl+Shift+S"),"save as")
        self.assertNotEqual(normalize_action("儲存至Keep筆記"),"儲存")

    def test_save_menu_download_never_invokes_the_file(self):
        adapter,state,row,menu,save_item,_ = download_fixture()
        item = adapter.scan(Chat("測試聊天室 A"))[0]
        self.assertEqual(item.action_mode,"context_menu")
        with tempfile.TemporaryDirectory() as tmp:
            with patch("linebackup.uia.wait_until_complete",side_effect=lambda path,*args: path):
                path = adapter.download(Chat("測試聊天室 A"),item,Path(tmp)/"stage",30)
            self.assertEqual(path.read_bytes(),sample_document())
        self.assertEqual(state["menu_calls"],1)
        self.assertEqual(save_item.invocations,1)
        self.assertEqual(menu.children()[0].invocations,0)
        self.assertEqual(row.invocations,0)

    def test_parent_context_menu_cannot_save_another_document_as_the_attachment(self):
        adapter,state,row,_,_,cancel = download_fixture(proposed_name="conversation.txt")
        item = adapter.scan(Chat("測試聊天室 A"))[0]
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(CompatibilityError,"原始檔名"):
                adapter.download(Chat("測試聊天室 A"),item,Path(tmp)/"stage",30)
        self.assertIsNone(state["saved"])
        self.assertEqual(cancel.invocations,1)
        self.assertEqual(row.invocations,0)

    def test_preexisting_menu_is_not_reused(self):
        adapter,state,row,_,_,_ = download_fixture()
        state["menu"] = True
        item = adapter.scan(Chat("測試聊天室 A"))[0]
        with self.assertRaises(ObservationDeferred):
            adapter._invoke_context_save(item)
        self.assertEqual(state["menu_calls"],0)
        self.assertEqual(row.invocations,0)

    def test_changed_card_waits_for_rescan_before_opening_menu(self):
        adapter,state,row,_,_,_ = download_fixture()
        item = adapter.scan(Chat("測試聊天室 A"))[0]
        row.element_info.name = "測試者, 檔案, other.docx, 下午 10:03"
        with self.assertRaisesRegex(ObservationDeferred,"已變動"):
            adapter._invoke_context_save(item)
        self.assertEqual(state["menu_calls"],0)
        self.assertEqual(row.invocations,0)

    def test_open_only_menu_is_not_an_allowed_fallback(self):
        adapter,state,row,menu,_,_ = download_fixture()
        menu.nodes = [menu.nodes[0]]
        item = adapter.scan(Chat("測試聊天室 A"))[0]
        with patch("linebackup.uia.time.monotonic",side_effect=[0,0,6]):
            with self.assertRaisesRegex(CompatibilityError,"沒有可操作"):
                adapter._invoke_context_save(item)
        self.assertEqual(menu.children()[0].invocations,0)
        self.assertEqual(row.invocations,0)

    def test_diagnostic_includes_visible_context_menu_labels(self):
        adapter,state,_,_,_,_ = download_fixture()
        state["menu"] = True
        report = adapter.inspect(current_chat_only=True)
        self.assertTrue(report["app_version"])
        self.assertTrue(any("另存新檔" in item["name"] for menu in report["context_menus"] for item in menu["items"]))

    def test_full_pipeline_backs_up_docx_bytes_and_only_then_notifies(self):
        adapter,state,row,_,_,_ = download_fixture()
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            events = []
            settings = Settings(backup_root=str(base/"backup"),chats=[Chat("測試聊天室 A")],include_existing=True)
            def emit(event,value):
                if event=="backup":
                    self.assertEqual(Path(value.destination).read_bytes(),sample_document())
                    self.assertEqual(digest_file(Path(value.destination)),value.sha256)
                events.append((event,value))
            with patch("linebackup.uia.wait_until_complete",side_effect=lambda path,*args:path):
                BackupEngine(settings,base/"state",adapter,threading.Event(),emit).run(once=True)
            self.assertEqual(len([event for event,_ in events if event=="backup"]),1)
            self.assertEqual(row.invocations,0)

    def test_first_scan_ignore_is_visible_to_user_and_does_not_download(self):
        adapter,state,row,_,_,_ = download_fixture()
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            events = []
            settings = Settings(backup_root=str(base/"backup"),chats=[Chat("測試聊天室 A")],include_existing=False)
            BackupEngine(settings,base/"state",adapter,threading.Event(),lambda event,value:events.append((event,value))).run(once=True)
            self.assertEqual(state["menu_calls"],0)
            self.assertTrue(any("略過首次掃描" in value for event,value in events if event=="activity"))
            self.assertFalse(any(event=="backup" for event,_ in events))


class NativeMenuBridgeTests(unittest.TestCase):
    def test_interface_failure_tries_context_message_without_default_invoke(self):
        adapter = adapter_for_tree(build_qt_tree()[0])
        adapter.interaction_allowed = lambda:(True,"")
        row = adapter.message_list().children()[0]
        package,client = types.ModuleType("comtypes"),types.ModuleType("comtypes.client")
        client.GetModule = lambda name:(_ for _ in ()).throw(RuntimeError("unsupported"))
        package.client = client
        with patch.dict("sys.modules",{"comtypes":package,"comtypes.client":client}), \
                patch.object(adapter,"_post_file_context_menu") as native:
            adapter._show_file_context_menu(row)
        native.assert_called_once_with(row)
        self.assertEqual(row.invocations,0)

    def test_interface_error_after_menu_appeared_does_not_post_second_menu(self):
        adapter = adapter_for_tree(build_qt_tree()[0])
        adapter.interaction_allowed = lambda:(True,"")
        row = adapter.message_list().children()[0]
        package,client = types.ModuleType("comtypes"),types.ModuleType("comtypes.client")
        client.GetModule = lambda name:(_ for _ in ()).throw(RuntimeError("partial success"))
        package.client = client
        with patch.dict("sys.modules",{"comtypes":package,"comtypes.client":client}), \
                patch.object(adapter,"_visible_context_menus",return_value=[object()]), \
                patch.object(adapter,"_post_file_context_menu") as native:
            adapter._show_file_context_menu(row)
        native.assert_not_called()
        self.assertEqual(row.invocations,0)

    def test_element3_context_menu_is_used_without_default_invoke(self):
        adapter = adapter_for_tree(build_qt_tree()[0])
        adapter.interaction_allowed = lambda:(True,"")
        row = adapter.message_list().children()[0]
        called = []
        interface = object()
        pointer = SimpleNamespace(ShowContextMenu=lambda:called.append("show_context_menu"))
        row.element_info.element = SimpleNamespace(QueryInterface=lambda target:pointer if target is interface else None)
        package,client = types.ModuleType("comtypes"),types.ModuleType("comtypes.client")
        client.GetModule = lambda name:SimpleNamespace(IUIAutomationElement3=interface)
        package.client = client
        with patch.dict("sys.modules",{"comtypes":package,"comtypes.client":client}):
            adapter._show_file_context_menu(row)
        self.assertEqual(called,["show_context_menu"])
        self.assertEqual(row.invocations,0)

    def test_unsupported_interface_does_not_invoke_or_open_document(self):
        adapter = adapter_for_tree(build_qt_tree()[0])
        adapter.interaction_allowed = lambda:(True,"")
        row = adapter.message_list().children()[0]
        row.element_info.element = SimpleNamespace(QueryInterface=lambda target:(_ for _ in ()).throw(RuntimeError("unsupported")))
        package,client = types.ModuleType("comtypes"),types.ModuleType("comtypes.client")
        client.GetModule = lambda name:SimpleNamespace(IUIAutomationElement3=object())
        package.client = client
        with patch.dict("sys.modules",{"comtypes":package,"comtypes.client":client}):
            with self.assertRaisesRegex(CompatibilityError,"尚未備份"):
                adapter._show_file_context_menu(row)
        self.assertEqual(row.invocations,0)


if __name__=="__main__":
    unittest.main()
