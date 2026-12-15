from __future__ import annotations

import ctypes
import unittest
from ctypes import wintypes
from types import SimpleNamespace

from linebackup.native_menu import menu_point, pack_screen_point, post_context_menu


def rectangle(left,top,right,bottom):
    return SimpleNamespace(left=left,top=top,right=right,bottom=bottom)


def fake_api(owner=123):
    calls = []
    def is_window(hwnd):
        return True
    def window_pid(hwnd,pointer):
        ctypes.cast(pointer,ctypes.POINTER(wintypes.DWORD)).contents.value = owner
        return 7
    def post(hwnd,message,wparam,lparam):
        calls.append((hwnd,message,wparam,lparam))
        return True
    return SimpleNamespace(IsWindow=is_window,GetWindowThreadProcessId=window_pid,PostMessageW=post),calls


class NativeMenuTests(unittest.TestCase):
    def test_incoming_and_outgoing_menu_point_stays_in_visible_card(self):
        card,viewport = rectangle(364,716,1912,844),rectangle(364,164,1919,958)
        self.assertEqual(menu_point(card,viewport),(460,780))
        self.assertEqual(menu_point(card,viewport,outgoing=True),(1816,780))

    def test_partially_visible_card_uses_clipped_rectangle(self):
        point = menu_point(rectangle(0,-80,200,80),rectangle(0,0,200,500))
        self.assertEqual(point,(50,40))

    def test_offscreen_and_zero_size_card_are_rejected(self):
        for card in (rectangle(0,0,0,0),rectangle(0,-100,200,-10)):
            with self.subTest(card=card):
                with self.assertRaises(ValueError):
                    menu_point(card,rectangle(0,0,200,500))

    def test_screen_coordinates_are_packed_in_signed_word_range(self):
        self.assertEqual(pack_screen_point(-20,100), (100<<16)|65516)
        for point in ((-32769,0),(32768,0),(0,-32769),(0,32768)):
            with self.subTest(point=point):
                with self.assertRaises(ValueError):
                    pack_screen_point(*point)

    def test_context_message_targets_only_the_owned_window(self):
        api,calls = fake_api()
        post_context_menu(456,123,(460,780),_api=api)
        self.assertEqual(calls,[(456,0x007B,456,pack_screen_point(460,780))])

    def test_other_process_window_is_rejected_without_posting(self):
        api,calls = fake_api(owner=999)
        with self.assertRaises(PermissionError):
            post_context_menu(456,123,(460,780),_api=api)
        self.assertEqual(calls,[])

    def test_broadcast_and_invalid_handles_are_rejected(self):
        api,calls = fake_api()
        for handle in (0,-1,0xFFFF):
            with self.subTest(handle=handle):
                with self.assertRaises(ValueError):
                    post_context_menu(handle,123,(460,780),_api=api)
        self.assertEqual(calls,[])

    def test_destroyed_window_is_rejected_without_posting(self):
        api,calls = fake_api()
        api.IsWindow = lambda handle:False
        with self.assertRaises(OSError):
            post_context_menu(456,123,(460,780),_api=api)
        self.assertEqual(calls,[])


if __name__=="__main__":
    unittest.main()
