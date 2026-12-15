from __future__ import annotations

import itertools
import json
import tempfile
import threading
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from linebackup.config import Chat, Settings
from linebackup.core import CompatibilityError
from linebackup.engine import BackupEngine
from linebackup.uia import legacy_interface
from test_docx_card import download_fixture, sample_document
from test_qt_line import SnapshotNode


class MenuCompatibilityTests(unittest.TestCase):
    def test_legacy_only_save_action_downloads_docx_without_opening_attachment(self):
        adapter,state,row,_,save,_ = download_fixture()
        del save.iface_invoke
        save.iface_legacy_iaccessible = SimpleNamespace(DoDefaultAction=save._invoke)
        item = adapter.scan(Chat("測試聊天室 A"))[0]
        with tempfile.TemporaryDirectory() as tmp:
            with patch("linebackup.uia.wait_until_complete",side_effect=lambda path,*args:path):
                result = adapter.download(Chat("測試聊天室 A"),item,Path(tmp),30)
            self.assertEqual(result.read_bytes(),sample_document())
        self.assertEqual(save.invocations,1)
        self.assertEqual(row.invocations,0)
        self.assertEqual(adapter.last_download_diagnostic["attempts"][-1]["method"],"LegacyIAccessible")

    def test_generic_popup_and_text_menu_item_are_supported(self):
        adapter,state,row,menu,save,_ = download_fixture()
        menu.element_info.control_type = "Pane"
        menu.element_info.class_name = "Qt5152QWindowPopupSaveBits"
        for child in menu.children():
            child.element_info.control_type = "Text"
        item = adapter.scan(Chat("測試聊天室 A"))[0]
        adapter._invoke_context_save(item)
        self.assertTrue(state["dialog"])
        self.assertEqual(save.invocations,1)
        self.assertEqual(menu.children()[0].invocations,0)
        self.assertEqual(row.invocations,0)

    def test_no_menu_after_successful_uia_return_tries_native_message_once(self):
        adapter,state,row,_,save,_ = download_fixture()
        adapter._show_file_context_menu = lambda control:"uia"
        item = adapter.scan(Chat("測試聊天室 A"))[0]
        with patch.object(adapter,"_post_file_context_menu",side_effect=lambda control:state.update(menu=True)) as native, \
                patch("linebackup.uia.time.monotonic",side_effect=itertools.count(0,.6)):
            adapter._invoke_context_save(item)
        native.assert_called_once_with(row)
        self.assertEqual(save.invocations,1)
        self.assertEqual(row.invocations,0)

    def test_readable_menu_does_not_trigger_a_second_context_menu(self):
        adapter,state,row,menu,_,_ = download_fixture()
        menu.nodes = [menu.nodes[0]]
        item = adapter.scan(Chat("測試聊天室 A"))[0]
        with patch.object(adapter,"_post_file_context_menu") as native, \
                patch("linebackup.uia.time.monotonic",side_effect=[0,2,6]):
            with self.assertRaisesRegex(CompatibilityError,"已讀到選單"):
                adapter._invoke_context_save(item)
        native.assert_not_called()
        self.assertEqual(row.invocations,0)

    def test_no_menu_failure_keeps_attempt_details_and_is_distinct(self):
        adapter,_,row,_,_,_ = download_fixture()
        adapter._show_file_context_menu = lambda control:"native"
        item = adapter.scan(Chat("測試聊天室 A"))[0]
        with patch.object(adapter,"_post_file_context_menu") as native, \
                patch("linebackup.uia.time.monotonic",side_effect=[0,0,6]):
            with self.assertRaisesRegex(CompatibilityError,"尚未讀到檔案選單"):
                adapter._invoke_context_save(item)
        native.assert_not_called()
        self.assertEqual(adapter.last_download_diagnostic["menus"],[])
        self.assertEqual(row.invocations,0)

    def test_disallowed_actions_are_never_invoked_even_with_legacy_pattern(self):
        adapter,_,row,menu,_,_ = download_fixture()
        forbidden = [SnapshotNode(name,"MenuItem") for name in ("回覆","分享","刪除","傳送至Keep筆記","檢舉","開啟檔案")]
        for node in forbidden:
            node.iface_legacy_iaccessible = SimpleNamespace(DoDefaultAction=node._invoke)
        menu.nodes = forbidden
        item = adapter.scan(Chat("測試聊天室 A"))[0]
        with patch("linebackup.uia.time.monotonic",side_effect=[0,0,6]):
            with self.assertRaisesRegex(CompatibilityError,"沒有可操作"):
                adapter._invoke_context_save(item)
        self.assertTrue(all(node.invocations==0 for node in forbidden))
        self.assertEqual(row.invocations,0)
        labels = [entry["name"] for entry in adapter.last_download_diagnostic["menus"][0]["items"]]
        self.assertIn("刪除",labels)

    def test_disabled_save_action_is_not_invoked(self):
        adapter,_,row,_,save,_ = download_fixture()
        save.is_enabled = lambda:False
        item = adapter.scan(Chat("測試聊天室 A"))[0]
        with patch("linebackup.uia.time.monotonic",side_effect=[0,0,6]):
            with self.assertRaisesRegex(CompatibilityError,"沒有可操作"):
                adapter._invoke_context_save(item)
        self.assertEqual(save.invocations,0)
        self.assertEqual(row.invocations,0)

    def test_foreign_process_popup_is_excluded(self):
        adapter,_,_,_,_,_ = download_fixture()
        foreign = SnapshotNode("","Menu","QMenu",children=[SnapshotNode("另存新檔","MenuItem",patterns=("invoke",))])
        foreign.element_info.process_id = 999
        adapter._native_popup_roots = lambda:[foreign]
        self.assertEqual(adapter._visible_context_menus(),[])
        self.assertEqual(foreign.children()[0].invocations,0)

    def test_native_handle_popup_is_discovered_and_deduplicated(self):
        adapter,state,_,menu,_,_ = download_fixture()
        adapter._native_popup_roots = lambda:[menu]
        state["menu"] = True
        self.assertEqual(adapter._visible_context_menus(),[menu])

    def test_diagnostic_reports_legacy_action_without_executing_it(self):
        adapter,state,row,_,save,_ = download_fixture()
        del save.iface_invoke
        save.iface_legacy_iaccessible = SimpleNamespace(DoDefaultAction=save._invoke)
        state["menu"] = True
        report = adapter.inspect(current_chat_only=True)
        actions = [entry["action"] for menu in report["context_menus"] for entry in menu["items"]]
        self.assertIn("LegacyIAccessible",actions)
        self.assertEqual(save.invocations,0)
        self.assertEqual(row.invocations,0)

    def test_missing_wrapper_property_uses_raw_pattern_lookup(self):
        node = SnapshotNode("另存新檔","MenuItem")
        raw = object()
        node.element_info.element = raw
        interface = SimpleNamespace(DoDefaultAction=lambda:None)
        calls = []
        package,defines = types.ModuleType("pywinauto"),types.ModuleType("pywinauto.uia_defines")
        def lookup(element,name):
            calls.append((element,name))
            return interface
        defines.get_elem_interface = lookup
        package.uia_defines = defines
        with patch.dict("sys.modules",{"pywinauto":package,"pywinauto.uia_defines":defines}):
            self.assertIs(legacy_interface(node),interface)
        self.assertEqual(calls,[(raw,"LegacyIAccessible")])

    def test_engine_preserves_failure_diagnostic_and_never_announces_success(self):
        adapter,_,row,menu,_,_ = download_fixture()
        menu.nodes = [menu.nodes[0]]
        item = adapter.scan(Chat("測試聊天室 A"))[0]
        with patch("linebackup.uia.time.monotonic",side_effect=[0,0,6]):
            try:
                adapter._invoke_context_save(item)
            except CompatibilityError as exc:
                failure = str(exc)
        def fail_download(*args):
            raise CompatibilityError(failure)
        adapter.download = fail_download
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            settings = Settings(backup_root=str(base/'backup'),chats=[Chat("測試聊天室 A")],include_existing=True)
            events = []
            BackupEngine(settings,base/'state',adapter,threading.Event(),lambda event,value:events.append((event,value))).run(once=True)
            target = base/'state/LINE下載診斷.json'
            report = json.loads(target.read_text(encoding='utf-8'))
            self.assertEqual(report['filename'],item.filename)
            self.assertEqual(report['menu']['menus'][0]['items'][0]['name'],'開啟檔案')
            self.assertTrue(any(event=='warning' and str(target) in value for event,value in events))
            self.assertFalse(any(event=='backup' for event,_ in events))
            self.assertFalse(list((base/'backup').rglob('*.docx')))
        self.assertEqual(row.invocations,0)


if __name__=='__main__':
    unittest.main()
