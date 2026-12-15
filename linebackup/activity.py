"""Read activity timestamps only. This module does not collect keys or inject input."""
from __future__ import annotations

import ctypes
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Activity:
    idle_seconds: float
    foreground_pid: int


def elapsed_idle_seconds(now_ms: int, last_input_ms: int) -> float:
    elapsed = ((now_ms & 0xFFFFFFFF) - last_input_ms) & 0xFFFFFFFF
    # A future/out-of-order event should never be interpreted as prolonged idle.
    return 0.0 if elapsed > 0x7FFFFFFF else elapsed / 1000


def windows_activity() -> Activity:
    if os.name != "nt":
        raise OSError("需要 Windows 才能確認輸入狀態。")
    from ctypes import wintypes

    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32.GetLastInputInfo.argtypes = [ctypes.POINTER(LASTINPUTINFO)]
    user32.GetLastInputInfo.restype = wintypes.BOOL
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    kernel32.GetTickCount64.argtypes = []
    kernel32.GetTickCount64.restype = ctypes.c_ulonglong
    info = LASTINPUTINFO()
    info.cbSize = ctypes.sizeof(info)
    if not user32.GetLastInputInfo(ctypes.byref(info)):
        raise OSError(ctypes.get_last_error(), "無法確認最後輸入時間")
    pid = wintypes.DWORD()
    foreground = user32.GetForegroundWindow()
    if not foreground or not user32.GetWindowThreadProcessId(foreground, ctypes.byref(pid)):
        raise OSError("無法確認前景視窗")
    return Activity(elapsed_idle_seconds(kernel32.GetTickCount64(), info.dwTime), int(pid.value))


def interaction_permission(activity: Activity, line_pids: set[int], idle_seconds=10.0) -> tuple[bool, str]:
    if activity.idle_seconds < idle_seconds:
        return False, "正在使用鍵盤或滑鼠，等待閒置後再操作 LINE"
    if activity.foreground_pid not in line_pids:
        return False, "LINE 不在前景，暫緩需要切換或另存視窗的操作"
    return True, ""
