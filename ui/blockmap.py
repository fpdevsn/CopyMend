# SPDX-License-Identifier: GPL-3.0-or-later
"""Block map: one strip per file, colored live as it is read. The centerpiece of the program.

When there are far more blocks than pixels, each pixel takes the most severe state, and a damaged block is drawn at
least 3 pixels wide with a red marker above it, so even a single bad block is visible.
The thin line along the bottom is the verification progress (blue); the ticks below it mark the piece file boundaries.
"""
from PySide6.QtCore import QPoint, QPointF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPolygonF
from PySide6.QtWidgets import QSizePolicy, QWidget

from engine import common as C
from i18n import join, tr
from qtkit import theme as TH
from qtkit.overlay import show_tip

from . import look

_COLORS = {k: QColor(v) for k, v in look.STATE_COLORS.items()}
WORDS = {C.UNREAD: "map.unread", C.OK: "map.ok", C.FIXED: "map.fixed", C.DIFF: "map.diff", C.MISSING: "map.missing",
         C.BAD: "map.bad", C.UNREADABLE: "map.unreadable"}
TOP, BAND, GAP, LINE = 6, 20, 2, 3                         # marker area, main band, gap, verification line (logical pixels)


class BlockMap(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.states, self.verified = b"", 0.0
        self.size_ = 0                      # file size; needed to show offsets
        self.part_blocks = 0                # blocks per piece file; 0 = not known yet
        self._tip = None
        self._hover = -1
        self.setMouseTracking(True)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setFixedHeight(TOP + BAND + GAP + LINE + 3)
        self.setAccessibleName(tr("map.name"))

    def sizeHint(self):
        return QSize(300, self.height())

    def setup(self, size, part_size):
        self.size_, self.part_blocks = size, part_size // C.BLOCK if part_size else 0

    def show_states(self, states, verified=0.0):
        """states may be a bytearray the engine is still updating; copy it before comparing, and repaint only on change."""
        states = bytes(states)
        if states != self.states or abs(verified - self.verified) > 1e-6:
            self.states, self.verified = states, verified
            self.update()

    # ── Painting ──
    def paintEvent(self, _):
        g = QPainter(self)
        dpr = self.devicePixelRatioF()
        w = max(1, int(self.width() * dpr))                 # work in physical pixels: finer at high scaling
        px = lambda v: int(round(v * dpr))
        g.scale(1 / dpr, 1 / dpr)
        top, band = px(TOP), px(BAND)
        s, n = self.states, len(self.states)
        g.fillRect(0, top, w, band, _COLORS[C.UNREAD])
        if n:
            bad, runs, fixed = [], [], []
            if n * 4 < w:                                   # few blocks: one cell each, with gaps between
                for i, c in enumerate(s):
                    x, x2 = i * w // n, (i + 1) * w // n
                    g.fillRect(x, top, max(1, x2 - x - px(1)), band, _COLORS[c])
                    if c in C.DAMAGED:
                        bad.append((x + x2) // 2)
            else:
                cols = [max(s[x * n // w:max(x * n // w + 1, (x + 1) * n // w)]) for x in range(w)]
                start = 0
                for x in range(1, w + 1):                   # merge same-color pixels into one run
                    if x == w or cols[x] != cols[start]:
                        if cols[start] in C.DAMAGED:
                            runs.append((start, x))
                        elif cols[start]:
                            wide = x - start
                            if cols[start] != C.OK:         # even one changed block is at least 2 pixels wide
                                wide = max(wide, px(2))
                                fixed.append((min(start, w - wide), wide, _COLORS[cols[start]]))
                            else:
                                g.fillRect(start, top, wide, band, _COLORS[C.OK])
                        start = x
                for x, wide, c in fixed:
                    g.fillRect(x, top, wide, band, c)
                for a, b in runs:                           # bad blocks are drawn last so neighbors cannot cover them
                    bad.append((a + b) // 2)
                    wide = max(b - a, px(3))                # even one bad block is at least 3 pixels wide
                    g.fillRect(min(max(0, (a + b - wide) // 2), w - wide), top - px(1), wide, band + px(2), _COLORS[C.BAD])
            g.setPen(Qt.NoPen)
            g.setBrush(_COLORS[C.BAD])
            g.setRenderHint(QPainter.Antialiasing, True)
            last, half = -99, px(4)
            for x in bad:                                   # red markers on top; skip ones too close together
                if x - last >= px(5):
                    x = min(max(half, x), w - half)
                    g.drawPolygon(QPolygonF([QPointF(x - half, 0), QPointF(x + half, 0), QPointF(x, top - px(1))]))
                    last = x
            g.setRenderHint(QPainter.Antialiasing, False)
        y = top + band + px(GAP)
        g.fillRect(0, y, w, px(LINE), QColor(look.THEME.surface3))
        if self.verified > 0:
            g.fillRect(0, y, int(w * min(1.0, self.verified)), px(LINE), QColor(look.BLUE))
        if self.part_blocks and n > self.part_blocks and w * self.part_blocks / n >= px(5):
            tick = QColor(look.THEME.border_strong)
            for k in range(self.part_blocks, n, self.part_blocks):
                g.fillRect(k * w // n, y + px(LINE), max(1, px(1)), px(3), tick)
        if self._hover >= 0:
            g.fillRect(min(w - 1, int(self._hover * dpr)), top - px(1), max(1, px(1)), band + px(2), QColor("#FFFFFF"))

    # ── Mouse hover ──
    def describe(self, x):
        """Describe the position under the cursor. A bad block nearby (2 pixels either side) takes priority."""
        n, w = len(self.states), max(1, self.width())
        if not n:
            return ""
        a, b = int(x * n / w), max(int(x * n / w), int((x + 1) * n / w) - 1)
        a, b = min(max(0, a), n - 1), min(max(0, b), n - 1)
        lo, hi = min(max(0, int((x - 2) * n / w)), n - 1), min(n, int((x + 3) * n / w) + 1)
        worst = max(self.states[lo:hi])
        one = next((i for i in range(lo, hi) if self.states[i] == worst), a) if worst in C.DAMAGED else a if a == b else None
        i = a if one is None else one
        what = tr(WORDS[self.states[i] if one is not None else max(self.states[a:b + 1])])
        lines = [join([C.blocks_text(i, i) if one is not None else C.blocks_text(a, b), what], "gap"),
                 tr("map.offset", offset=C.commas(i * C.BLOCK))]
        if self.part_blocks:
            lines.append(tr("map.piece", piece="%03d" % (i // self.part_blocks + 1)))
        return join(lines, "line")

    def mouseMoveEvent(self, e):
        x = e.position().x()
        text = self.describe(x)
        self._hover = x if text else -1
        self.update()
        self._drop_tip()
        if text:
            self._tip = show_tip(self.window(), self.mapToGlobal(QPoint(int(x), self.height() - 14)), text)

    def leaveEvent(self, _):
        self._hover = -1
        self._drop_tip()
        self.update()

    def hideEvent(self, _):
        self._drop_tip()

    def _drop_tip(self):
        if self._tip is not None:
            try:
                self._tip.hide()
                self._tip.deleteLater()
            except RuntimeError:
                pass                        # the main window has already deleted it
            self._tip = None


_LEGEND = (("legend.unread", look.GRAY), ("legend.intact", look.GREEN), ("legend.fixed", look.ORANGE),
           ("legend.damaged", look.RED), ("legend.verified", look.BLUE))


class Legend(QWidget):
    """Color legend in small text. Goes on to a second line when the words are too long for one: no color may go
    unexplained in any language."""

    def __init__(self):
        super().__init__()
        self.items = [(tr(key), color) for key, color in _LEGEND]
        p = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        p.setHeightForWidth(True)
        self.setSizePolicy(p)
        self.setFont(TH.ui_font(look.THEME, 0.86))

    def _places(self, width):
        """[(x, line number, text, color)]"""
        fm, x, line, out = self.fontMetrics(), 0, 0, []
        for text, color in self.items:
            w = 13 + fm.horizontalAdvance(text)
            if x and x + w > width:
                x, line = 0, line + 1
            out.append((x, line, text, color))
            x += w + 14
        return out

    def hasHeightForWidth(self):
        return True

    def heightForWidth(self, width):
        return (self._places(width)[-1][1] + 1) * (self.fontMetrics().height() + 4)

    def sizeHint(self):
        return QSize(200, self.heightForWidth(self.width()))

    def minimumSizeHint(self):
        return QSize(60, self.fontMetrics().height() + 4)

    def paintEvent(self, _):
        g = QPainter(self)
        fm = self.fontMetrics()
        h = fm.height() + 4
        for x, line, text, color in self._places(self.width()):
            y = line * h + h // 2
            g.fillRect(x, y - 4, 9, 9, QColor(color))
            g.setPen(QColor(look.THEME.text_dim))
            g.drawText(x + 13, y + fm.ascent() // 2 - 1, text)
