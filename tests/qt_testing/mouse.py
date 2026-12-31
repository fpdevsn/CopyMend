# SPDX-License-Identifier: GPL-3.0-or-later
"""
qt_testing.mouse: simulated mouse through PostMessage (sent to this process's own windows; the cursor does not move)
================================================================
This goes through Qt's real native message path (same as a real click) and can reproduce three double-click scenarios:
  "native": a double click as judged by Windows (DOWN, UP, DBLCLK, UP)
  "drift": the cursor drifts away and back between clicks (common on touchpads; Windows still counts a double
           click, Qt does not)
  "fast": two quick presses, but Windows sends no double-click message (DOWN, UP, DOWN, UP)
Coordinates: logical widget coordinates are converted to real pixels of the main window client area
(x devicePixelRatio).
Only usable on the real Windows display platform with the window already shown (WA_DontShowOnScreen is fine).
"""
from __future__ import annotations

import sys
from typing import Callable, Optional

__all__ = ["WM_MOUSEMOVE", "WM_LBUTTONDOWN", "WM_LBUTTONUP", "WM_LBUTTONDBLCLK", "SCENARIOS",
           "client_lparam", "post_mouse", "post_click", "post_double_click"]

WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP, WM_LBUTTONDBLCLK = 0x0200, 0x0201, 0x0202, 0x0203
MK_LBUTTON = 0x0001
SCENARIOS = ("native", "drift", "fast")


def _post():
    import ctypes
    from ctypes import wintypes

    u32 = ctypes.windll.user32
    u32.PostMessageW.argtypes = [wintypes.HWND, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM]
    u32.PostMessageW.restype = wintypes.BOOL
    return u32.PostMessageW


def client_lparam(widget, pt) -> int:
    """Logical coordinates on widget -> lParam in real pixels of the main window client area"""
    from PySide6.QtCore import QPoint

    win = widget.window()
    p = widget.mapTo(win, QPoint(int(pt.x()), int(pt.y())))
    dpr = win.devicePixelRatioF()
    x, y = int(round(p.x() * dpr)), int(round(p.y() * dpr))
    return ((y & 0xFFFF) << 16) | (x & 0xFFFF)


def post_mouse(widget, msg: int, pt, wparam: int = 0) -> bool:
    if sys.platform != "win32":
        return False
    from .realcheck import is_own_window

    hwnd = int(widget.window().winId())
    if not is_own_window(hwnd):
        return False
    return bool(_post()(hwnd, msg, wparam, client_lparam(widget, pt)))


def _wait(pump: Optional[Callable[[int], None]], ms: int) -> None:
    if pump is not None:
        pump(ms)
    else:
        from PySide6.QtTest import QTest

        QTest.qWait(ms)


def post_click(widget, pt, pump: Optional[Callable[[int], None]] = None, settle_ms: int = 60) -> None:
    post_mouse(widget, WM_MOUSEMOVE, pt)
    post_mouse(widget, WM_LBUTTONDOWN, pt, MK_LBUTTON)
    post_mouse(widget, WM_LBUTTONUP, pt)
    _wait(pump, settle_ms)


def post_double_click(widget, pt, scenario: str = "native", pump: Optional[Callable[[int], None]] = None,
                      drift_px: int = 14, settle_ms: int = 350) -> None:
    """One of the three double-click scenarios (see module docstring); then waits settle_ms for events to be handled"""
    from PySide6.QtCore import QPoint

    if scenario not in SCENARIOS:
        raise ValueError(f"scenario must be one of {', '.join(SCENARIOS)} (got {scenario!r})")
    p = QPoint(int(pt.x()), int(pt.y()))
    post_mouse(widget, WM_MOUSEMOVE, p)
    post_mouse(widget, WM_LBUTTONDOWN, p, MK_LBUTTON)
    post_mouse(widget, WM_LBUTTONUP, p)
    _wait(pump, 60)
    if scenario == "drift":
        post_mouse(widget, WM_MOUSEMOVE, p + QPoint(drift_px, 3))
        _wait(pump, 30)
        p2 = p + QPoint(1, 1)
        post_mouse(widget, WM_MOUSEMOVE, p2)
        post_mouse(widget, WM_LBUTTONDBLCLK, p2, MK_LBUTTON)
        post_mouse(widget, WM_LBUTTONUP, p2)
    elif scenario == "native":
        post_mouse(widget, WM_LBUTTONDBLCLK, p, MK_LBUTTON)
        post_mouse(widget, WM_LBUTTONUP, p)
    else:
        post_mouse(widget, WM_LBUTTONDOWN, p, MK_LBUTTON)
        post_mouse(widget, WM_LBUTTONUP, p)
    _wait(pump, settle_ms)
