# SPDX-License-Identifier: GPL-3.0-or-later
"""
qtkit.ime: input method (Windows IMM)
================================================================
  ime_alnum(widget)        switch this window's input method to alphanumeric (clear IME_CMODE_NATIVE); the user can
                           switch back to native input afterwards
  ime_native_on(widget)    whether it is in "native (Chinese) mode" now; None if unavailable (for tests and debugging)
  disable_ime(widget)      this widget does not use the input method (WA_InputMethodEnabled = False)

Note: ImmGetContext returns 0 when the focus is not on a widget that accepts input (Qt has turned the input method
off). This is not an error; the two functions then return False / None.
Quietly does nothing outside Windows, or when the display platform is not really Windows (for example offscreen).
Every ctypes call sets argtypes / restype (so that 64-bit handles are not truncated).
This module needs no theme and imports no other qtkit module.
"""
from __future__ import annotations

import sys
from typing import Optional

__all__ = ["IME_CMODE_NATIVE", "ime_available", "ime_alnum", "ime_native_on", "disable_ime"]

IME_CMODE_NATIVE = 0x0001
_IMM = None


def _imm():
    global _IMM
    if _IMM is not None:
        return _IMM
    import ctypes

    imm = ctypes.windll.imm32
    imm.ImmGetContext.restype = ctypes.c_void_p
    imm.ImmGetContext.argtypes = [ctypes.c_void_p]
    imm.ImmReleaseContext.restype = ctypes.c_int
    imm.ImmReleaseContext.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    imm.ImmGetConversionStatus.restype = ctypes.c_int
    imm.ImmGetConversionStatus.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    imm.ImmSetConversionStatus.restype = ctypes.c_int
    imm.ImmSetConversionStatus.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong]
    _IMM = imm
    return imm


def ime_available() -> bool:
    """Whether the input method can be controlled here (Windows and a real Windows display platform)"""
    if sys.platform != "win32":
        return False
    try:
        from PySide6.QtGui import QGuiApplication

        return QGuiApplication.platformName() == "windows"
    except Exception:
        return False


def _status(widget, change: bool) -> Optional[bool]:
    if not ime_available():
        return None
    try:
        import ctypes

        imm = _imm()
        hwnd = int(widget.window().winId())
        himc = imm.ImmGetContext(ctypes.c_void_p(hwnd))
        if not himc:
            return None
        try:
            conv, sent = ctypes.c_ulong(0), ctypes.c_ulong(0)
            if not imm.ImmGetConversionStatus(ctypes.c_void_p(himc), ctypes.byref(conv), ctypes.byref(sent)):
                return None
            native = bool(conv.value & IME_CMODE_NATIVE)
            if change and native:
                imm.ImmSetConversionStatus(ctypes.c_void_p(himc), conv.value & ~IME_CMODE_NATIVE, sent.value)
                native = False
            return native
        finally:
            imm.ImmReleaseContext(ctypes.c_void_p(hwnd), ctypes.c_void_p(himc))
    except Exception:
        return None


def ime_alnum(widget) -> bool:
    """Switch to alphanumeric. True on success (or if already so); False if impossible (no input context, not Windows)"""
    return _status(widget, True) is False


def ime_native_on(widget) -> Optional[bool]:
    """Whether it is in native (Chinese) mode now; None if unavailable"""
    return _status(widget, False)


def disable_ime(widget) -> None:
    from PySide6.QtCore import Qt

    widget.setAttribute(Qt.WA_InputMethodEnabled, False)
