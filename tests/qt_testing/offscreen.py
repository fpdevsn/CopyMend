# SPDX-License-Identifier: GPL-3.0-or-later
"""
qt_testing.offscreen: helpers for logic tests on the offscreen platform (for tests that do not look at the screen;
it has no fonts, so it cannot verify layout)
================================================================
  use_offscreen(screens=None, folder=None)   Call before creating QApplication: sets QT_QPA_PLATFORM=offscreen,
                                             optionally with several fake screens
                                             (name, x, y, logical width, logical height, scale)
      Pitfall: platform parameters are separated by colons, so the config path must not contain the colon of a
      drive letter, or the program crashes with no message at all.
      A relative path is always used here; if the config file is on a different drive from the current folder,
      the current folder is first changed to folder.
  write_config(screens, folder) -> path      Only write the config file
  DEFAULT_SCREEN                             One ordinary screen
  answer_dialog(host, action, timeout_s)     Auto-answer a dialog that waits for a click: answers once the dialog
                                             has really appeared (polling, not a fixed timer); if it has not appeared
                                             in time, gives up and records timed_out
"""
from __future__ import annotations

import json
import os
import time
from typing import Callable, List, Optional, Sequence, Tuple, Union

__all__ = ["Screen", "DEFAULT_SCREEN", "write_config", "use_offscreen", "AutoAnswer", "answer_dialog"]

Screen = Tuple[str, int, int, int, int, float]
DEFAULT_SCREEN: List[Screen] = [("main", 0, 0, 1920, 1080, 1.0)]



def write_config(screens: Sequence[Screen], folder: str, name: str = "") -> str:
    """Write the screen layout as an offscreen platform config file (JSON) and return the full path"""
    os.makedirs(folder, exist_ok=True)
    cfg = {
        "synchronousWindowSystemEvents": False,
        "windowFrameMargins": False,
        "screens": [{"name": n, "x": int(x), "y": int(y), "width": int(w), "height": int(h),
                     "logicalDpi": 96, "logicalBaseDpi": 96, "dpr": float(dpr)} for n, x, y, w, h, dpr in screens],
    }
    path = os.path.join(folder, name or f"offscreen_{os.getpid()}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(cfg, f)
    return path


def use_offscreen(screens: Optional[Sequence[Screen]] = None, folder: Optional[str] = None) -> str:
    """
    Call before creating QApplication. screens=None means Qt's default single fake screen (no file is written).
    With screens, folder is required (the config file is written there). Returns the value of QT_QPA_PLATFORM.
    """
    os.environ.pop("QT_SCALE_FACTOR", None)
    if not screens:
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        return "offscreen"
    if not folder:
        raise ValueError("a screen layout needs folder (where to put the config file)")
    path = write_config(screens, folder)
    try:
        rel = os.path.relpath(path, os.getcwd())
    except ValueError:            # different drive
        os.chdir(folder)
        rel = os.path.basename(path)
    if ":" in rel:
        os.chdir(folder)
        rel = os.path.basename(path)
    val = "offscreen:configfile=" + rel.replace("\\", "/")
    os.environ["QT_QPA_PLATFORM"] = val
    return val


class AutoAnswer:
    """Result of answer_dialog: answered (whether it answered), dialog (the dialog answered), timed_out"""

    def __init__(self) -> None:
        self.answered = False
        self.dialog = None
        self.timed_out = False
        self.timer = None


def _find_dialog(host):
    from PySide6.QtWidgets import QApplication

    if host is not None:
        try:
            from qtkit.overlay import top_dialog

            d = top_dialog(host)
            if d is not None:
                return d
        except Exception:
            pass
    return QApplication.activeModalWidget()


def answer_dialog(host=None, action: Union[str, Callable] = "accept", timeout_s: float = 10.0, poll_ms: int = 20,
                  predicate: Optional[Callable] = None, delay_ms: int = 0) -> AutoAnswer:
    """
    Call before exec() (or any function that waits for a click). Waits for the dialog to appear (a qtkit in-window
    dialog or a Qt modal window), then runs action: "accept", "reject" or a function(dialog).
    predicate(dialog) restricts answering to matching dialogs.
    delay_ms: how long to wait after the dialog appears before answering (e.g. to take a screenshot first).
    """
    from PySide6.QtCore import QTimer

    res = AutoAnswer()
    t_end = time.monotonic() + timeout_s
    timer = QTimer()
    timer.setInterval(max(5, int(poll_ms)))
    res.timer = timer
    seen = {"at": None}

    def tick() -> None:
        if time.monotonic() > t_end:
            res.timed_out = True
            timer.stop()
            return
        d = _find_dialog(host)
        if d is None or (predicate is not None and not predicate(d)):
            return
        if seen["at"] is None:
            seen["at"] = time.monotonic()
        if (time.monotonic() - seen["at"]) * 1000 < delay_ms:
            return
        timer.stop()
        res.dialog = d
        res.answered = True
        if callable(action):
            action(d)
        elif action == "accept":
            d.accept()
        elif action == "reject":
            d.reject()
        else:
            raise ValueError(f"action must be accept, reject or a function (got {action!r})")

    timer.timeout.connect(tick)
    timer.start()
    return res
