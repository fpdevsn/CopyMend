# SPDX-License-Identifier: GPL-3.0-or-later
"""
qtkit.appfilter: application-wide event filter (each feature can be switched on its own; all are off by default)
================================================================
  tooltips            intercept QEvent.ToolTip and draw it inside the main window instead (setToolTip() works as
                      before; ToolTipRole of list items is handled too)
  text_menus          replace the right-click menu of text boxes (QLineEdit / QPlainTextEdit / QTextEdit, selectable
                      QLabel) with an in-window menu
  block_other_menus   block the built-in right-click menu of all other widgets (including scroll bars)
  ime_off_non_text    turn the input method off when the focus is not on a text input widget (on each focus-in)
  ime_alnum_text      switch the input method to alphanumeric when a text box gets the focus; not when the focus
                      arrives because the window became active again

Usage (after creating the QApplication and setting the theme):
    from qtkit.appfilter import install_app_filter
    f = install_app_filter(tooltips=True, text_menus=True)       # enable only the features you need
    f.set_feature("block_other_menus", True)                     # can also be switched while running

Never intercepted:
  - widgets whose contextMenuPolicy is CustomContextMenu (the program handles it; use qtkit.overlay.show_menu)
  - widgets that, or whose ancestors, have the dynamic property qtkitAllowContextMenu=True (use it to keep the
    program's own contextMenuEvent)
  - events of a feature that is off: they are not intercepted at all (with everything off, the filter only compares
    the event type and leaves)
Every event passes through here: it checks the event type first and returns, doing nothing expensive.
Only tooltips and text_menus need the theme (to draw the tip and the menu).
"""
from __future__ import annotations

from typing import Callable, Dict, FrozenSet, Optional

from PySide6.QtCore import QEvent, QObject, QPoint, Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView, QAbstractSpinBox, QApplication, QLabel, QLineEdit, QPlainTextEdit, QTextEdit, QWidget,
)

from . import ime as IME

__all__ = ["AppFilter", "FEATURES", "install_app_filter", "app_filter", "uninstall_app_filter"]

FEATURES = ("tooltips", "text_menus", "block_other_menus", "ime_off_non_text", "ime_alnum_text")
_TIP_HIDE = frozenset((QEvent.Leave, QEvent.MouseButtonPress, QEvent.MouseButtonDblClick, QEvent.KeyPress,
                       QEvent.Wheel, QEvent.WindowDeactivate, QEvent.FocusOut))
_TEXT_INPUTS = (QLineEdit, QPlainTextEdit, QTextEdit, QAbstractSpinBox)


def _allowed_menu(w: QWidget) -> bool:
    p: Optional[QWidget] = w
    for _ in range(4):
        if p is None:
            return False
        try:
            if p.property("qtkitAllowContextMenu"):
                return True
        except RuntimeError:
            return False
        p = p.parentWidget()
    return False


def _is_text_input(w: QWidget) -> bool:
    if isinstance(w, _TEXT_INPUTS):
        ro = getattr(w, "isReadOnly", None)
        return not (callable(ro) and ro())
    try:
        return bool(w.property("qtkitTextInput"))
    except RuntimeError:
        return False


class AppFilter(QObject):
    """Application-wide event filter (see the module docstring). stats counts each feature's actions (tests, debugging)"""

    def __init__(self, parent: Optional[QObject] = None, *, tooltips: bool = False, text_menus: bool = False,
                 block_other_menus: bool = False, ime_off_non_text: bool = False, ime_alnum_text: bool = False):
        super().__init__(parent)
        self._on: Dict[str, bool] = {k: False for k in FEATURES}
        self._types: FrozenSet = frozenset()
        self._tip = None
        self._tip_timer = QTimer(self)
        self._tip_timer.setSingleShot(True)
        self._tip_timer.timeout.connect(self.hide_tip)
        self.menu = None
        self.stats = {"tips": 0, "menus": 0, "blocked_menus": 0, "ime_off": 0, "ime_alnum": 0}
        # The actual switch to alphanumeric (tests can swap in a fake to verify the calling logic)
        self.ime_alnum_hook: Callable[[QWidget], bool] = IME.ime_alnum
        for k, v in (("tooltips", tooltips), ("text_menus", text_menus), ("block_other_menus", block_other_menus),
                     ("ime_off_non_text", ime_off_non_text), ("ime_alnum_text", ime_alnum_text)):
            self._on[k] = bool(v)
        self._rebuild()

    # ── switches ──
    def set_feature(self, name: str, on: bool) -> None:
        if name not in self._on:
            raise ValueError(f"Unknown feature: {name!r} (available: {', '.join(FEATURES)})")
        self._on[name] = bool(on)
        if name == "tooltips" and not on:
            self.hide_tip()
        self._rebuild()

    def feature(self, name: str) -> bool:
        return self._on.get(name, False)

    def features(self) -> Dict[str, bool]:
        return dict(self._on)

    def _rebuild(self) -> None:
        types = set()
        if self._on["tooltips"]:
            types |= {QEvent.ToolTip} | set(_TIP_HIDE)
        if self._on["text_menus"] or self._on["block_other_menus"]:
            types.add(QEvent.ContextMenu)
        if self._on["ime_off_non_text"] or self._on["ime_alnum_text"]:
            types.add(QEvent.FocusIn)
        self._types = frozenset(types)

    # ── tooltips ──
    @staticmethod
    def tip_text_for(obj: QObject, pos: QPoint):
        """(tip text, source widget). List and table item tips: the event goes to the viewport, so find the item and
        read its ToolTipRole"""
        if not isinstance(obj, QWidget):
            return "", None
        par = obj.parentWidget()
        if isinstance(par, QAbstractItemView) and par.viewport() is obj:
            ix = par.indexAt(pos)
            if ix.isValid():
                tip = ix.data(Qt.ToolTipRole)
                if tip:
                    return str(tip), obj
        w: Optional[QWidget] = obj
        while w is not None:
            if w.toolTip():
                return w.toolTip(), w
            if w.isWindow():
                break
            w = w.parentWidget()
        return "", None

    def show_tip(self, host: QWidget, global_pos: QPoint, text: str) -> None:
        from .overlay import show_tip

        self.hide_tip()
        self._tip = show_tip(host, global_pos, text)
        self.stats["tips"] += 1
        self._tip_timer.start(min(20000, 4000 + 60 * len(text)))

    def hide_tip(self) -> None:
        self._tip_timer.stop()
        lbl, self._tip = self._tip, None
        if lbl is not None:
            try:
                lbl.hide()
                lbl.deleteLater()
            except RuntimeError:
                pass

    def tip_visible(self) -> bool:
        return self._tip is not None

    def tip_label(self):
        return self._tip

    # ── events ──
    def eventFilter(self, obj, e) -> bool:  # noqa: N802
        t = e.type()
        if t not in self._types:
            return False
        if t == QEvent.ToolTip:
            return self._on_tooltip(obj, e)
        if t == QEvent.ContextMenu:
            return self._on_context_menu(obj, e)
        if t == QEvent.FocusIn:
            self._on_focus_in(obj, e)
            return False
        if self._tip is not None:      # all remaining types mean "hide the tip"
            self.hide_tip()
        return False

    def _on_tooltip(self, obj, e) -> bool:
        if not isinstance(obj, QWidget):
            return False
        try:
            from .overlay import host_of

            text, _src = self.tip_text_for(obj, e.pos())
            host = host_of(obj)
            if text and host is not None:
                self.show_tip(host, e.globalPos(), text)
            else:
                self.hide_tip()
        except RuntimeError:
            pass
        return True                       # never let Qt open a separate tooltip window

    def _on_context_menu(self, obj, e) -> bool:
        if not isinstance(obj, QWidget):
            return False
        try:
            if obj.contextMenuPolicy() == Qt.CustomContextMenu or _allowed_menu(obj):
                return False
            if self._on["text_menus"]:
                from .overlay import show_text_menu, text_owner

                owner = text_owner(obj)
                if owner is not None:
                    self.hide_tip()
                    self.menu = show_text_menu(owner, e.globalPos())
                    self.stats["menus"] += 1
                    return True
            if self._on["block_other_menus"]:
                self.stats["blocked_menus"] += 1
                return True
        except RuntimeError:
            pass
        return False

    def _on_focus_in(self, obj, e) -> None:
        if not isinstance(obj, QWidget):
            return
        try:
            if _is_text_input(obj):
                if self._on["ime_alnum_text"] and e.reason() not in (Qt.ActiveWindowFocusReason, Qt.PopupFocusReason):
                    self.stats["ime_alnum"] += 1
                    QTimer.singleShot(0, lambda w=obj: self._alnum(w))
            elif self._on["ime_off_non_text"] and obj.testAttribute(Qt.WA_InputMethodEnabled):
                obj.setAttribute(Qt.WA_InputMethodEnabled, False)
                self.stats["ime_off"] += 1
        except RuntimeError:
            pass

    def _alnum(self, w: QWidget) -> None:
        try:
            if w.hasFocus():
                self.ime_alnum_hook(w)
        except RuntimeError:
            pass


_FILTER: Optional[AppFilter] = None


def install_app_filter(app=None, **features) -> AppFilter:
    """
    Call after creating the QApplication. features: tooltips / text_menus / block_other_menus / ime_off_non_text /
    ime_alnum_text. If already installed, only the given feature switches are updated (no second filter is installed).
    """
    global _FILTER
    app = app or QApplication.instance()
    if app is None:
        raise RuntimeError("Call install_app_filter after creating the QApplication")
    for k in features:
        if k not in FEATURES:
            raise ValueError(f"Unknown feature: {k!r} (available: {', '.join(FEATURES)})")
    if _FILTER is None:
        _FILTER = AppFilter(app, **features)
        app.installEventFilter(_FILTER)
    else:
        for k, v in features.items():
            _FILTER.set_feature(k, v)
    return _FILTER


def app_filter() -> Optional[AppFilter]:
    return _FILTER


def uninstall_app_filter() -> None:
    global _FILTER
    f, _FILTER = _FILTER, None
    if f is None:
        return
    f.hide_tip()
    app = QApplication.instance()
    if app is not None:
        app.removeEventFilter(f)
    f.deleteLater()
