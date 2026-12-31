# SPDX-License-Identifier: GPL-3.0-or-later
"""
qtkit.overlay: in-window popup layers (dialogs, floating panels, menus, tips)
================================================================
With Qt 6.12, opening a separate popup window on a screen with non-integer scaling (such as 175%) has frozen the
whole program. Everything in this module is a child widget of the main window; no separate popup windows are opened:

  OverlayDialog     dialog base (QDialog subclass): shown inside the main window (translucent scrim + panel) when
                    there is a main window to attach to. exec() is used as usual; resize() / setMinimumSize() become
                    the "wanted size". Without a main window it falls back to an ordinary top-level dialog.
  StandardDialog    OverlayDialog + title bar (title, ✕) + vertically scrolling body (body_layout) + button row
                    fixed at the bottom
  ConfirmDialog / confirm() / inform()   confirmation and notice (optional "details" area)
  PopupPanel        floating panel (shared by menus and drop-down lists): closes on an outside click, Esc, or when
                    the main window is resized or deactivated
  show_menu()       show an in-window menu at a given position (or below a widget)
  text_menu_items() / show_text_menu()   cut / copy / paste / select-all menu for text boxes
  TipLabel / show_tip()   tip drawn inside the main window
  modal_open() / top_dialog() / close_all_overlays()

Modality is implemented here: while a dialog is open, the main window's other direct children are disabled (Tab
cannot reach behind), and the main window's shortcuts and window closing are blocked. On close they are restored and
the focus returns to where it was. Dialogs can be stacked. A closed dialog is not deleted (the caller still reads
the result; call deleteLater when done).

The appearance comes entirely from qtkit.theme (call set_theme first). This module sets no application-wide style
sheet; styles apply only to its own widgets.
UI texts (OK, Cancel, Copy...) are in TEXTS; the program may change them to another language or wording.
"""
from __future__ import annotations

import re
from typing import Callable, List, Optional, Sequence, Tuple, Union

from PySide6.QtCore import QEvent, QEventLoop, QObject, QPoint, QRect, QRectF, QSize, Qt, QTimer, QVariantAnimation, Signal
from PySide6.QtGui import QGuiApplication, QPainter
from PySide6.QtWidgets import (
    QAbstractButton, QApplication, QBoxLayout, QDialog, QFrame, QGraphicsOpacityEffect, QHBoxLayout, QLabel,
    QLineEdit, QPlainTextEdit, QPushButton, QScrollArea, QSizePolicy, QTextEdit, QVBoxLayout, QWidget,
)

from . import theme as TH
from .icons import paint_icon

__all__ = [
    "TEXTS", "host_of", "is_transient", "mark_transient", "modal_open", "top_dialog", "open_dialogs",
    "close_all_overlays", "Scrim", "DialogShell", "OverlayDialog", "StandardDialog", "ConfirmDialog",
    "confirm", "inform", "PopupPanel", "MenuItem", "show_menu", "text_menu_items", "show_text_menu",
    "text_owner", "TipLabel", "show_tip", "dialog_qss", "popup_qss",
]

TEXTS = {
    "ok": "OK", "cancel": "Cancel", "got_it": "OK", "close": "Close",
    "show_detail": "Show details", "hide_detail": "Hide details",
    "cut": "Cut", "copy": "Copy", "paste": "Paste", "select_all": "Select all", "copy_all": "Copy all",
}

_TRANSIENT = "qtkitTransient"     # floating items (menus, tips): not disabled by a dialog, not main window content
_SHELLS_ATTR = "_qtkit_shells"


def host_of(w: Optional[QWidget]) -> Optional[QWidget]:
    """The top-level window of a widget (all popup layers are attached to it)"""
    if w is None:
        return None
    try:
        return w.window()
    except RuntimeError:
        return None


def mark_transient(w: QWidget) -> QWidget:
    w.setProperty(_TRANSIENT, True)
    return w


def is_transient(w: QObject) -> bool:
    try:
        return bool(w.property(_TRANSIENT))
    except RuntimeError:
        return False


def _shells(host: Optional[QWidget]) -> list:
    if host is None:
        return []
    return getattr(host, _SHELLS_ATTR, None) or []


def modal_open(host: Optional[QWidget]) -> bool:
    """Whether this window currently has an in-window dialog open"""
    return bool(_shells(host))


def top_dialog(host: Optional[QWidget]) -> Optional[QWidget]:
    """The topmost (last opened) in-window dialog; None if there is none"""
    sh = _shells(host)
    return sh[-1].dialog if sh else None


def open_dialogs(host: Optional[QWidget]) -> list:
    """The in-window dialogs currently open (bottom to top)"""
    return [s.dialog for s in _shells(host)]


def _anim_ms() -> int:
    return TH.current_theme().anim_ms


# ════════════════════════════ styles ════════════════════════════
def dialog_qss(t: TH.Theme) -> str:
    """Style for dialog content (matches only widgets marked by qtkit, not the program's widgets in the dialog)"""
    title_fam = TH.pick_family(t.ui_fonts)
    return (
        f'QLabel[qtkitRole="dlgTitle"] {{ font-family:"{title_fam}"; font-size:{t.title_pt}pt; font-weight:700;'
        f' color:{t.text}; background:transparent; }}\n'
        f'QLabel[qtkitRole="dlgText"] {{ color:{t.text}; background:transparent; font-size:{t.base_pt}pt; }}\n'
        f'QPlainTextEdit[qtkitRole="dlgDetail"] {{ background:{t.surface1}; color:{t.text_dim};'
        f' border:{t.border_width}px solid {t.border}; border-radius:{t.radius_for(t.control_h)}px;'
        f' font-size:{t.small_pt}pt; selection-background-color:{t.selection}; selection-color:{t.on_selection}; }}\n'
        f'QScrollArea[qtkitRole="dlgScroll"] {{ background:transparent; border:0; }}\n'
        f'QWidget[qtkitRole="dlgBody"] {{ background:transparent; }}\n'
        + TH.button_qss(t, 'QPushButton[qtkitDialogButton="normal"]', "normal")
        + TH.button_qss(t, 'QPushButton[qtkitDialogButton="primary"]', "primary")
        + TH.button_qss(t, 'QPushButton[qtkitDialogButton="danger"]', "danger")
        + TH.button_qss(t, 'QPushButton[qtkitDialogButton="flat"]', "flat")
    )


def popup_qss(t: TH.Theme) -> str:
    """Style for menu items and lists in floating panels"""
    r = t.radius_for(t.control_h)
    pv = t.pad_v
    item_h = max(12, t.control_h - 2 * pv)
    return (
        f'QPushButton[qtkitMenuItem="true"] {{ background:transparent; color:{t.text}; border:0;'
        f' border-radius:{r}px; padding:{pv}px {t.pad_h}px; text-align:left; min-height:{item_h}px;'
        f' font-size:{t.base_pt}pt; }}\n'
        f'QPushButton[qtkitMenuItem="true"]:hover, QPushButton[qtkitMenuItem="true"]:focus'
        f' {{ background:{t.selection}; color:{t.on_selection}; }}\n'
        f'QPushButton[qtkitMenuItem="true"]:disabled {{ background:transparent; color:{t.text_disabled}; }}\n'
        f'QFrame[qtkitMenuSep="true"] {{ background:{t.border}; border:0; min-height:1px; max-height:1px;'
        f' margin:{pv}px {t.space}px; }}\n'
        f'QListWidget[qtkitRole="popupList"] {{ background:transparent; border:0; outline:0; color:{t.text};'
        f' font-size:{t.base_pt}pt; }}\n'
        f'QListWidget[qtkitRole="popupList"]::item {{ padding:0 {t.pad_h}px; border-radius:{r}px; }}\n'
        f'QListWidget[qtkitRole="popupList"]::item:hover {{ background:{TH.rgba(t.text, 0.07)}; }}\n'
        f'QListWidget[qtkitRole="popupList"]::item:selected {{ background:{t.selection}; color:{t.on_selection}; }}\n'
        f'QListWidget[qtkitRole="popupList"]::item:disabled {{ color:{t.text_disabled}; }}\n'
    )


# ════════════════════════════ animation ════════════════════════════
class _Fade(QObject):
    """A short fade in / out. Each frame only sets one opacity and repaints; safe to stop while running"""

    def __init__(self, parent: QObject, ms: int, on_value: Callable[[float], None],
                 on_done: Optional[Callable[[], None]] = None, start: float = 0.0, end: float = 1.0):
        super().__init__(parent)
        self._on_value, self._on_done = on_value, on_done
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(max(1, int(ms)))
        self._anim.setStartValue(float(start))
        self._anim.setEndValue(float(end))
        self._anim.valueChanged.connect(self._value)
        self._anim.finished.connect(self._finished)
        self._stopped = False

    def start(self) -> None:
        self._on_value(float(self._anim.startValue()))
        self._anim.start()

    def _value(self, v) -> None:
        if not self._stopped:
            try:
                self._on_value(float(v))
            except RuntimeError:
                self.stop()

    def _finished(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        if self._on_done is not None:
            try:
                self._on_done()
            except RuntimeError:
                pass
        self.deleteLater()

    def running(self) -> bool:
        return not self._stopped and self._anim.state() == QVariantAnimation.Running

    def stop(self, finish: bool = True) -> None:
        """Stop the animation; with finish=True jump to the end (calls on_done)"""
        if self._stopped:
            return
        self._anim.stop()
        if finish:
            try:
                self._on_value(float(self._anim.endValue()))
            except RuntimeError:
                pass
            self._finished()
        else:
            self._stopped = True
            self.deleteLater()


def _set_opacity(w: QWidget, v: float) -> None:
    """Opacity: remove the effect at 1.0 (so it does not cost painting performance permanently)"""
    eff = w.graphicsEffect()
    if v >= 0.999:
        if eff is not None:
            w.setGraphicsEffect(None)
        return
    if not isinstance(eff, QGraphicsOpacityEffect):
        eff = QGraphicsOpacityEffect(w)
        w.setGraphicsEffect(eff)
    eff.setOpacity(max(0.0, v))


# ════════════════════════════ in-window dialogs ════════════════════════════
class Scrim(QWidget):
    """Translucent cover over the whole main window: blocks the widgets behind; also paints the dialog panel's shadow
    when the theme has shadows"""

    def __init__(self, host: QWidget):
        super().__init__(host)
        self.setObjectName("qtkitScrim")
        self.setAttribute(Qt.WA_NoMousePropagation, True)
        self.setFocusPolicy(Qt.NoFocus)
        self._level = 1.0
        self.panel_rect: Optional[QRect] = None
        self.panel_full = False

    def set_level(self, v: float) -> None:
        self._level = max(0.0, min(1.0, float(v)))
        self.update()

    def level(self) -> float:
        return self._level

    def paintEvent(self, _e) -> None:  # noqa: N802
        t = TH.current_theme()
        g = QPainter(self)
        g.fillRect(self.rect(), TH.qcolor(t.scrim, t.scrim_opacity * self._level))
        if self.panel_rect is not None and not self.panel_full and self._level > 0.01:
            g.setOpacity(self._level)
            TH.paint_shadow(g, QRectF(self.panel_rect), t, float(t.radius_for(self.panel_rect.height(), True)))

    def mousePressEvent(self, e) -> None:  # noqa: N802
        e.accept()

    def mouseReleaseEvent(self, e) -> None:  # noqa: N802
        e.accept()

    def mouseDoubleClickEvent(self, e) -> None:  # noqa: N802
        e.accept()

    def wheelEvent(self, e) -> None:  # noqa: N802
        e.accept()

    def contextMenuEvent(self, e) -> None:  # noqa: N802
        e.accept()


class _DialogPanel(QFrame):
    """Dialog panel: background, border and radius come from the theme (painted here, without a style sheet)"""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("qtkitDialogPanel")
        self.full = False
        self.setFocusPolicy(Qt.NoFocus)
        self.qtkit_apply_theme(TH.current_theme())

    def qtkit_apply_theme(self, t: TH.Theme) -> None:
        self.setPalette(TH.make_palette(t))
        self.update()

    def paintEvent(self, _e) -> None:  # noqa: N802
        t = TH.current_theme()
        g = QPainter(self)
        if self.full:
            g.fillRect(self.rect(), TH.qcolor(t.surface2))
            return
        TH.paint_surface(g, QRectF(self.rect()), t, level=2, large=True, border=True)


class _ModalGuard(QObject):
    """Block the main window's shortcuts while a dialog is open (shortcuts inside the dialog still work).
    Installed on the application only while a dialog is open"""

    _inst: Optional["_ModalGuard"] = None

    @classmethod
    def acquire(cls) -> None:
        app = QApplication.instance()
        if app is None:
            return
        if cls._inst is None:
            cls._inst = _ModalGuard(app)
            cls._inst._count = 0
            app.installEventFilter(cls._inst)
        cls._inst._count += 1

    @classmethod
    def release(cls) -> None:
        g = cls._inst
        if g is None:
            return
        g._count -= 1
        if g._count <= 0:
            app = QApplication.instance()
            if app is not None:
                app.removeEventFilter(g)
            cls._inst = None
            g.deleteLater()

    @staticmethod
    def _owner(obj) -> Optional[QWidget]:
        par = obj.parent() if isinstance(obj, QObject) else None
        if isinstance(par, QWidget):
            return par
        try:
            for o in obj.associatedObjects():      # QAction (Qt 6)
                if isinstance(o, QWidget):
                    return o
        except (AttributeError, RuntimeError):
            pass
        return None

    def eventFilter(self, obj, e) -> bool:  # noqa: N802
        if e.type() != QEvent.Shortcut:
            return False
        try:
            owner = self._owner(obj)
            if owner is None:
                return False
            host = host_of(owner)
            dlg = top_dialog(host)
            if dlg is None:
                return False
            return not (owner is dlg or dlg.isAncestorOf(owner))
        except RuntimeError:
            return False


class DialogShell(QObject):
    """
    Show a dialog widget inside the main window: translucent scrim + panel, rearranged when the window is resized.
    Usually not used directly: OverlayDialog creates its own shell.
    BLOCK_WINDOW_CLOSE: block closing the main window (✕) while the dialog is open.
    """

    BLOCK_WINDOW_CLOSE = True

    def __init__(self, host: QWidget, dialog: QWidget):
        super().__init__(host)
        self.host, self.dialog = host, dialog
        self.scrim = Scrim(host)
        self.scrim.hide()
        self.panel = _DialogPanel(self.scrim)
        v = QVBoxLayout(self.panel)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)
        v.addWidget(dialog, 1)
        self._disabled: List[QWidget] = []
        self._prev_focus: Optional[QWidget] = None
        self._opened = False
        self._fade: Optional[_Fade] = None

    # ── open / close ──
    def open(self) -> None:
        if self._opened:
            return
        self._opened = True
        host = self.host
        shells = getattr(host, _SHELLS_ATTR, None)
        if shells is None:
            shells = []
            setattr(host, _SHELLS_ATTR, shells)
        fw = QApplication.focusWidget() or host.focusWidget()
        self._prev_focus = fw if (fw is not None and (fw is host or host.isAncestorOf(fw))) else None
        # Modality: disable the other direct children (the scrim blocks the mouse; disabling blocks keyboard Tab)
        for ch in host.children():
            if (isinstance(ch, QWidget) and ch is not self.scrim and not ch.isWindow() and ch.isEnabled()
                    and not is_transient(ch)):
                ch.setEnabled(False)
                self._disabled.append(ch)
        shells.append(self)
        host.installEventFilter(self)
        _ModalGuard.acquire()
        self.relayout()
        self.scrim.set_level(1.0)
        self.scrim.show()
        self.scrim.raise_()
        QWidget.setVisible(self.dialog, True)     # show the widget itself (the dialog class's show() opens the shell)
        ms = _anim_ms()
        if ms > 0:
            def val(v: float) -> None:
                self.scrim.set_level(v)
                _set_opacity(self.panel, v)
            self._fade = _Fade(self, ms, val, self._fade_done)
            self._fade.start()
        self._focus_first()

    def _fade_done(self) -> None:
        self._fade = None
        _set_opacity(self.panel, 1.0)

    def _focus_first(self) -> None:
        first = getattr(self.dialog, "initial_focus", None)
        try:
            if first is not None and first.isEnabled() and first.isVisibleTo(self.dialog):
                first.setFocus(Qt.OtherFocusReason)
            else:
                self.dialog.setFocus(Qt.OtherFocusReason)
                if not self.dialog.hasFocus() or self.dialog.focusPolicy() == Qt.NoFocus:
                    self.dialog.focusNextChild()
        except RuntimeError:
            pass

    def close(self) -> None:
        if not self._opened:
            return
        self._opened = False
        host = self.host
        if self._fade is not None:
            self._fade.stop(finish=False)
            self._fade = None
        try:
            _ModalGuard.release()
            host.removeEventFilter(self)
            shells = getattr(host, _SHELLS_ATTR, [])
            if self in shells:
                shells.remove(self)
            # Keep the dialog (the caller still reads the result): move it back under the window, hidden; delete the shell
            QWidget.setVisible(self.dialog, False)
            self.dialog.setParent(host)
            QWidget.setVisible(self.dialog, False)
            for ch in self._disabled:
                try:
                    ch.setEnabled(True)
                except RuntimeError:
                    pass
            self._disabled = []
            self._retire_scrim()
            if self._prev_focus is not None:
                try:
                    if self._prev_focus.isEnabled():
                        self._prev_focus.setFocus(Qt.OtherFocusReason)
                except RuntimeError:
                    pass
        except RuntimeError:
            pass     # the main window is already closed

    def _retire_scrim(self) -> None:
        """Remove the panel at once; delete the scrim after it fades out (the mouse passes through during the fade,
        so the user is not blocked)"""
        sc = self.scrim
        self.panel.hide()
        ms = _anim_ms()
        if ms <= 0 or not sc.isVisible():
            sc.hide()
            sc.deleteLater()
            self.deleteLater()
            return
        sc.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        sc.panel_rect = None
        mark_transient(sc)
        start = sc.level()

        def done() -> None:
            sc.hide()
            sc.deleteLater()
            self.deleteLater()
        _Fade(sc, ms, sc.set_level, done, start, 0.0).start()

    def is_open(self) -> bool:
        return self._opened

    def animating(self) -> bool:
        return self._fade is not None and self._fade.running()

    # ── layout ──
    def relayout(self) -> None:
        try:
            t = TH.current_theme()
            r = self.host.rect()
            self.scrim.setGeometry(r)
            d = self.dialog
            hint_fn = getattr(d, "embed_size_hint", None)
            want = hint_fn() if callable(hint_fn) else d.sizeHint()
            m = t.space * 2 + t.shadow_margin
            full_gap = t.space * 8
            w = min(want.width(), r.width() - 2 * m)
            h = min(want.height(), r.height() - 2 * m)
            fill_below = int(getattr(d, "fill_width_below", 0) or 0)
            full = bool(getattr(d, "fill_window", False))
            full_w = full or (fill_below and r.width() < fill_below) or r.width() - w < full_gap
            full_h = full or r.height() - h < full_gap
            if full_w:
                w = r.width()
            if full_h:
                h = r.height()
            w, h = max(1, w), max(1, h)
            self.panel.full = bool(full_w or full_h)
            geo = QRect((r.width() - w) // 2, (r.height() - h) // 2, w, h)
            self.panel.setGeometry(geo)
            self.scrim.panel_rect = QRect(geo)
            self.scrim.panel_full = self.panel.full
            self.scrim.update()
        except RuntimeError:
            pass

    def eventFilter(self, obj, e) -> bool:  # noqa: N802
        if obj is self.host:
            t = e.type()
            if t == QEvent.Resize:
                self.relayout()
            elif t == QEvent.Close and self.BLOCK_WINDOW_CLOSE and self._opened:
                e.ignore()
                return True
        return False


class OverlayDialog(QDialog):
    """
    Base of in-window dialogs (mechanism only, no layout). Used like QDialog:
        dlg = MyDialog(main window or any widget in it)
        if dlg.exec() == QDialog.Accepted: ...   # exec() waits in a local event loop
        dlg.deleteLater()                          # not deleted automatically on close (the result is still read)
    With parent None (no main window to attach to) it is an ordinary top-level dialog (not a Popup type).
    Class attributes:
      fill_window = False        True: always fill the whole main window
      fill_width_below = 800     the panel fills the width when the main window is narrower than this (0: never)
    initial_focus: the widget that gets the keyboard focus on open (None: the first focusable one).
    """

    fill_window = False
    fill_width_below = 800

    def __init__(self, parent: Optional[QWidget] = None, title: str = ""):
        t = TH.current_theme()       # raises ThemeMissingError here if there is no theme
        host = host_of(parent) if parent is not None else None
        if host is not None:
            super().__init__(host)
            self.setWindowFlags(Qt.Widget)
            self.hide()
        else:
            super().__init__(None)
            self.setWindowFlags(Qt.Dialog | Qt.WindowTitleHint | Qt.WindowCloseButtonHint)
            self.setModal(True)
        self._host: Optional[QWidget] = host
        self._embedded = host is not None
        self._shell: Optional[DialogShell] = None
        self._loop: Optional[QEventLoop] = None
        self._want_size: Optional[QSize] = None
        self._min_want = QSize(0, 0)
        self.initial_focus: Optional[QWidget] = None
        self.setProperty("qtkitDialog", True)
        super().setWindowTitle(title)
        self._apply_dialog_theme(t)

    # ── theme ──
    def _apply_dialog_theme(self, t: TH.Theme) -> None:
        # Style sheet first, palette second: resetting a style sheet makes Qt restore the pre-first-style-sheet palette
        self.setStyleSheet(dialog_qss(t))
        self.setPalette(TH.make_palette(t))
        if not self._embedded:
            self.setAutoFillBackground(True)
            pal = self.palette()
            pal.setColor(pal.ColorRole.Window, TH.qcolor(t.surface2))
            self.setPalette(pal)

    def qtkit_apply_theme(self, t: TH.Theme) -> None:
        self._apply_dialog_theme(t)
        self.relayout()

    # ── size ──
    @property
    def embedded(self) -> bool:
        return self._embedded

    def embed_size_hint(self) -> QSize:
        """Wanted size when shown in the window (the shell shrinks it, or fills the window, if it does not fit)"""
        base = QSize(self._want_size) if self._want_size is not None else self.sizeHint()
        return base.expandedTo(self._min_want)

    def resize(self, *args) -> None:
        if not getattr(self, "_embedded", False):
            super().resize(*args)
            return
        self._want_size = QSize(args[0]) if len(args) == 1 else QSize(int(args[0]), int(args[1]))
        self.relayout()

    def setMinimumSize(self, *args) -> None:  # noqa: N802
        if not getattr(self, "_embedded", False):
            super().setMinimumSize(*args)
            return
        sz = QSize(args[0]) if len(args) == 1 else QSize(int(args[0]), int(args[1]))
        self._min_want = self._min_want.expandedTo(sz)

    def setMinimumWidth(self, w: int) -> None:  # noqa: N802
        if not getattr(self, "_embedded", False):
            super().setMinimumWidth(w)
            return
        self._min_want = self._min_want.expandedTo(QSize(int(w), 0))

    def setMinimumHeight(self, h: int) -> None:  # noqa: N802
        if not getattr(self, "_embedded", False):
            super().setMinimumHeight(h)
            return
        self._min_want = self._min_want.expandedTo(QSize(0, int(h)))

    def wanted_size(self) -> Optional[QSize]:
        return QSize(self._want_size) if self._want_size is not None else None

    def relayout(self) -> None:
        """Recompute the panel size after the content changes"""
        if self._shell is not None:
            self._shell.relayout()

    # ── showing ──
    def shell(self) -> Optional[DialogShell]:
        return self._shell

    def is_open(self) -> bool:
        if self._embedded:
            return self._shell is not None and self._shell.is_open()
        return self.isVisible()

    def _before_open(self) -> None:
        """Subclasses may override: last layout adjustment before opening"""

    def _open_shell(self) -> None:
        self._before_open()
        if self._shell is None:
            self._shell = DialogShell(self._host, self)
        self._shell.open()

    def show(self) -> None:
        if self._embedded:
            self._open_shell()
        else:
            self._before_open()
            super().show()

    def open(self) -> None:
        if self._embedded:
            self.setResult(0)
            self._open_shell()
        else:
            self._before_open()
            super().open()

    def exec(self) -> int:
        if not self._embedded:
            self._before_open()
            return super().exec()
        self.setResult(0)
        self._open_shell()
        loop = QEventLoop()
        self._loop = loop
        loop.exec()
        self._loop = None
        return self.result()

    def done(self, r: int) -> None:
        if not self._embedded:
            super().done(r)
            return
        if self._shell is None:
            return
        self.setResult(r)
        shell, self._shell = self._shell, None
        shell.close()
        if self._loop is not None:
            self._loop.quit()
        self.finished.emit(r)
        (self.accepted if r == QDialog.Accepted else self.rejected).emit()

    def accept(self) -> None:
        self.done(QDialog.Accepted)

    def reject(self) -> None:
        self.done(QDialog.Rejected)

    def closeEvent(self, e) -> None:  # noqa: N802
        if self._embedded:
            e.ignore()
            self.reject()
            return
        super().closeEvent(e)


class _CloseButton(QAbstractButton):
    """The ✕ in the title bar: size, colors and radius all come from the theme"""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setFocusPolicy(Qt.NoFocus)
        self.setCursor(Qt.PointingHandCursor)
        self.setAccessibleName(TEXTS["close"])
        self.setAttribute(Qt.WA_Hover, True)
        self.qtkit_apply_theme(TH.current_theme())

    def qtkit_apply_theme(self, t: TH.Theme) -> None:
        s = max(16, t.control_h - t.pad_v)
        self.setFixedSize(s, s)
        self.update()

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(self.width(), self.height())

    def paintEvent(self, _e) -> None:  # noqa: N802
        t = TH.current_theme()
        g = QPainter(self)
        g.setRenderHint(QPainter.Antialiasing, True)
        if self.underMouse() or self.isDown():
            g.setPen(Qt.NoPen)
            g.setBrush(TH.qcolor(t.text, 0.10 if not self.isDown() else 0.18))
            rad = t.radius_for(self.height())
            g.drawRoundedRect(QRectF(self.rect()), rad, rad)
        s = min(self.width(), self.height()) * 0.62
        g.translate((self.width() - s) / 2.0, (self.height() - s) / 2.0)
        paint_icon(g, "close", s, t.text_dim if self.isEnabled() else t.text_disabled)


def _vscroll(inner: QWidget) -> QScrollArea:
    sc = QScrollArea()
    sc.setWidgetResizable(True)
    sc.setFrameShape(QFrame.NoFrame)
    sc.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    sc.setProperty("qtkitRole", "dlgScroll")
    sc.viewport().setAutoFillBackground(False)
    sc.setWidget(inner)
    return sc


class StandardDialog(OverlayDialog):
    """
    A dialog with a title bar (title + ✕), a body and a button row.
      self.body_layout      put the content here (QVBoxLayout; the body scrolls only vertically, when too tall)
      add_button(text, kind="normal", handler=None, default=False) -> QPushButton
                            kind: "normal" / "primary" / "danger" / "flat". Buttons stay at the bottom of the panel
                            and do not scroll with the content; stacked vertically if they do not fit in one row
    Width: follows the content, at most max_embed_width (too wide is hard to read).
    """

    max_embed_width = 760
    min_embed_width = 320

    def __init__(self, parent: Optional[QWidget] = None, title: str = ""):
        super().__init__(parent, title)
        t = TH.current_theme()
        self._outer = QVBoxLayout(self)
        head = QHBoxLayout()
        head.setSpacing(t.space)
        self.title_label = QLabel(title)
        self.title_label.setProperty("qtkitRole", "dlgTitle")
        self.title_label.setWordWrap(True)
        self.title_label.setTextFormat(Qt.PlainText)
        head.addWidget(self.title_label, 1)
        self.close_button = _CloseButton()
        self.close_button.clicked.connect(lambda _c=False: self.reject())
        head.addWidget(self.close_button, 0, Qt.AlignTop)
        self._head = head
        self._outer.addLayout(head)
        self.body = QWidget()
        self.body.setProperty("qtkitRole", "dlgBody")
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.scroll = _vscroll(self.body)
        self._outer.addWidget(self.scroll, 1)
        self.button_bar = QWidget()
        self.button_bar.setProperty("qtkitRole", "dlgBody")
        self.buttons = QBoxLayout(QBoxLayout.LeftToRight, self.button_bar)
        self.buttons.setContentsMargins(0, 0, 0, 0)
        self.buttons.addStretch(1)
        self.button_bar.setVisible(False)
        self._outer.addWidget(self.button_bar)
        self._button_list: List[QPushButton] = []
        self._apply_metrics(t)

    def _apply_metrics(self, t: TH.Theme) -> None:
        m = t.space * 3
        self._outer.setContentsMargins(m, t.space * 2, t.space * 2, m)
        self._outer.setSpacing(t.space * 2)
        self.body_layout.setSpacing(t.space * 2)
        self.buttons.setSpacing(t.space * 2)
        # leave a little room on the right for the scroll bar; align the buttons with the content
        self.body_layout.setContentsMargins(0, 0, t.space, 0)
        self.buttons.setContentsMargins(0, 0, t.space, 0)

    def qtkit_apply_theme(self, t: TH.Theme) -> None:
        self._apply_metrics(t)
        super().qtkit_apply_theme(t)

    def setWindowTitle(self, title: str) -> None:  # noqa: N802
        super().setWindowTitle(title)
        if hasattr(self, "title_label"):
            self.title_label.setText(title)

    def add_button(self, text: str, kind: str = "normal", handler: Optional[Callable[[], None]] = None,
                   default: bool = False) -> QPushButton:
        if kind not in ("normal", "primary", "danger", "flat"):
            raise ValueError(f"Button kind must be normal, primary, danger or flat (got {kind!r})")
        b = QPushButton(text)
        b.setProperty("qtkitDialogButton", kind)
        b.setCursor(Qt.PointingHandCursor)
        if handler is not None:
            b.clicked.connect(lambda _c=False, f=handler: f())
        b.setAutoDefault(True)
        b.setDefault(bool(default))
        self.buttons.addWidget(b)
        self._button_list.append(b)
        self.button_bar.setVisible(True)
        return b

    def dialog_buttons(self) -> List[QPushButton]:
        return list(self._button_list)

    def _sync_button_direction(self) -> None:
        shown = [b for b in self._button_list if not b.isHidden()]
        if not shown:
            return
        need = sum(b.sizeHint().width() for b in shown) + self.buttons.spacing() * (len(shown) - 1)
        m = self.buttons.contentsMargins()
        avail = (self.button_bar.width() if self.button_bar.width() > 0 else self.width()) - m.left() - m.right()
        vertical = avail > 0 and need > avail
        want = QBoxLayout.TopToBottom if vertical else QBoxLayout.LeftToRight
        if self.buttons.direction() != want:
            self.buttons.setDirection(want)

    def resizeEvent(self, e) -> None:  # noqa: N802
        super().resizeEvent(e)
        self._sync_button_direction()

    def _before_open(self) -> None:
        self.button_bar.setVisible(bool(self._button_list))
        self._sync_button_direction()

    def embed_size_hint(self) -> QSize:
        if self._want_size is not None:
            return QSize(self._want_size).expandedTo(self._min_want)
        t = TH.current_theme()
        m = self._outer.contentsMargins()
        inner = self.body.sizeHint()
        bar = self.button_bar.sizeHint() if self._button_list else QSize(0, 0)
        width = max(inner.width(), bar.width()) + m.left() + m.right()
        width = max(width, self._min_want.width(), self.min_embed_width)
        width = min(width, max(self.min_embed_width, self.max_embed_width))
        body_w = width - m.left() - m.right()
        bl = self.body_layout
        body_h = bl.totalHeightForWidth(body_w) if bl.hasHeightForWidth() else -1
        body_h = max(body_h, inner.height())
        title_w = max(40, body_w - self.close_button.width() - t.space)
        title_h = max(self.close_button.height(), self.title_label.heightForWidth(title_w))
        bar_h = (bar.height() + self._outer.spacing()) if self._button_list else 0
        height = m.top() + m.bottom() + title_h + self._outer.spacing() + body_h + bar_h + 2
        return QSize(width, height).expandedTo(self._min_want)


class ConfirmDialog(StandardDialog):
    """
    Confirmation / notice dialog. An empty cancel_text means a single button (notice).
    danger=True: the main button uses the danger style and the focus defaults to Cancel (Enter cannot delete by
    mistake).
    detail: optional details (collapsed by default, expanded by the "show details" button; can be selected and copied).
    Enter: the focused button (normally the main button). Esc: cancel (close, if there is only one button).
    """

    def __init__(self, parent: Optional[QWidget], title: str, text: str, ok_text: Optional[str] = None,
                 cancel_text: Optional[str] = None, danger: bool = False, detail: str = ""):
        super().__init__(parent, title)
        self.text_label = QLabel(text)
        self.text_label.setProperty("qtkitRole", "dlgText")
        self.text_label.setWordWrap(True)
        self.text_label.setTextFormat(Qt.PlainText)
        self.text_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.body_layout.addWidget(self.text_label)
        self.detail_button: Optional[QPushButton] = None
        self.detail_view: Optional[QPlainTextEdit] = None
        if detail:
            self.detail_button = QPushButton(TEXTS["show_detail"])
            self.detail_button.setProperty("qtkitDialogButton", "flat")
            self.detail_button.setAutoDefault(False)
            self.detail_button.setCursor(Qt.PointingHandCursor)
            self.detail_button.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
            self.detail_button.clicked.connect(lambda _c=False: self.set_detail_visible(not self.detail_visible()))
            self.body_layout.addWidget(self.detail_button, 0, Qt.AlignLeft)
            self.detail_view = QPlainTextEdit()
            self.detail_view.setProperty("qtkitRole", "dlgDetail")
            self.detail_view.setReadOnly(True)
            self.detail_view.setPlainText(detail)
            self.detail_view.setWordWrapMode(self.detail_view.wordWrapMode().WrapAnywhere)
            self.detail_view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            self.detail_view.setVisible(False)
            self.body_layout.addWidget(self.detail_view)
        self.body_layout.addStretch(1)
        self.cancel_button: Optional[QPushButton] = None
        if cancel_text != "":
            self.cancel_button = self.add_button(cancel_text or TEXTS["cancel"], "normal", self.reject)
        self.ok_button = self.add_button(ok_text or (TEXTS["ok"] if cancel_text != "" else TEXTS["got_it"]),
                                         "danger" if danger else "primary", self.accept)
        if danger and self.cancel_button is not None:
            self.ok_button.setAutoDefault(False)
            self.cancel_button.setDefault(True)
            self.initial_focus = self.cancel_button
        else:
            self.ok_button.setDefault(True)
            self.initial_focus = self.ok_button
        self._fit_detail()

    def _fit_detail(self) -> None:
        if self.detail_view is None:
            return
        t = TH.current_theme()
        line = self.detail_view.fontMetrics().lineSpacing()
        self.detail_view.setFixedHeight(int(line * 8 + t.space * 2))

    def qtkit_apply_theme(self, t: TH.Theme) -> None:
        super().qtkit_apply_theme(t)
        self._fit_detail()

    def detail_visible(self) -> bool:
        return self.detail_view is not None and not self.detail_view.isHidden()

    def set_detail_visible(self, on: bool) -> None:
        if self.detail_view is None or self.detail_button is None:
            return
        self.detail_view.setVisible(bool(on))
        self.detail_button.setText(TEXTS["hide_detail"] if on else TEXTS["show_detail"])
        self.relayout()


def confirm(parent: Optional[QWidget], title: str, text: str, ok_text: Optional[str] = None,
            cancel_text: Optional[str] = None, danger: bool = False, detail: str = "") -> bool:
    """Confirm: True if OK is pressed, False otherwise (Cancel, Esc, ✕)"""
    dlg = ConfirmDialog(parent, title, text, ok_text, cancel_text, danger, detail)
    ok = dlg.exec() == QDialog.Accepted
    dlg.deleteLater()
    return ok


def inform(parent: Optional[QWidget], title: str, text: str, ok_text: Optional[str] = None, detail: str = "") -> None:
    """Notice: only one "got it" button"""
    dlg = ConfirmDialog(parent, title, text, ok_text, "", False, detail)
    dlg.exec()
    dlg.deleteLater()


# ════════════════════════════ floating panels ════════════════════════════
class PopupPanel(QFrame):
    """
    Floating panel attached to the main window (shared by menus and drop-down lists). Closes on a click outside, Esc,
    or when the main window is resized, deactivated or closed. A click on the anchor (the button that opened it) only
    closes it and does not reopen it at once.
    On close the keyboard focus returns to return_focus (default: anchor) and the panel deletes itself.
    """

    closed = Signal()

    def __init__(self, host: QWidget, anchor: Optional[QWidget] = None):
        super().__init__(host)
        t = TH.current_theme()
        self.setObjectName("qtkitPopupPanel")
        mark_transient(self)
        self._anchor = anchor
        self._open = False
        self._fade: Optional[_Fade] = None
        self.return_focus: Optional[QWidget] = anchor
        self.nav_items: List[QWidget] = []        # items the Up / Down keys can focus (menus)
        self.setFocusPolicy(Qt.NoFocus)
        self.hide()
        self.qtkit_apply_theme(t)

    def qtkit_apply_theme(self, t: TH.Theme) -> None:
        self.setStyleSheet(popup_qss(t))
        self.setPalette(TH.make_palette(t))
        m = t.shadow_margin
        pad = max(1, t.space // 2) + t.border_width
        lay = self.layout()
        if lay is not None:
            lay.setContentsMargins(m + pad, m + pad, m + pad, m + pad)
        self.update()

    def chrome(self) -> int:
        """Width taken by the panel edge (shadow + border + padding), one side"""
        t = TH.current_theme()
        return t.shadow_margin + max(1, t.space // 2) + t.border_width

    def setLayout(self, lay) -> None:  # noqa: N802
        super().setLayout(lay)
        self.qtkit_apply_theme(TH.current_theme())

    def paintEvent(self, _e) -> None:  # noqa: N802
        t = TH.current_theme()
        g = QPainter(self)
        m = t.shadow_margin
        TH.paint_surface(g, QRectF(self.rect()).adjusted(m, m, -m, -m), t, level=3, large=True, border=True,
                         shadow=True)

    def open_at(self, size: QSize, pos_in_host: Optional[QPoint] = None) -> None:
        """
        size is what the content needs (without the panel edge). With pos_in_host None it opens below the anchor,
        or above if it does not fit below; if neither side is enough, on the larger side with limited height (the
        content scrolls by itself).
        """
        host = self.parentWidget()
        hr = host.rect()
        t = TH.current_theme()
        c = self.chrome()
        gap = max(2, t.space // 2)
        sm = t.shadow_margin
        w = min(size.width() + 2 * c, hr.width())
        h = size.height() + 2 * c
        a = self._anchor
        if a is not None and pos_in_host is None:
            tl = a.mapTo(host, QPoint(0, 0))
            below = hr.height() - (tl.y() + a.height() + gap) + sm
            above = tl.y() - gap + sm
            if h <= below or below >= above:
                h = min(h, max(c * 2 + t.control_h, below))
                y = tl.y() + a.height() + gap - sm
            else:
                h = min(h, max(c * 2 + t.control_h, above))
                y = tl.y() - gap - h + sm
            x = tl.x() - sm
        else:
            p = pos_in_host or QPoint(t.space, t.space)
            h = min(h, hr.height())
            x = p.x() - sm
            y = p.y() - sm if p.y() - sm + h <= hr.height() else p.y() - h + sm
        x = min(max(0, x), max(0, hr.width() - w))
        y = min(max(0, y), max(0, hr.height() - h))
        self.setGeometry(x, y, w, h)
        self.show()
        self.raise_()
        self._open = True
        QApplication.instance().installEventFilter(self)
        ms = t.anim_ms
        if ms > 0:
            self._fade = _Fade(self, max(1, ms * 2 // 3), lambda v: _set_opacity(self, v), self._fade_done)
            self._fade.start()

    def _fade_done(self) -> None:
        self._fade = None
        _set_opacity(self, 1.0)

    def animating(self) -> bool:
        return self._fade is not None and self._fade.running()

    def close_popup(self) -> None:
        if not self._open:
            return
        self._open = False
        if self._fade is not None:
            self._fade.stop(finish=False)
            self._fade = None
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        self.hide()
        rf = self.return_focus
        if rf is not None:
            try:
                if rf.isVisible() and rf.isEnabled():
                    rf.setFocus(Qt.PopupFocusReason)
            except RuntimeError:
                pass
        self.closed.emit()
        self.deleteLater()

    def is_open(self) -> bool:
        return self._open

    def _inside(self, gp: QPoint) -> bool:
        return self.rect().contains(self.mapFromGlobal(gp))

    def _move_focus(self, step: int) -> bool:
        items = [b for b in self.nav_items if b.isEnabled() and b.isVisible()]
        if not items:
            return False
        fw = QApplication.focusWidget()
        i = items.index(fw) if fw in items else (-1 if step > 0 else 0)
        items[(i + step) % len(items)].setFocus(Qt.TabFocusReason)
        return True

    def eventFilter(self, obj, e) -> bool:  # noqa: N802
        if not self._open:
            return False
        t = e.type()
        try:
            if t in (QEvent.MouseButtonPress, QEvent.MouseButtonDblClick):
                if isinstance(obj, QWidget):
                    gp = e.globalPosition().toPoint()
                    if not self._inside(gp):
                        a = self._anchor
                        on_anchor = a is not None and a.isVisible() and a.rect().contains(a.mapFromGlobal(gp))
                        self.close_popup()
                        return bool(on_anchor)     # click on the opening button: only close, do not reopen
            elif t == QEvent.KeyPress:
                k = e.key()
                if k == Qt.Key_Escape:
                    self.close_popup()
                    return True
                if self.nav_items and k in (Qt.Key_Down, Qt.Key_Up):
                    return self._move_focus(1 if k == Qt.Key_Down else -1)
            elif t == QEvent.Wheel:
                if isinstance(obj, QWidget) and not self._inside(e.globalPosition().toPoint()):
                    self.close_popup()
            elif t in (QEvent.Resize, QEvent.WindowDeactivate, QEvent.Close, QEvent.Hide):
                if obj is self.parentWidget():
                    self.close_popup()
        except RuntimeError:
            pass
        return False


MenuItem = Union[None, Tuple[str, Optional[Callable[[], None]]], Tuple[str, Optional[Callable[[], None]], bool]]


def show_menu(anchor: QWidget, items: Sequence[MenuItem], global_pos: Optional[QPoint] = None) -> Optional[PopupPanel]:
    """
    Show a menu inside the main window. Each entry of items is:
      (text, action) or (text, action, enabled); None or empty text is a separator. An action of None disables it.
    global_pos None: the menu opens below the anchor (above if it does not fit), and a click on the anchor only
    closes it without reopening. Otherwise it opens at global_pos (screen coordinates). Returns the panel (tests can
    find the item buttons in panel.nav_items).
    """
    host = host_of(anchor)
    if host is None or not items:
        return None
    t = TH.current_theme()
    panel = PopupPanel(host, anchor if global_pos is None else None)
    panel.return_focus = anchor
    v = QVBoxLayout()
    v.setSpacing(0)
    first = None
    width = 0
    for it in items:
        if it is None or not it[0]:
            ln = QFrame()
            ln.setProperty("qtkitMenuSep", "true")
            v.addWidget(ln)
            continue
        text, fn = it[0], it[1]
        enabled = bool(it[2]) if len(it) > 2 else True
        b = QPushButton(text)
        b.setProperty("qtkitMenuItem", "true")
        b.setEnabled(bool(enabled and fn is not None))
        b.setAutoDefault(False)
        b.setCursor(Qt.PointingHandCursor)

        def run(_c: bool = False, f=fn) -> None:
            panel.close_popup()
            if f is not None:
                f()
        b.clicked.connect(run)
        v.addWidget(b)
        panel.nav_items.append(b)
        if first is None and b.isEnabled():
            first = b
    panel.setLayout(v)
    for b in panel.nav_items:
        width = max(width, b.sizeHint().width())
    c = panel.chrome()
    content_h = v.sizeHint().height() - 2 * c
    size = QSize(max(t.control_h * 4, width), max(t.control_h, content_h))
    panel.open_at(size, host.mapFromGlobal(global_pos) if global_pos is not None else None)
    if first is not None:
        first.setFocus(Qt.PopupFocusReason)
    return panel


# ════════════════════════════ right-click menu of text boxes ════════════════════════════
_TEXT_INPUTS = (QLineEdit, QPlainTextEdit, QTextEdit)


def text_owner(obj: QObject) -> Optional[QWidget]:
    """
    Whether the right-clicked object is a text widget: a text box, the viewport of a multi-line one, or a selectable
    label. A text box's scroll bar does not count (right-clicking it should not offer cut / paste).
    """
    if isinstance(obj, _TEXT_INPUTS):
        return obj
    if isinstance(obj, QLabel):
        return obj if (obj.textInteractionFlags() & Qt.TextSelectableByMouse) else None
    par = obj.parent() if isinstance(obj, QWidget) else None
    if isinstance(par, (QPlainTextEdit, QTextEdit)) and par.viewport() is obj:
        return par
    return None


def text_menu_items(w: QWidget) -> List[MenuItem]:
    """Menu of a text widget: cut / copy / paste / select all (disabled by state; read-only has only copy / select all;
    password boxes cannot cut or copy)"""
    cb = QGuiApplication.clipboard()
    if isinstance(w, QLabel):
        sel = w.selectedText() if w.hasSelectedText() else ""

        def copy_label() -> None:
            cb.setText(sel or re.sub(r"<[^>]+>", "", w.text()))
        return [(TEXTS["copy"] if sel else TEXTS["copy_all"], copy_label, bool(w.text()))]
    ro = bool(w.isReadOnly())
    if isinstance(w, QLineEdit):
        has_sel, has_text = w.hasSelectedText(), bool(w.text())
        hidden = w.echoMode() != QLineEdit.Normal
    else:
        has_sel, has_text, hidden = w.textCursor().hasSelection(), not w.document().isEmpty(), False
    can_paste = (not ro) and bool(cb.text())
    items: List[MenuItem] = []
    if not ro:
        items.append((TEXTS["cut"], w.cut, has_sel and not hidden))
    items.append((TEXTS["copy"], w.copy, has_sel and not hidden))
    if not ro:
        items.append((TEXTS["paste"], w.paste, can_paste))
    items.append(None)
    items.append((TEXTS["select_all"], w.selectAll, has_text))
    return items


def show_text_menu(w: QWidget, global_pos: QPoint) -> Optional[PopupPanel]:
    """Show a text widget's right-click menu in the window (replaces Qt's own, which opens a separate window)"""
    return show_menu(w, text_menu_items(w), global_pos)


# ════════════════════════════ tips ════════════════════════════
class TipLabel(QLabel):
    """Tip drawn inside the main window (no separate tooltip window); the mouse passes through"""

    def __init__(self, host: QWidget, text: str):
        super().__init__(host)
        self.setObjectName("qtkitTip")
        mark_transient(self)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setFocusPolicy(Qt.NoFocus)
        self.setTextFormat(Qt.PlainText)
        self.setText(text)
        self.qtkit_apply_theme(TH.current_theme())

    def qtkit_apply_theme(self, t: TH.Theme) -> None:
        bw = max(1, t.border_width)
        self.setStyleSheet(
            f'QLabel#qtkitTip {{ background:{t.surface3}; color:{t.text}; border:{bw}px solid {t.border_strong};'
            f' border-radius:{t.radius_for(t.control_h)}px; padding:{t.pad_v}px {t.space + 2}px;'
            f' font-family:"{TH.pick_family(t.ui_fonts)}"; font-size:{t.small_pt}pt; }}')


def show_tip(host: QWidget, global_pos: QPoint, text: str) -> TipLabel:
    """Show a tip near global_pos inside the main window; wraps if too wide; goes above the cursor if it does not fit"""
    t = TH.current_theme()
    lbl = TipLabel(host, text)
    max_w = max(t.control_h * 4, min(t.control_h * 15, host.width() - 2 * t.space))
    lbl.setWordWrap(False)
    sh = lbl.sizeHint()
    if sh.width() > max_w:
        lbl.setWordWrap(True)
        lbl.setFixedWidth(max_w)
        sh = QSize(max_w, lbl.heightForWidth(max_w))
    p = host.mapFromGlobal(global_pos)
    off = t.space * 2
    x = min(max(t.space, p.x() + off), max(0, host.width() - sh.width() - t.space))
    y = p.y() + off * 2
    if y + sh.height() > host.height() - t.space:
        y = max(t.space, p.y() - sh.height() - off)
    lbl.setGeometry(x, y, sh.width(), sh.height())
    lbl.show()
    lbl.raise_()
    return lbl


def close_all_overlays(host: QWidget) -> None:
    """Emergency cleanup: close all in-window dialogs, floating panels and tips of this main window"""
    for sh in list(_shells(host))[::-1]:
        try:
            d = sh.dialog
            rej = getattr(d, "reject", None)
            if callable(rej):
                rej()
            else:
                sh.close()
        except RuntimeError:
            pass
    for p in host.findChildren(PopupPanel):
        try:
            p.close_popup()
        except RuntimeError:
            pass
    for lb in host.findChildren(TipLabel):
        try:
            lb.hide()
            lb.deleteLater()
        except RuntimeError:
            pass
