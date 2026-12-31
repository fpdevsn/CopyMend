# SPDX-License-Identifier: GPL-3.0-or-later
"""
qtkit.window: window helpers
================================================================
  app_title(name, version) -> str                       "name version" (for example "My Program 1.2")
  set_app_title(window, name, version, app=None) -> str  show the version in the title bar: setApplicationDisplayName
                                                        and the main window title are set to the same string (so
                                                        Qt does not append it to the title a second time)
  dark_titlebar(window, dark=True) -> bool              dark title bar on Windows 10 / 11 (DWM); quietly returns
                                                        False outside Windows or on failure
  titlebar_follow_theme(window) -> bool                 make the title bar dark or light from the theme's is_dark

Only changes how the window is displayed and writes no settings. dark_titlebar needs no theme.
"""
from __future__ import annotations

import sys
from typing import Optional

__all__ = ["app_title", "set_app_title", "dark_titlebar", "titlebar_follow_theme"]


def app_title(name: str, version: str) -> str:
    name, version = str(name).strip(), str(version).strip()
    return f"{name} {version}" if version else name


def set_app_title(window, name: str, version: str, app=None) -> str:
    """Return the title string that was set. Qt automatically appends this name to the titles of other separate windows"""
    from PySide6.QtWidgets import QApplication

    title = app_title(name, version)
    app = app or QApplication.instance()
    if app is not None:
        app.setApplicationDisplayName(title)
    if window is not None:
        window.setWindowTitle(title)
    return title


def dark_titlebar(window, dark: bool = True) -> bool:
    """Dark (dark=True) or light title bar. DWMWA_USE_IMMERSIVE_DARK_MODE = 20 (19 on older Windows 10)"""
    if sys.platform != "win32" or window is None:
        return False
    try:
        from PySide6.QtGui import QGuiApplication

        if QGuiApplication.platformName() != "windows":
            return False
        import ctypes

        dwm = ctypes.windll.dwmapi
        dwm.DwmSetWindowAttribute.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
        dwm.DwmSetWindowAttribute.restype = ctypes.c_long
        hwnd = int(window.winId())
        val = ctypes.c_int(1 if dark else 0)
        for attr in (20, 19):
            if dwm.DwmSetWindowAttribute(ctypes.c_void_p(hwnd), attr, ctypes.byref(val), ctypes.sizeof(val)) == 0:
                return True
    except Exception:
        pass
    return False


def titlebar_follow_theme(window, theme: Optional[object] = None) -> bool:
    from .theme import current_theme

    t = theme or current_theme()
    return dark_titlebar(window, bool(getattr(t, "is_dark", False)))
