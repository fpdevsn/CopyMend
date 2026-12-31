# SPDX-License-Identifier: GPL-3.0-or-later
"""
qtkit.icons: vector icons and high DPI
================================================================
Small icons are always painted directly with QPainter (vectors), sharp at any screen scaling:
  IconWidget        small icon widget painted in paintEvent (stays sharp when dragged between screens of different scaling)
  multi_icon()      where a QIcon is needed (buttons, list items): pixmaps for several scalings from 100% to 300%
                    (including the disabled color), Qt picks one for the window's screen
  register_icon()   register the program's own icon painter (the package only has the few its own widgets need)
  app_icon_from_pngs()  application icon: a QIcon from PNG bytes of several sizes (addPixmap each, no disk read)

Built-in icons: close (✕), chevron_down, chevron_up, chevron_right, check. Color is decided by the caller or the theme.
Painter signature: fn(painter: QPainter, size: float, color: QColor) -> None, drawing in (0,0) to (size,size).
"""
from __future__ import annotations

import math
from typing import Callable, Dict, Mapping, Optional, Tuple, Union

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import QSizePolicy, QWidget

__all__ = ["register_icon", "has_icon", "icon_names", "paint_icon", "icon_pixmap", "multi_icon", "IconWidget",
           "app_icon_from_pngs", "DPR_STEPS", "clear_icon_cache"]

Painter = Callable[[QPainter, float, QColor], None]
ColorLike = Union[str, QColor]
DPR_STEPS: Tuple[float, ...] = (1.0, 1.25, 1.5, 1.75, 2.0, 2.25, 2.5, 3.0)
_REGISTRY: Dict[str, Painter] = {}
_CACHE: Dict[tuple, QIcon] = {}


def _pen(color: QColor, size: float) -> QPen:
    return QPen(color, max(1.2, size / 10.0), Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)


def _close(g: QPainter, s: float, c: QColor) -> None:
    g.setPen(_pen(c, s))
    a, b = s * 0.26, s * 0.74
    g.drawLine(QPointF(a, a), QPointF(b, b))
    g.drawLine(QPointF(b, a), QPointF(a, b))


def _chev(points):
    def fn(g: QPainter, s: float, c: QColor) -> None:
        g.setPen(_pen(c, s))
        g.drawPolyline(QPolygonF([QPointF(x * s, y * s) for x, y in points]))
    return fn


def _check(g: QPainter, s: float, c: QColor) -> None:
    g.setPen(_pen(c, s))
    g.drawPolyline(QPolygonF([QPointF(s * .22, s * .52), QPointF(s * .42, s * .72), QPointF(s * .80, s * .30)]))


_REGISTRY.update({
    "close": _close,
    "chevron_down": _chev(((.28, .40), (.50, .62), (.72, .40))),
    "chevron_up": _chev(((.28, .60), (.50, .38), (.72, .60))),
    "chevron_right": _chev(((.40, .28), (.62, .50), (.40, .72))),
    "check": _check,
})


def register_icon(name: str, fn: Painter, replace: bool = False) -> None:
    """Register your own icon. An existing name is only overwritten with replace=True (protects built-in icons)"""
    if not callable(fn):
        raise TypeError("register_icon needs a painting function fn(painter, size, color)")
    if name in _REGISTRY and not replace:
        raise ValueError(f"Icon {name!r} is already registered; pass replace=True to overwrite it")
    _REGISTRY[name] = fn
    clear_icon_cache()


def has_icon(name: str) -> bool:
    return name in _REGISTRY


def icon_names() -> Tuple[str, ...]:
    return tuple(sorted(_REGISTRY))


def clear_icon_cache() -> None:
    _CACHE.clear()


def _to_qcolor(color: ColorLike) -> QColor:
    if isinstance(color, QColor):
        return QColor(color)
    from .theme import qcolor

    return qcolor(color)


def paint_icon(g: QPainter, name: str, size: float, color: ColorLike) -> None:
    """Paint the icon in (0,0) to (size,size); does nothing for an unknown name"""
    fn = _REGISTRY.get(name)
    if fn is None:
        return
    g.save()
    g.setRenderHint(QPainter.Antialiasing, True)
    g.setBrush(Qt.NoBrush)
    fn(g, float(size), _to_qcolor(color))
    g.restore()


def icon_pixmap(name: str, size: int, color: ColorLike, dpr: float = 1.0) -> QPixmap:
    px = max(1, int(math.ceil(size * dpr)))
    pm = QPixmap(px, px)
    pm.fill(Qt.transparent)
    pm.setDevicePixelRatio(dpr)
    g = QPainter(pm)
    paint_icon(g, name, float(size), color)
    g.end()
    return pm


def multi_icon(name: str, size: int, color: ColorLike, disabled_color: Optional[ColorLike] = None) -> QIcon:
    """QIcon sharp at 100% to 300% scaling; disabled_color = color when disabled (None = none prepared)"""
    ck = color.name(QColor.HexArgb) if isinstance(color, QColor) else str(color)
    dk = (disabled_color.name(QColor.HexArgb) if isinstance(disabled_color, QColor) else str(disabled_color)) \
        if disabled_color is not None else ""
    key = (name, int(size), ck, dk)
    ic = _CACHE.get(key)
    if ic is None:
        ic = QIcon()
        for d in DPR_STEPS:
            ic.addPixmap(icon_pixmap(name, size, color, d), QIcon.Normal)
            if disabled_color is not None:
                ic.addPixmap(icon_pixmap(name, size, disabled_color, d), QIcon.Disabled)
        if len(_CACHE) > 512:
            _CACHE.clear()
        _CACHE[key] = ic
    return ic


class IconWidget(QWidget):
    """
    Small vector icon widget: painted directly on each repaint, so a change of screen scaling does not blur it.
    color is a color string or the name of a theme color field (e.g. "text_dim", "accent"; follows theme changes).
    size=None derives it from the theme font size (about one line of text).
    """

    def __init__(self, name: str, size: Optional[int] = None, color: str = "text", parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._name = name
        self._size = size
        self._color = color
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.qtkit_apply_theme(None)

    def _px(self) -> int:
        if self._size is not None:
            return int(self._size)
        from .theme import current_theme

        t = current_theme()
        return max(8, int(round(t.base_pt * 1.6)))

    def qtkit_apply_theme(self, _theme) -> None:
        s = self._px()
        self.setFixedSize(s, s)
        self.update()

    def set_icon(self, name: str, color: Optional[str] = None) -> None:
        self._name = name
        if color is not None:
            self._color = color
        self.update()

    def set_color(self, color: str) -> None:
        self._color = color
        self.update()

    def icon_name(self) -> str:
        return self._name

    def resolved_color(self) -> QColor:
        c = self._color
        from .theme import COLOR_FIELDS, current_theme, is_color

        if not is_color(c):
            t = current_theme()
            if c in COLOR_FIELDS or hasattr(t, c):
                c = getattr(t, c)
        col = _to_qcolor(c)
        if not self.isEnabled():
            from .theme import current_theme as ct

            col = _to_qcolor(ct().text_disabled)
        return col

    def sizeHint(self) -> QSize:  # noqa: N802
        s = self._px()
        return QSize(s, s)

    def paintEvent(self, _e) -> None:  # noqa: N802
        if not self._name:
            return
        g = QPainter(self)
        paint_icon(g, self._name, float(min(self.width(), self.height())), self.resolved_color())


def app_icon_from_pngs(pngs: Mapping[int, bytes]) -> QIcon:
    """
    Application icon: pngs = {side: PNG bytes} (e.g. 16, 24, 32, 48, 64, 128, 256), each added with addPixmap so that
    Windows picks the closest size for the title bar, taskbar and Alt+Tab (rather than Qt shrinking one large image).
    The bytes usually come from a generated Python module, so no disk read at run time.
    Unreadable PNGs are skipped; if all fail the QIcon is empty (isNull() is True).
    """
    ic = QIcon()
    for _size, data in sorted(pngs.items()):
        pm = QPixmap()
        if pm.loadFromData(bytes(data), "PNG") and not pm.isNull():
            ic.addPixmap(pm)
    return ic
