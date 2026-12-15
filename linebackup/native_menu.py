"""Programmatic WM_CONTEXTMENU fallback; no mouse movement or key injection."""
from __future__ import annotations

import ctypes
import os


def menu_point(card, viewport, outgoing=False) -> tuple[int,int]:
    left, right = max(card.left,viewport.left), min(card.right,viewport.right)
    top, bottom = max(card.top,viewport.top), min(card.bottom,viewport.bottom)
    if right-left<8 or bottom-top<8:
        raise ValueError("檔案卡片不在可見訊息區域")
    inset = min(96,(right-left)//4)
    x = right-inset if outgoing else left+inset
    return int(x), int((top+bottom)//2)


def pack_screen_point(x: int, y: int) -> int:
    if not (-32768<=x<=32767 and -32768<=y<=32767):
        raise ValueError("選單位置超出 Windows 訊息可表示的範圍")
    return (x & 0xFFFF) | ((y & 0xFFFF)<<16)


def post_context_menu(hwnd: int, expected_pid: int, point: tuple[int,int], _api=None) -> None:
    if hwnd in (0,-1,0xFFFF) or expected_pid<=0:
        raise ValueError("無效的 LINE 視窗控制代碼")
    if os.name!="nt" and _api is None:
        raise OSError("Windows 選單訊息僅能在 Windows 使用")
    from ctypes import wintypes
    api = _api if _api is not None else ctypes.WinDLL("user32",use_last_error=True)
    api.IsWindow.argtypes = [wintypes.HWND]
    api.IsWindow.restype = wintypes.BOOL
    api.GetWindowThreadProcessId.argtypes = [wintypes.HWND,ctypes.POINTER(wintypes.DWORD)]
    api.GetWindowThreadProcessId.restype = wintypes.DWORD
    api.PostMessageW.argtypes = [wintypes.HWND,wintypes.UINT,wintypes.WPARAM,wintypes.LPARAM]
    api.PostMessageW.restype = wintypes.BOOL
    owner = wintypes.DWORD()
    if not api.IsWindow(hwnd) or not api.GetWindowThreadProcessId(hwnd,ctypes.byref(owner)):
        raise OSError("LINE 視窗已無法使用")
    if owner.value!=expected_pid:
        raise PermissionError("視窗不屬於目前的 LINE 程序，已取消選單操作")
    if not api.PostMessageW(hwnd,0x007B,hwnd,pack_screen_point(*point)):
        raise OSError(ctypes.get_last_error(),"LINE 無法接收選單訊息")
