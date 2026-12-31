# SPDX-License-Identifier: GPL-3.0-or-later
"""
qt_testing.realcheck: helpers for tests with real windows (they appear on the screen, so nobody should be working on
the computer at that moment)
================================================================
  session_state()          Session state: console / rdp (RDP connected) / rdp_disconnected / locked /
                           no_frames (display off, no frames) / not_windows
                           These tests give useful results only in states with visible=True.
  print_window(win, path)  Capture this process's own window (title bar included) with Win32 PrintWindow; windows
                           of other processes are always refused, so nothing else on the screen can get into a picture.
  Watchdog                 Watchdog thread: if the main loop makes no progress for the given time, record the step
                           it is stuck on and exit (default hard_exit(3))
  screens_in_test_order()  Screens from smallest to largest scale, non-integer scales (175%) first; returns names
                           only (no QScreen is kept)
  find_screen(name) / place_on_screen(win, name)   Put the window on a given screen
  native_matches_qt(win)   Whether the real client area pixels equal Qt's size x scale (a mismatch leaves unpainted
                           black areas)
  hard_exit(code)          End itself with TerminateProcess (so a crash during exit is not mistaken for a failure)
The helpers never change the session, wake the screen or move the real mouse pointer.
"""
from __future__ import annotations

import sys
import threading
import time
from dataclasses import dataclass
from typing import Callable, List, Optional

from .render import hard_exit  # noqa: F401

__all__ = ["SessionState", "session_state", "print_window", "Watchdog", "screens_in_test_order", "find_screen",
           "place_on_screen", "native_matches_qt", "hard_exit", "is_own_window"]


@dataclass(frozen=True)
class SessionState:
    kind: str           # console / rdp / rdp_disconnected / locked / no_frames / not_windows
    visible: bool       # whether there is a visible desktop (real-machine checks allowed)
    remote: bool
    detail: str

    def describe(self) -> str:
        return {
            "console": "console", "rdp": "remote desktop connected", "rdp_disconnected": "remote desktop disconnected",
            "locked": "locked", "no_frames": "display is off (no frames)", "not_windows": "not Windows",
        }.get(self.kind, self.kind) + (f" ({self.detail})" if self.detail else "")


def _frames_advancing(wait_s: float = 0.25) -> Optional[bool]:
    """Whether DWM is producing frames (it does not when the display is off for idleness); None if unavailable"""
    try:
        import ctypes

        class TimingInfo(ctypes.Structure):
            _fields_ = [("cbSize", ctypes.c_uint32), ("rateRefresh", ctypes.c_uint64), ("qpcRefreshPeriod", ctypes.c_uint64),
                        ("rateCompose", ctypes.c_uint64), ("qpcVBlank", ctypes.c_uint64), ("cRefresh", ctypes.c_uint64),
                        ("cDXRefresh", ctypes.c_uint32), ("qpcCompose", ctypes.c_uint64), ("cFrame", ctypes.c_uint64),
                        ("cDXPresent", ctypes.c_uint32), ("cRefreshFrame", ctypes.c_uint64), ("cFrameSubmitted", ctypes.c_uint64),
                        ("cDXPresentSubmitted", ctypes.c_uint32), ("cFrameConfirmed", ctypes.c_uint64),
                        ("cDXPresentConfirmed", ctypes.c_uint32), ("cRefreshConfirmed", ctypes.c_uint64),
                        ("cDXRefreshConfirmed", ctypes.c_uint32), ("cFramesLate", ctypes.c_uint64),
                        ("cFramesOutstanding", ctypes.c_uint32), ("cFrameDisplayed", ctypes.c_uint64),
                        ("qpcFrameDisplayed", ctypes.c_uint64), ("cRefreshFrameDisplayed", ctypes.c_uint64),
                        ("cFrameComplete", ctypes.c_uint64), ("qpcFrameComplete", ctypes.c_uint64),
                        ("cFramePending", ctypes.c_uint64), ("qpcFramePending", ctypes.c_uint64),
                        ("cFramesDisplayed", ctypes.c_uint64), ("cFramesComplete", ctypes.c_uint64),
                        ("cFramesPending", ctypes.c_uint64), ("cFramesAvailable", ctypes.c_uint64),
                        ("cFramesDropped", ctypes.c_uint64), ("cFramesMissed", ctypes.c_uint64),
                        ("cRefreshNextDisplayed", ctypes.c_uint64), ("cRefreshNextPresented", ctypes.c_uint64),
                        ("cRefreshesDisplayed", ctypes.c_uint64), ("cRefreshesPresented", ctypes.c_uint64),
                        ("cRefreshStarted", ctypes.c_uint64), ("cPixelsReceived", ctypes.c_uint64),
                        ("cPixelsDrawn", ctypes.c_uint64), ("cBuffersEmpty", ctypes.c_uint64)]

        dwm = ctypes.windll.dwmapi
        dwm.DwmGetCompositionTimingInfo.argtypes = [ctypes.c_void_p, ctypes.POINTER(TimingInfo)]
        dwm.DwmGetCompositionTimingInfo.restype = ctypes.c_long

        def read() -> Optional[int]:
            ti = TimingInfo()
            ti.cbSize = ctypes.sizeof(TimingInfo)
            if dwm.DwmGetCompositionTimingInfo(None, ctypes.byref(ti)) != 0:
                return None
            return int(ti.cRefresh)

        a = read()
        time.sleep(wait_s)
        b = read()
        if a is None or b is None:
            return None
        return b != a
    except Exception:
        return None


def session_state(check_frames: bool = True) -> SessionState:
    if sys.platform != "win32":
        return SessionState("not_windows", False, False, "")
    import ctypes

    u32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
    u32.GetSystemMetrics.argtypes = [ctypes.c_int]
    u32.GetSystemMetrics.restype = ctypes.c_int
    remote = bool(u32.GetSystemMetrics(0x1000))          # SM_REMOTESESSION
    sid = ctypes.c_ulong(0)
    k32.ProcessIdToSessionId.argtypes = [ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong)]
    k32.ProcessIdToSessionId(k32.GetCurrentProcessId(), ctypes.byref(sid))
    k32.WTSGetActiveConsoleSessionId.restype = ctypes.c_ulong
    active = k32.WTSGetActiveConsoleSessionId()
    u32.OpenInputDesktop.restype = ctypes.c_void_p
    u32.OpenInputDesktop.argtypes = [ctypes.c_uint, ctypes.c_int, ctypes.c_uint]
    u32.CloseDesktop.argtypes = [ctypes.c_void_p]
    hdesk = u32.OpenInputDesktop(0, False, 0x0001)
    visible = bool(hdesk)
    if hdesk:
        u32.CloseDesktop(ctypes.c_void_p(hdesk))
    if remote:
        if not visible:
            return SessionState("rdp_disconnected", False, True, "")
        kind = "rdp"
    elif sid.value != active:
        return SessionState("rdp_disconnected", False, False, "this session is not the active console session")
    elif not visible:
        return SessionState("locked", False, False, "")
    else:
        kind = "console"
    if check_frames:
        adv = _frames_advancing()
        if adv is False:
            return SessionState("no_frames", False, remote, "DWM produces no frames")
    return SessionState(kind, True, remote, "")


def is_own_window(hwnd: int) -> bool:
    """Whether this window belongs to this process"""
    if sys.platform != "win32" or not hwnd:
        return False
    import ctypes
    from ctypes import wintypes

    u32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
    u32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)]
    u32.GetWindowThreadProcessId.restype = wintypes.DWORD
    pid = wintypes.DWORD()
    u32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(pid))
    return pid.value == k32.GetCurrentProcessId()


def print_window(window, path) -> bool:
    """Capture this process's own window (with title bar) via PrintWindow as PNG.
    For another process's window, return False without capturing"""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes
    from pathlib import Path

    from PySide6.QtGui import QImage

    hwnd = int(window.winId()) if hasattr(window, "winId") else int(window)
    if not is_own_window(hwnd):
        return False
    u32, gdi = ctypes.windll.user32, ctypes.windll.gdi32
    u32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.RECT)]
    u32.GetWindowDC.restype = ctypes.c_void_p
    u32.GetWindowDC.argtypes = [ctypes.c_void_p]
    u32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    u32.PrintWindow.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint]
    u32.PrintWindow.restype = wintypes.BOOL
    gdi.CreateCompatibleDC.restype = ctypes.c_void_p
    gdi.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
    gdi.CreateCompatibleBitmap.restype = ctypes.c_void_p
    gdi.CreateCompatibleBitmap.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
    gdi.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    gdi.SelectObject.restype = ctypes.c_void_p
    gdi.DeleteObject.argtypes = [ctypes.c_void_p]
    gdi.DeleteDC.argtypes = [ctypes.c_void_p]
    gdi.GetDIBits.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p,
                              ctypes.c_void_p, ctypes.c_uint]
    rc = wintypes.RECT()
    u32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(rc))
    w, h = rc.right - rc.left, rc.bottom - rc.top
    if w <= 0 or h <= 0:
        return False

    class BMIH(ctypes.Structure):
        _fields_ = [("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int32), ("biHeight", ctypes.c_int32),
                    ("biPlanes", ctypes.c_uint16), ("biBitCount", ctypes.c_uint16), ("biCompression", ctypes.c_uint32),
                    ("biSizeImage", ctypes.c_uint32), ("biXPelsPerMeter", ctypes.c_int32),
                    ("biYPelsPerMeter", ctypes.c_int32), ("biClrUsed", ctypes.c_uint32), ("biClrImportant", ctypes.c_uint32)]

    hdc = u32.GetWindowDC(ctypes.c_void_p(hwnd))
    mdc = gdi.CreateCompatibleDC(ctypes.c_void_p(hdc))
    bmp = gdi.CreateCompatibleBitmap(ctypes.c_void_p(hdc), w, h)
    old = gdi.SelectObject(ctypes.c_void_p(mdc), ctypes.c_void_p(bmp))
    try:
        ok = bool(u32.PrintWindow(ctypes.c_void_p(hwnd), ctypes.c_void_p(mdc), 2))     # PW_RENDERFULLCONTENT
        bi = BMIH(ctypes.sizeof(BMIH), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
        buf = ctypes.create_string_buffer(w * h * 4)
        gdi.SelectObject(ctypes.c_void_p(mdc), ctypes.c_void_p(old))
        gdi.GetDIBits(ctypes.c_void_p(mdc), ctypes.c_void_p(bmp), 0, h, buf, ctypes.byref(bi), 0)
        img = QImage(buf, w, h, w * 4, QImage.Format_RGB32).copy()
    finally:
        gdi.DeleteObject(ctypes.c_void_p(bmp))
        gdi.DeleteDC(ctypes.c_void_p(mdc))
        u32.ReleaseDC(ctypes.c_void_p(hwnd), ctypes.c_void_p(hdc))
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    return ok and img.save(str(p), "PNG")


class Watchdog:
    """
    Watchdog: wd = Watchdog(20).start(); call wd.step("name") at each step and wd.beat() while waiting.
    With no step or beat for more than timeout_s seconds, on_hang(step name) is called; the default prints the
    stuck step and calls hard_exit(3).
    """

    def __init__(self, timeout_s: float = 20.0, on_hang: Optional[Callable[[str], None]] = None):
        self.timeout_s = float(timeout_s)
        self.on_hang = on_hang
        self.name = "start"
        self._t = time.monotonic()
        self._stop = threading.Event()
        self.hung = ""

    def start(self) -> "Watchdog":
        threading.Thread(target=self._run, name="qtkit-watchdog", daemon=True).start()
        return self

    def step(self, name: str) -> None:
        self.name, self._t = str(name), time.monotonic()

    def beat(self) -> None:
        self._t = time.monotonic()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.wait(0.5):
            if time.monotonic() - self._t > self.timeout_s:
                self.hung = self.name
                if self.on_hang is not None:
                    self.on_hang(self.name)
                else:
                    print(f"  [FAIL] stuck: step '{self.name}' did not respond for {self.timeout_s:.0f} seconds", flush=True)
                    hard_exit(3)
                return


def screens_in_test_order() -> List[str]:
    """Screen names: non-integer scales (e.g. 175%) first, otherwise from smallest to largest scale"""
    from PySide6.QtGui import QGuiApplication

    scr = QGuiApplication.screens()
    return [s.name() for s in sorted(scr, key=lambda s: (float(s.devicePixelRatio()).is_integer(), s.devicePixelRatio()))]


def find_screen(name: str):
    """Look the screen up by name again (the system may recreate screen objects, so do not keep them);
    falls back to the primary screen"""
    from PySide6.QtGui import QGuiApplication

    return next((s for s in QGuiApplication.screens() if s.name() == name), QGuiApplication.primaryScreen())


def place_on_screen(win, name: str, max_w: int = 1280, max_h: int = 1000, settle_ms: int = 400,
                    beat: Optional[Callable[[], None]] = None) -> None:
    """
    Move the window to a screen and set its size. Across screens with different scaling, move first, wait for
    Windows to deliver the new scale, then set the size again
    (when the user drags with the mouse, Windows' scale-change flow handles it and this step is not needed).
    """
    from PySide6.QtTest import QTest

    a = find_screen(name).availableGeometry()
    w, h = min(a.width() - 16, max_w), min(a.height() - 40, max_h)
    win.move(a.x() + 8, a.y() + 32)
    QTest.qWait(settle_ms)
    if beat:
        beat()
    win.setGeometry(a.x() + 8, a.y() + 32, w, h)
    QTest.qWait(settle_ms)
    if beat:
        beat()


def native_matches_qt(win) -> str:
    """Empty string means they match; otherwise a description of the difference"""
    if sys.platform != "win32":
        return ""
    import ctypes
    from ctypes import wintypes

    u32 = ctypes.windll.user32
    u32.GetClientRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.RECT)]
    rc = wintypes.RECT()
    u32.GetClientRect(ctypes.c_void_p(int(win.winId())), ctypes.byref(rc))
    dpr = win.devicePixelRatioF()
    want_w, want_h = round(win.width() * dpr), round(win.height() * dpr)
    if abs(rc.right - want_w) <= 2 and abs(rc.bottom - want_h) <= 2:
        return ""
    return f"actual {rc.right}x{rc.bottom}, Qt {want_w}x{want_h}"
