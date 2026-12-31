# SPDX-License-Identifier: GPL-3.0-or-later
"""
qtkit.widgets: small widgets (all follow the theme; subclasses can override the appearance)
================================================================
  FlowLayout / FlowWidget   wrapping row layout (supports heightForWidth)
  ElideLabel                label that elides when it does not fit (left/middle/right; horizontal sizePolicy is Ignored;
                            the full text is in the tooltip)
  WrapText                  read-only text box that wraps anywhere (long paths and file names; selectable; height fits text)
  Segmented                 segmented button (single choice); when narrow, uses short texts first, then wraps
  ToggleSwitch              toggle switch (animated; duration from the theme)
  ThinProgress              thin progress bar: determinate (0 to 1) / indeterminate (animates only while visible, low CPU)
  Card                      card container (surface color, radius, border and shadow from the theme)
  set_kind(button, kind)    kind of an ordinary QPushButton ("primary" / "danger" / "flat"; use with theme.base_qss)
All appearance comes from qtkit.theme (set_theme first); to change the drawing, subclass and override paintEvent.
"""
from __future__ import annotations

from typing import Any, List, Optional, Sequence, Tuple

from PySide6.QtCore import QPoint, QRect, QRectF, QSize, Qt, QTimer, QVariantAnimation, Signal
from PySide6.QtGui import QFont, QFontMetrics, QPainter, QPainterPath, QPen, QTextOption
from PySide6.QtWidgets import (
    QAbstractButton, QFrame, QLabel, QLayout, QSizePolicy, QTextEdit, QVBoxLayout, QWidget,
)

from . import theme as TH

__all__ = ["FlowLayout", "FlowWidget", "ElideLabel", "WrapText", "Segmented", "ToggleSwitch", "ThinProgress",
           "Card", "set_kind"]


def set_kind(button: QWidget, kind: str) -> QWidget:
    """Kind of an ordinary button (property qtkitKind), for theme.base_qss; kind: "" / "primary" / "danger" / "flat" """
    button.setProperty("qtkitKind", kind or None)
    TH.repolish(button)
    return button


# ════════════════════════════ Flow layout ════════════════════════════
class FlowLayout(QLayout):
    """
    Horizontal layout that wraps. hspacing/vspacing = None uses the theme's spacing unit (a theme is then needed).
    Hidden items take no space. sizeHint = the size of a single row; the real height comes from heightForWidth.
    """

    def __init__(self, parent: Optional[QWidget] = None, hspacing: Optional[int] = None,
                 vspacing: Optional[int] = None):
        super().__init__(parent)
        self._items: list = []
        self._h_fixed, self._v_fixed = hspacing, vspacing
        self._h = hspacing if hspacing is not None else TH.current_theme().space
        self._v = vspacing if vspacing is not None else TH.current_theme().space
        self.setContentsMargins(0, 0, 0, 0)

    def apply_theme_spacing(self, t: TH.Theme) -> None:
        if self._h_fixed is None:
            self._h = t.space
        if self._v_fixed is None:
            self._v = t.space
        self.invalidate()

    def set_spacings(self, hspacing: int, vspacing: int) -> None:
        self._h_fixed = self._h = int(hspacing)
        self._v_fixed = self._v = int(vspacing)
        self.invalidate()

    def horizontalSpacing(self) -> int:  # noqa: N802
        return self._h

    def verticalSpacing(self) -> int:  # noqa: N802
        return self._v

    def addItem(self, item) -> None:  # noqa: N802
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, i: int):  # noqa: N802
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i: int):  # noqa: N802
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def expandingDirections(self):  # noqa: N802
        return Qt.Orientations(Qt.Orientation(0))

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self._do(QRect(0, 0, width, 0), True)

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802
        super().setGeometry(rect)
        self._do(rect, False)

    def _visible(self):
        for it in self._items:
            w = it.widget()
            if w is not None and w.isHidden():
                continue
            yield it

    def sizeHint(self) -> QSize:  # noqa: N802
        w = h = n = 0
        for it in self._visible():
            s = it.sizeHint()
            w += s.width()
            h = max(h, s.height())
            n += 1
        m = self.contentsMargins()
        return QSize(w + self._h * max(0, n - 1) + m.left() + m.right(), h + m.top() + m.bottom())

    def minimumSize(self) -> QSize:  # noqa: N802
        s = QSize()
        for it in self._visible():
            s = s.expandedTo(it.minimumSize())
        m = self.contentsMargins()
        return s + QSize(m.left() + m.right(), m.top() + m.bottom())

    def _do(self, rect: QRect, test: bool) -> int:
        m = self.contentsMargins()
        area = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x, y, line_h = area.x(), area.y(), 0
        for it in self._visible():
            sz = it.sizeHint()
            if sz.width() > area.width():
                sz.setWidth(max(it.minimumSize().width(), area.width()))
            if x + sz.width() > area.right() + 1 and line_h > 0:
                x, y, line_h = area.x(), y + line_h + self._v, 0
            if not test:
                it.setGeometry(QRect(QPoint(x, y), sz))
            x += sz.width() + self._h
            line_h = max(line_h, sz.height())
        return y + line_h - rect.y() + m.bottom()


class FlowWidget(QWidget):
    """Widget holding a FlowLayout: height follows width (correct inside ordinary layouts and scroll areas)"""

    def __init__(self, parent: Optional[QWidget] = None, hspacing: Optional[int] = None,
                 vspacing: Optional[int] = None):
        super().__init__(parent)
        self.flow = FlowLayout(self, hspacing, vspacing)
        sp = QSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        sp.setHeightForWidth(True)
        self.setSizePolicy(sp)

    def qtkit_apply_theme(self, t: TH.Theme) -> None:
        self.flow.apply_theme_spacing(t)
        self._fit()

    def add(self, w: QWidget) -> QWidget:
        self.flow.addWidget(w)
        self._fit()
        return w

    def clear(self) -> None:
        while self.flow.count():
            it = self.flow.takeAt(0)
            if it is not None and it.widget() is not None:
                it.widget().deleteLater()
        self._fit()

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, w: int) -> int:  # noqa: N802
        return self.flow.heightForWidth(w)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return self.flow.minimumSize()

    def _fit(self) -> None:
        if self.width() > 0:
            h = self.flow.heightForWidth(self.width())
            if h != self.minimumHeight():
                self.setMinimumHeight(h)

    def resizeEvent(self, e) -> None:  # noqa: N802
        super().resizeEvent(e)
        self._fit()


# ════════════════════════════ Text ════════════════════════════
class ElideLabel(QLabel):
    """
    Label that elides when it does not fit: mode = Qt.ElideMiddle (default, for paths) / ElideRight / ElideLeft.
    Horizontal sizePolicy is Ignored (long text does not widen the layout); when elided, the tooltip has the full text.
    setText() sets the full text. The automatic layout check skips such labels (dynamic property qtkitElide).
    """

    def __init__(self, text: str = "", mode=Qt.ElideMiddle, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._full = ""
        self._mode = mode
        self._own_tip = ""
        self.setProperty("qtkitElide", True)
        self.setTextFormat(Qt.PlainText)
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.setWordWrap(False)
        self.set_full_text(text)

    def set_full_text(self, text: str) -> None:
        self._full = "" if text is None else str(text)
        self._refresh()
        self.updateGeometry()

    def setText(self, text: str) -> None:  # noqa: N802
        self.set_full_text(text)

    def full_text(self) -> str:
        return self._full

    def set_elide_mode(self, mode) -> None:
        self._mode = mode
        self._refresh()

    def is_elided(self) -> bool:
        return QLabel.text(self) != self._full

    def _line_h(self, base: int) -> int:
        # Some fonts draw the underline below the descent: keep height >= line spacing + 2 px so it is not cut off
        m = self.contentsMargins()
        return max(base, self.fontMetrics().lineSpacing() + 2 + m.top() + m.bottom())

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        fm = self.fontMetrics()
        return QSize(fm.horizontalAdvance("…") + 2, self._line_h(super().minimumSizeHint().height()))

    def sizeHint(self) -> QSize:  # noqa: N802
        fm = self.fontMetrics()
        m = self.contentsMargins()
        return QSize(fm.horizontalAdvance(self._full) + m.left() + m.right() + 2,
                     self._line_h(super().sizeHint().height()))

    def resizeEvent(self, e) -> None:  # noqa: N802
        super().resizeEvent(e)
        self._refresh()

    def changeEvent(self, e) -> None:  # noqa: N802
        super().changeEvent(e)
        if e.type() in (e.Type.FontChange, e.Type.StyleChange):
            self._refresh()

    def _refresh(self) -> None:
        m = self.contentsMargins()
        avail = max(1, self.width() - m.left() - m.right() - 2 * self.margin())
        shown = self.fontMetrics().elidedText(self._full, self._mode, avail)
        QLabel.setText(self, shown)
        tip = self._full if shown != self._full else ""
        if tip != self._own_tip:
            if not self.toolTip() or self.toolTip() == self._own_tip:
                self.setToolTip(tip)
            self._own_tip = tip


class WrapText(QTextEdit):
    """
    Read-only text box: long paths and file names without spaces wrap anywhere and do not widen the panel; selectable.
    Height follows the content (at most max_lines lines, then it scrolls).
    """

    def __init__(self, text: str = "", max_lines: int = 6, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("qtkitWrapText")
        self.setReadOnly(True)
        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setLineWrapMode(QTextEdit.WidgetWidth)
        self.setWordWrapMode(QTextOption.WrapAnywhere)
        self.setTabChangesFocus(True)
        self.setFocusPolicy(Qt.ClickFocus)
        self.setAcceptRichText(False)
        self._max_lines = max(1, int(max_lines))
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.document().setDocumentMargin(0)
        self.document().contentsChanged.connect(self._fit)
        self.qtkit_apply_theme(TH.current_theme())
        self.setPlainText(text or "")

    def qtkit_apply_theme(self, t: TH.Theme) -> None:
        self.setFont(TH.ui_font(t))
        self.setStyleSheet(
            f"QTextEdit#qtkitWrapText {{ background:transparent; color:{t.text}; border:0;"
            f" selection-background-color:{t.selection}; selection-color:{t.on_selection}; }}")
        self._fit()

    def set_text(self, text: str) -> None:
        if self.toPlainText() != (text or ""):
            self.setPlainText(text or "")
        self._fit()

    def text(self) -> str:
        return self.toPlainText()

    def set_max_lines(self, n: int) -> None:
        self._max_lines = max(1, int(n))
        self._fit()

    def _fit(self) -> None:
        w = max(20, self.viewport().width())
        self.document().setTextWidth(w)
        line = self.fontMetrics().lineSpacing()
        h = int(self.document().size().height() + 0.5)
        h = max(line, min(h, line * self._max_lines))
        m = self.contentsMargins()
        want = h + m.top() + m.bottom() + 2
        if self.height() != want or self.minimumHeight() != want:
            self.setFixedHeight(want)

    def resizeEvent(self, e) -> None:  # noqa: N802
        super().resizeEvent(e)
        self._fit()

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(TH.current_theme().control_h * 4, max(self.height(), self.fontMetrics().lineSpacing() + 2))

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(TH.current_theme().control_h, self.sizeHint().height())


# ════════════════════════════ Segmented button ════════════════════════════
class _Segment(QAbstractButton):
    """One segment of a segmented button, self-painted (fill, border, text). position: only/first/mid/last"""

    def __init__(self, owner: "Segmented"):
        super().__init__(owner)
        self.setCheckable(True)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAttribute(Qt.WA_Hover, True)
        self.position = "only"

    def sizeHint(self) -> QSize:  # noqa: N802
        t = TH.current_theme()
        return QSize(self.fontMetrics().horizontalAdvance(self.text()) + 2 * t.pad_h, t.control_h)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return self.sizeHint()

    def _path(self, r: QRectF, rad: float) -> QPainterPath:
        p = QPainterPath()
        pos = self.position
        tl = bl = rad if pos in ("only", "first") else 0.0
        tr = br = rad if pos in ("only", "last") else 0.0
        x0, y0, x1, y1 = r.left(), r.top(), r.right(), r.bottom()
        p.moveTo(x0 + tl, y0)
        p.lineTo(x1 - tr, y0)
        p.quadTo(x1, y0, x1, y0 + tr) if tr else None
        p.lineTo(x1, y1 - br)
        p.quadTo(x1, y1, x1 - br, y1) if br else None
        p.lineTo(x0 + bl, y1)
        p.quadTo(x0, y1, x0, y1 - bl) if bl else None
        p.lineTo(x0, y0 + tl)
        p.quadTo(x0, y0, x0 + tl, y0) if tl else None
        p.closeSubpath()
        return p

    def paintEvent(self, _e) -> None:  # noqa: N802
        t = TH.current_theme()
        g = QPainter(self)
        g.setRenderHint(QPainter.Antialiasing, True)
        bw = t.border_width
        half = bw / 2.0
        r = QRectF(self.rect()).adjusted(half, half, -half, -half)
        path = self._path(r, float(t.radius_for(self.height())))
        on, en = self.isChecked(), self.isEnabled()
        style = t.button_style
        if on:
            fill = {"solid": TH.qcolor(t.accent), "outline": TH.qcolor(t.accent, 0.10),
                    "tint": TH.qcolor(t.accent, 0.20)}[style]
            fg = t.on_accent if style == "solid" else t.accent
            edge = t.accent
        else:
            fill = TH.qcolor(TH.mix(t.surface1, t.text, 0.07)) if (self.underMouse() and en) else TH.qcolor(t.surface1)
            fg = t.text if en else t.text_disabled
            edge = t.border_strong
        if not en:
            fill = TH.qcolor(t.bg) if not on else TH.qcolor(t.text_disabled, 0.25)
            fg = t.text_disabled
        g.setPen(Qt.NoPen)
        g.setBrush(fill)
        g.drawPath(path)
        if self.hasFocus():
            g.setPen(QPen(TH.qcolor(t.focus), max(1, bw) + 1))
            g.setBrush(Qt.NoBrush)
            g.drawPath(path)
        elif bw:
            g.setPen(QPen(TH.qcolor(edge if en else t.border), bw))
            g.setBrush(Qt.NoBrush)
            g.drawPath(path)
        g.setPen(TH.qcolor(fg))
        f = self.font()
        if on:
            f.setBold(True)
        g.setFont(f)
        g.drawText(QRectF(self.rect()), int(Qt.AlignCenter), self.text())


class Segmented(QWidget):
    """
    Segmented button (single choice). options: [(value, text)] or [(value, text, short text)].
    Wide enough: one joined row; not enough: short texts first (if given); still not: separate segments that wrap.
    Signal changed(value): emitted only when the user changes the choice (set_value does not emit by default).
    """

    changed = Signal(object)

    def __init__(self, options: Sequence[Tuple], value: Any = None, parent: Optional[QWidget] = None):
        super().__init__(parent)
        TH.current_theme()
        self._opts: List[Tuple[Any, str, str]] = []
        for o in options:
            v, text = o[0], str(o[1])
            short = str(o[2]) if len(o) > 2 and o[2] else text
            self._opts.append((v, text, short))
        self._buttons: List[_Segment] = []
        for i, (_v, text, _s) in enumerate(self._opts):
            b = _Segment(self)
            b.setText(text)
            b.clicked.connect(lambda _c=False, idx=i: self._clicked(idx))
            self._buttons.append(b)
        self._value = None
        self._mode = "row"
        sp = QSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        sp.setHeightForWidth(True)
        self.setSizePolicy(sp)
        self.qtkit_apply_theme(TH.current_theme())
        first = self._opts[0][0] if self._opts else None
        self.set_value(value if value is not None else first, emit=False)

    def qtkit_apply_theme(self, t: TH.Theme) -> None:
        f = TH.ui_font(t)
        for b in self._buttons:
            b.setFont(f)
        self.updateGeometry()
        self._arrange()

    # ── Value ──
    def value(self) -> Any:
        return self._value

    def set_value(self, value: Any, emit: bool = False) -> None:
        for (v, _t, _s), b in zip(self._opts, self._buttons):
            b.setChecked(v == value)
        if any(v == value for v, _t, _s in self._opts):
            changed = value != self._value
            self._value = value
            if emit and changed:
                self.changed.emit(value)
        self.update()

    def _clicked(self, idx: int) -> None:
        v = self._opts[idx][0]
        for i, b in enumerate(self._buttons):
            b.setChecked(i == idx)
        if v != self._value:
            self._value = v
            self.changed.emit(v)

    def button_for(self, value: Any) -> Optional[QAbstractButton]:
        for (v, _t, _s), b in zip(self._opts, self._buttons):
            if v == value:
                return b
        return None

    def set_option_text(self, value: Any, text: str, short: Optional[str] = None) -> None:
        for i, (v, _t, s) in enumerate(self._opts):
            if v == value:
                self._opts[i] = (v, str(text), str(short) if short else str(text))
        self.updateGeometry()
        self._arrange()

    def arrangement(self) -> str:
        """Current arrangement: "row" (joined row) / "short" (short texts, one row) / "wrap" (separate, wrapping)"""
        return self._mode

    # ── Arrangement ──
    def _row_width(self, short: bool) -> int:
        t = TH.current_theme()
        total = sum(self._seg_size(s if short else text).width() for _v, text, s in self._opts)
        return total - max(0, len(self._opts) - 1) * t.border_width

    def _bold_font(self):
        f = QFont(self._buttons[0].font()) if self._buttons else QFont(self.font())
        f.setBold(True)
        return f

    def _choose(self, width: int) -> str:
        if not self._opts:
            return "row"
        if width >= self._row_width(False):
            return "row"
        has_short = any(s != tx for _v, tx, s in self._opts)
        if has_short and width >= self._row_width(True):
            return "short"
        return "wrap"

    def _seg_size(self, txt: str) -> QSize:
        t = TH.current_theme()
        fm = self._buttons[0].fontMetrics() if self._buttons else self.fontMetrics()
        w = max(fm.horizontalAdvance(txt), QFontMetrics(self._bold_font()).horizontalAdvance(txt)) + 2 * t.pad_h
        return QSize(int(w), t.control_h)

    def _layout(self, width: int, apply: bool) -> int:
        t = TH.current_theme()
        mode = self._choose(width)
        if apply:
            self._mode = mode
        short = mode in ("short", "wrap")
        if mode != "wrap":
            x = 0
            n = len(self._buttons)
            for i, ((_v, text, s), b) in enumerate(zip(self._opts, self._buttons)):
                txt = s if short else text
                sz = self._seg_size(txt)
                if apply:
                    b.setText(txt)
                    b.position = "only" if n == 1 else ("first" if i == 0 else ("last" if i == n - 1 else "mid"))
                    b.setGeometry(x, 0, sz.width(), sz.height())
                x += sz.width() - t.border_width
            if apply:
                for b in self._buttons:
                    if b.isChecked() or b.hasFocus():
                        b.raise_()
            return t.control_h
        gap = t.space
        x = y = 0
        for (_v, text, s), b in zip(self._opts, self._buttons):
            sz = self._seg_size(s)
            w = min(sz.width(), max(1, width))
            if x > 0 and x + w > width:
                x, y = 0, y + t.control_h + gap
            if apply:
                b.setText(s)
                b.position = "only"
                b.setGeometry(x, y, w, sz.height())
            x += w + gap
        return y + t.control_h

    def _arrange(self) -> None:
        h = self._layout(max(1, self.width()), True)
        if self.minimumHeight() != h:
            self.setMinimumHeight(h)
        for b in self._buttons:
            b.update()

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, w: int) -> int:  # noqa: N802
        return self._layout(max(1, w), False)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(self._row_width(False), TH.current_theme().control_h)

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        widest = max((self._seg_size(s).width() for _v, _t, s in self._opts), default=TH.current_theme().control_h)
        return QSize(widest, TH.current_theme().control_h)

    def resizeEvent(self, e) -> None:  # noqa: N802
        super().resizeEvent(e)
        self._arrange()


# ════════════════════════════ Toggle switch ════════════════════════════
class ToggleSwitch(QAbstractButton):
    """Toggle switch (off/on). Size, colors and animation time come from the theme; toggled(bool) as for any button"""

    def __init__(self, checked: bool = False, parent: Optional[QWidget] = None):
        super().__init__(parent)
        TH.current_theme()
        self.setCheckable(True)
        self.setChecked(bool(checked))
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAttribute(Qt.WA_Hover, True)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self._pos = 1.0 if checked else 0.0
        self._anim = QVariantAnimation(self)
        self._anim.valueChanged.connect(self._on_anim)
        self.toggled.connect(self._animate)
        self.qtkit_apply_theme(TH.current_theme())

    def qtkit_apply_theme(self, t: TH.Theme) -> None:
        self.setFixedSize(self.sizeHint())
        self.update()

    def sizeHint(self) -> QSize:  # noqa: N802
        t = TH.current_theme()
        h = max(14, int(round(t.control_h * 0.62)))
        return QSize(int(round(h * 1.8)), h)

    def _on_anim(self, v) -> None:
        self._pos = float(v)
        self.update()

    def _animate(self, on: bool) -> None:
        ms = TH.current_theme().anim_ms
        end = 1.0 if on else 0.0
        self._anim.stop()
        if ms <= 0 or not self.isVisible():
            self._pos = end
            self.update()
            return
        self._anim.setDuration(ms)
        self._anim.setStartValue(self._pos)
        self._anim.setEndValue(end)
        self._anim.start()

    def knob_position(self) -> float:
        """0 = off, 1 = on; in between while animating (for tests)"""
        return self._pos

    def paintEvent(self, _e) -> None:  # noqa: N802
        t = TH.current_theme()
        g = QPainter(self)
        g.setRenderHint(QPainter.Antialiasing, True)
        en = self.isEnabled()
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        rad = r.height() / 2.0 if t.radius_small >= self.height() // 2 else min(float(t.radius_small), r.height() / 2.0)
        p = self._pos
        off_fill, on_fill = TH.qcolor(t.surface3), TH.qcolor(t.accent if en else t.text_disabled)
        fill = TH.qcolor(TH.mix(off_fill.name(), on_fill.name(), p))
        g.setBrush(fill)
        if self.hasFocus():
            g.setPen(QPen(TH.qcolor(t.focus), 2))
        elif t.border_width:
            g.setPen(QPen(TH.qcolor(t.border_strong if p < 0.5 else (t.accent if en else t.text_disabled)),
                          t.border_width))
        else:
            g.setPen(Qt.NoPen)
        g.drawRoundedRect(r, rad, rad)
        pad = max(2.0, r.height() * 0.14)
        d = r.height() - 2 * pad
        x = r.left() + pad + (r.width() - 2 * pad - d) * p
        knob = TH.mix(t.text_dim, t.on_accent, p) if en else t.bg
        g.setPen(Qt.NoPen)
        g.setBrush(TH.qcolor(knob))
        kr = QRectF(x, r.top() + pad, d, d)
        krad = d / 2.0 if rad >= r.height() / 2.0 - 0.5 else max(0.0, rad - pad)
        g.drawRoundedRect(kr, krad, krad)


# ════════════════════════════ Thin progress bar ════════════════════════════
class ThinProgress(QWidget):
    """
    Thin progress bar. set_value(0 to 1) = determinate; set_indeterminate(True) = indeterminate (a short piece moving).
    The indeterminate animation runs only while the widget is visible (about 30 frames per second; 8 when the theme's
    anim_ms is 0), so it does not use much CPU.
    """

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        TH.current_theme()
        self._value = 0.0
        self._indet = False
        self._phase = 0.0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.qtkit_apply_theme(TH.current_theme())

    def qtkit_apply_theme(self, t: TH.Theme) -> None:
        self.setFixedHeight(max(3, t.space // 2 + 2))
        self._timer.setInterval(33 if t.anim_ms > 0 else 125)
        self.update()

    def sizeHint(self) -> QSize:  # noqa: N802
        t = TH.current_theme()
        return QSize(t.control_h * 4, max(3, t.space // 2 + 2))

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(TH.current_theme().control_h, self.sizeHint().height())

    def set_value(self, ratio: float) -> None:
        self._value = max(0.0, min(1.0, float(ratio)))
        self.set_indeterminate(False)
        self.update()

    def value(self) -> float:
        return self._value

    def set_indeterminate(self, on: bool) -> None:
        self._indet = bool(on)
        self._sync_timer()
        self.update()

    def is_indeterminate(self) -> bool:
        return self._indet

    def animating(self) -> bool:
        return self._timer.isActive()

    def _sync_timer(self) -> None:
        run = self._indet and self.isVisible()
        if run and not self._timer.isActive():
            self._timer.start()
        elif not run and self._timer.isActive():
            self._timer.stop()

    def showEvent(self, e) -> None:  # noqa: N802
        super().showEvent(e)
        self._sync_timer()

    def hideEvent(self, e) -> None:  # noqa: N802
        super().hideEvent(e)
        self._sync_timer()

    def _tick(self) -> None:
        if not self.isVisible():
            self._sync_timer()
            return
        self._phase = (self._phase + 0.018 * (self._timer.interval() / 33.0)) % 1.0
        self.update()

    def paintEvent(self, _e) -> None:  # noqa: N802
        t = TH.current_theme()
        g = QPainter(self)
        g.setRenderHint(QPainter.Antialiasing, True)
        r = QRectF(self.rect())
        rad = min(r.height() / 2.0, float(t.radius_small))
        g.setPen(Qt.NoPen)
        g.setBrush(TH.qcolor(t.surface3))
        g.drawRoundedRect(r, rad, rad)
        g.setBrush(TH.qcolor(t.accent if self.isEnabled() else t.text_disabled))
        if self._indet:
            seg = r.width() * 0.28
            x = -seg + (r.width() + seg) * self._phase
            g.setClipRect(r)
            g.drawRoundedRect(QRectF(x, 0, seg, r.height()), rad, rad)
        elif self._value > 0:
            g.drawRoundedRect(QRectF(0, 0, max(r.height(), r.width() * self._value), r.height()), rad, rad)


# ════════════════════════════ Card ════════════════════════════
class Card(QFrame):
    """
    Card container: surface color (level 1 to 3), radius (radius_large), border and shadow from the theme.
    Put content in self.body (QVBoxLayout). Padding = theme spacing x 2 (plus the shadow margin when there is a shadow).
    """

    def __init__(self, level: int = 2, parent: Optional[QWidget] = None):
        super().__init__(parent)
        TH.current_theme()
        self._level = int(level)
        self.body = QVBoxLayout(self)
        self.qtkit_apply_theme(TH.current_theme())

    def qtkit_apply_theme(self, t: TH.Theme) -> None:
        m = t.shadow_margin
        p = t.space * 2
        self.body.setContentsMargins(m + p, m + p, m + p, m + p)
        self.body.setSpacing(t.space * 2)
        self.setPalette(TH.make_palette(t))
        self.update()

    def set_level(self, level: int) -> None:
        self._level = int(level)
        self.update()

    def level(self) -> int:
        return self._level

    def paintEvent(self, _e) -> None:  # noqa: N802
        t = TH.current_theme()
        g = QPainter(self)
        m = t.shadow_margin
        TH.paint_surface(g, QRectF(self.rect()).adjusted(m, m, -m, -m), t, level=self._level, large=True,
                         border=True, shadow=True)
