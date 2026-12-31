# SPDX-License-Identifier: GPL-3.0-or-later
"""
qtkit.responsive: responsive layout, screens and window position, high DPI
================================================================
The layout switches by the window's current logical width (not the screen's): wide (>=1200) / medium (800 to 1199) /
narrow (<800), and by the content area height, tall (>=900) or short. Each program may set its own limits (Breakpoints).

  setup_high_dpi()         call BEFORE creating QApplication: scaling is not rounded (so 175% does not become 200%)
  Breakpoints / LayoutMode / mode_for_size / mode_for_width
  ResponsiveController     attach to the main window: computes the mode on resize and notifies registered pages only when
                           the mode changes (calls page.apply_layout(mode))
  set_direction / vscroll / retain_when_hidden / ignore_width   layout helpers
  fit_rect_to_screens      validate and fix a remembered window position (only fixes; the program decides where to store it)
  ScreenWatcher            notifies and repaints when the window moves to another screen; rechecks the window position
                           when the screen setup changes at run time

This module never keeps QScreen objects (when the system re-enumerates screens the old ones are deleted; using one crashes).
This module needs no theme.
"""
from __future__ import annotations

import weakref
from dataclasses import dataclass
from typing import Callable, List, Optional, Sequence

from PySide6.QtCore import QEvent, QObject, QRect, Qt, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QBoxLayout, QFrame, QScrollArea, QSizePolicy, QWidget

__all__ = [
    "WIDE", "MEDIUM", "NARROW", "Breakpoints", "DEFAULT_BREAKPOINTS", "LayoutMode",
    "mode_for_width", "is_tall", "mode_for_size", "mode_of", "ResponsiveController",
    "set_direction", "vscroll", "retain_when_hidden", "ignore_width",
    "screen_rects", "fit_rect_to_screens", "ScreenWatcher", "setup_high_dpi",
]

WIDE, MEDIUM, NARROW = "wide", "medium", "narrow"


@dataclass(frozen=True)
class Breakpoints:
    """Layout limits (logical px): width >= wide_min: wide; >= medium_min: medium; else narrow. height >= tall_min: tall"""
    wide_min: int = 1200
    medium_min: int = 800
    tall_min: int = 900

    def __post_init__(self) -> None:
        if not (0 < self.medium_min <= self.wide_min) or self.tall_min <= 0:
            raise ValueError("Breakpoints need 0 < medium_min <= wide_min, and tall_min > 0")


DEFAULT_BREAKPOINTS = Breakpoints()


@dataclass(frozen=True)
class LayoutMode:
    """
    Layout mode. width_class is "wide" / "medium" / "narrow"; tall says whether the content area is tall enough.
    width/height are the logical size the mode was computed from (information only; only width_class and tall are compared).
    """
    width_class: str
    tall: bool
    width: int = 0
    height: int = 0

    @property
    def is_wide(self) -> bool:
        return self.width_class == WIDE

    @property
    def is_medium(self) -> bool:
        return self.width_class == MEDIUM

    @property
    def is_narrow(self) -> bool:
        return self.width_class == NARROW

    @property
    def is_tall(self) -> bool:
        return self.tall

    def same_as(self, other: Optional["LayoutMode"]) -> bool:
        return other is not None and other.width_class == self.width_class and other.tall == self.tall

    def __str__(self) -> str:
        return f"{self.width_class}/{'tall' if self.tall else 'short'}"


def mode_for_width(width: int, bp: Breakpoints = DEFAULT_BREAKPOINTS) -> str:
    if width >= bp.wide_min:
        return WIDE
    if width >= bp.medium_min:
        return MEDIUM
    return NARROW


def is_tall(height: int, bp: Breakpoints = DEFAULT_BREAKPOINTS) -> bool:
    return height >= bp.tall_min


def mode_for_size(width: int, height: int, bp: Breakpoints = DEFAULT_BREAKPOINTS) -> LayoutMode:
    return LayoutMode(mode_for_width(width, bp), is_tall(height, bp), int(width), int(height))


def mode_of(widget: Optional[QWidget], bp: Breakpoints = DEFAULT_BREAKPOINTS) -> LayoutMode:
    """Current layout mode of the window a widget is in (no window = wide, tall)"""
    win = widget.window() if widget is not None else None
    if win is None:
        return LayoutMode(WIDE, True)
    return mode_for_size(win.width(), win.height(), bp)


class ResponsiveController(QObject):
    """
    Attach to the main window (or any container that switches by width).
      ctrl = ResponsiveController(main_window)                  # default limits
      ctrl = ResponsiveController(main_window, Breakpoints(1100, 700, 860))
      ctrl.register(page)        # called only if page has apply_layout(mode); notified once on registration
      ctrl.mode_changed.connect(fn)
    content: widget whose height is the "content area height" (default: target itself).
    Notifies only when the mode really changes (width class or tall/short), not on every size change.
    Pages are held by weak reference and drop out once deleted.
    """

    mode_changed = Signal(object)

    def __init__(self, target: QWidget, breakpoints: Optional[Breakpoints] = None,
                 content: Optional[QWidget] = None):
        super().__init__(target)
        self._target = target
        self._content = content
        self._bp = breakpoints or DEFAULT_BREAKPOINTS
        self._pages: List[weakref.ref] = []
        self._mode: LayoutMode = self._compute()
        target.installEventFilter(self)
        if content is not None and content is not target:
            content.installEventFilter(self)

    @property
    def breakpoints(self) -> Breakpoints:
        return self._bp

    def set_breakpoints(self, bp: Breakpoints) -> None:
        self._bp = bp
        self.refresh(force=True)

    def _compute(self) -> LayoutMode:
        t = self._target
        h_src = self._content if self._content is not None else t
        return mode_for_size(t.width(), h_src.height(), self._bp)

    def mode(self) -> LayoutMode:
        return self._mode

    def register(self, page) -> None:
        """Register a page and call page.apply_layout(mode) once (a page built late does not keep the default layout)"""
        for r in self._pages:
            if r() is page:
                break
        else:
            self._pages.append(weakref.ref(page))
        self._notify_one(page, self._mode)

    def unregister(self, page) -> None:
        self._pages = [r for r in self._pages if r() is not None and r() is not page]

    def pages(self) -> list:
        return [p for p in (r() for r in self._pages) if p is not None]

    @staticmethod
    def _notify_one(page, mode: LayoutMode) -> None:
        fn = getattr(page, "apply_layout", None)
        if callable(fn):
            try:
                fn(mode)
            except RuntimeError:
                pass      # the page has been deleted (the C++ object no longer exists)

    def refresh(self, force: bool = False) -> LayoutMode:
        """Recompute the mode; notify only if it changed (or force)"""
        new = self._compute()
        old, self._mode = self._mode, new
        if force or not new.same_as(old):
            self._pages = [r for r in self._pages if r() is not None]
            for p in self.pages():
                self._notify_one(p, new)
            self.mode_changed.emit(new)
        return new

    def eventFilter(self, obj, e) -> bool:  # noqa: N802
        if e.type() == QEvent.Resize and (obj is self._target or obj is self._content):
            self.refresh()
        return False


# ════════════════════════════ Layout helpers ════════════════════════════
def set_direction(layout: QBoxLayout, vertical: bool) -> None:
    """Switch the layout to vertical (vertical=True) or horizontal without rebuilding the widgets"""
    want = QBoxLayout.TopToBottom if vertical else QBoxLayout.LeftToRight
    if layout.direction() != want:
        layout.setDirection(want)


def vscroll(inner: QWidget, name: str = "", hscroll_if_needed: bool = True) -> QScrollArea:
    """
    Wrap content in a vertically scrolling area (content width follows it): too little height scrolls, not squashes.
    hscroll_if_needed=True (default): normally no horizontal scroll bar; it appears only when the window is so narrow
      that the content cannot shrink further (e.g. after moving to a screen with other scaling, where Windows converts by
      physical pixels and narrows the window), so content is not silently cut off.
      The window's minimum width is not limited, so ResponsiveController can still switch to a narrower layout.
    hscroll_if_needed=False: never a horizontal scroll bar; content with too large a minimum width gets cut off.
    The automatic layout check (tests/qt_testing/layoutcheck) reports both cases: the layout needs work at that width.
    """
    sc = QScrollArea()
    sc.setWidgetResizable(True)
    sc.setFrameShape(QFrame.NoFrame)
    sc.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded if hscroll_if_needed else Qt.ScrollBarAlwaysOff)
    sc.setProperty("qtkitVScroll", True)
    if name:
        sc.setObjectName(name)
    sc.setWidget(inner)
    return sc


def retain_when_hidden(w: QWidget, on: bool = True) -> QWidget:
    """
    Keep the space when hidden. A must for widgets that appear/disappear with the selection: otherwise, on appearing it
    pushes the list down and the second click of a double click lands on another row (the usual cause of failed
    double clicks).
    """
    sp = w.sizePolicy()
    sp.setRetainSizeWhenHidden(on)
    w.setSizePolicy(sp)
    return w


def ignore_width(w: QWidget) -> QWidget:
    """Demand no minimum width (long text does not widen the layout; the full content must be viewable elsewhere)"""
    sp = w.sizePolicy()
    sp.setHorizontalPolicy(QSizePolicy.Ignored)
    w.setSizePolicy(sp)
    return w


# ════════════════════════════ Screens and window position ════════════════════════════
def screen_rects() -> List[QRect]:
    """Available area of all screens now (fetched each time, no QScreen kept); the first is the primary screen"""
    prim = QGuiApplication.primaryScreen()
    out = [QRect(prim.availableGeometry())] if prim is not None else []
    for s in QGuiApplication.screens():
        if prim is not None and s.name() == prim.name():
            continue
        out.append(QRect(s.availableGeometry()))
    return out


def fit_rect_to_screens(rect: QRect, screens: Optional[Sequence[QRect]] = None, frame_w: int = 16,
                        frame_h: int = 40, min_w: int = 320, min_h: int = 240, min_visible: int = 160 * 80) -> QRect:
    """
    Fix a remembered window position (content area, logical coords) into the screens visible now; returns the new rect:
      - its screen is gone (e.g. now using RDP), or the visible area is under min_visible: move to the primary screen
        (first in the list);
      - larger than the screen: shrink to fit;
      - partly outside: push back inside.
    screens: list of available screen areas (first is primary; default = screen_rects()).
    frame_w/frame_h: approximate size taken by the window frame and title bar. min_w/min_h: do not shrink below this
    (a smaller screen wins).
    """
    screens = [QRect(s) for s in screens] if screens is not None else screen_rects()
    rect = QRect(rect)
    if not screens:
        return rect
    center = rect.center()
    target = next((s for s in screens if s.contains(center)), None)
    if target is None:
        best, area = None, 0
        for s in screens:
            it = s.intersected(rect)
            a = max(0, it.width()) * max(0, it.height())
            if a > area:
                best, area = s, a
        target = best if (best is not None and area >= min_visible) else screens[0]
    max_w = max(100, target.width() - frame_w)
    max_h = max(100, target.height() - frame_h)
    w = max(min(rect.width(), max_w), min(min_w, max_w))
    h = max(min(rect.height(), max_h), min(min_h, max_h))
    left, top = target.x() + frame_w // 2, target.y() + max(0, frame_h - 8)
    right_lim = target.x() + target.width() - w - frame_w // 2
    bottom_lim = target.y() + target.height() - h - 8
    x = min(max(rect.x(), left), max(left, right_lim))
    y = min(max(rect.y(), top), max(top, bottom_lim))
    return QRect(x, y, w, h)


class ScreenWatcher(QObject):
    """
    Attach to the main window:
      screen_changed(float): the window moved to another screen (argument: new devicePixelRatio); update() is also called
                             on all children; widgets that need to regenerate pixmaps connect to this signal.
      screens_changed(): screens changed at run time (added, removed, primary changed); with keep_visible=True the window
                         is first moved back to a visible position.
    """

    screen_changed = Signal(float)
    screens_changed = Signal()

    def __init__(self, window: QWidget, keep_visible: bool = True,
                 fit: Optional[Callable[[QRect], QRect]] = None):
        super().__init__(window)
        self._win = window
        self._keep = keep_visible
        self._fit = fit or fit_rect_to_screens
        self._hooked = False
        self._last_screen = ""
        window.installEventFilter(self)
        app = QGuiApplication.instance()
        if app is not None:
            app.screenAdded.connect(self._on_screens)
            app.screenRemoved.connect(self._on_screens)
            app.primaryScreenChanged.connect(self._on_screens)
        if window.windowHandle() is not None:
            self._hook()

    def _hook(self) -> None:
        if self._hooked:
            return
        wh = self._win.windowHandle()
        if wh is None:
            return
        self._hooked = True
        scr = wh.screen()
        self._last_screen = scr.name() if scr is not None else ""
        wh.screenChanged.connect(self._on_screen_changed)

    def eventFilter(self, obj, e) -> bool:  # noqa: N802
        if obj is self._win and e.type() == QEvent.Show:
            self._hook()
        return False

    def _on_screen_changed(self, scr) -> None:
        name = scr.name() if scr is not None else ""
        if name == self._last_screen:
            return
        self._last_screen = name
        try:
            self._win.update()
            for w in self._win.findChildren(QWidget):
                w.update()
            self.screen_changed.emit(float(self._win.devicePixelRatioF()))
        except RuntimeError:
            pass

    def check_visible(self) -> bool:
        """Move the window back to a visible position; returns True if it was moved or resized"""
        w = self._win
        if w.isMaximized() or w.isFullScreen():
            return False
        g = w.geometry()
        fixed = self._fit(g)
        if fixed != g:
            w.setGeometry(fixed)
            return True
        return False

    def _on_screens(self, *_a) -> None:
        try:
            if self._keep:
                self.check_visible()
            self.screens_changed.emit()
        except RuntimeError:
            pass


def setup_high_dpi() -> None:
    """
    Call BEFORE creating QApplication: screen scaling is not rounded (PassThrough), so 175% stays 175%.
    Calling after QApplication exists raises RuntimeError (the setting no longer takes effect: wrong call order).
    """
    from PySide6.QtCore import QCoreApplication

    if QCoreApplication.instance() is not None:
        raise RuntimeError("Call setup_high_dpi() before creating the QApplication (it already exists, so this would have no effect)")
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
