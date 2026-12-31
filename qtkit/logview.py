# SPDX-License-Identifier: GPL-3.0-or-later
"""
qtkit.logview: console-style log area
================================================================
  LogView (QPlainTextEdit subclass)
    - read-only, monospace font, selectable and copyable (right click opens an in-window menu: copy / select all)
    - parses ANSI color: 16 foreground/background colors (30-37, 90-97, 40-47, 100-107), bold (1/22), reset (0, 39, 49);
      other control codes (cursor movement, erase line, OSC title) are filtered out. Colors come from the theme's ansi
    - full-width characters such as CJK: use the UI font with adjusted size and letter spacing so that one full-width
      character is exactly two half-width ones wide, keeping columns aligned in mixed text
    - keeps at most max_lines lines (the oldest are dropped)
    - does not force a jump to the bottom while the user has scrolled up; follows again after returning to the bottom
    - write(text) may be called from any thread (thread-safe): text goes into a queue and the main thread writes it in
      batches with a time limit each, so heavy output does not freeze the window; when the queue exceeds max_lines the
      oldest are dropped at once (they would be trimmed anyway)
    - append_line(text) must be called on the main thread and writes immediately
    - on a theme change, content already on screen is recolored for the new theme
  AnsiParser: ANSI parser usable on its own (stateful: color carries to the next line until reset)
  char_cells(text): how many half-width cells the text takes (full-width characters count 2)
All appearance comes from qtkit.theme. This widget writes no files and prints nothing (saving a log is up to the program).
"""
from __future__ import annotations

import re
import threading
import time
import unicodedata
from collections import deque
from typing import Deque, List, Optional, Sequence, Tuple

from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtGui import QFont, QFontMetricsF, QTextCharFormat, QTextCursor, QTextOption
from PySide6.QtWidgets import QPlainTextEdit, QWidget

from . import theme as TH

__all__ = ["LogView", "AnsiParser", "Span", "split_by_width", "is_wide", "char_cells", "strip_ansi"]

# (text, foreground color index 0-15 or None, background color index 0-15 or None, bold)
Span = Tuple[str, Optional[int], Optional[int], bool]

_CSI = re.compile(r"\x1b\[([0-?]*)([ -/]*)([@-~])")
_OSC = re.compile(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")
_OTHER_ESC = re.compile(r"\x1b[@-Z\\-_]?")


def is_wide(ch: str) -> bool:
    return unicodedata.east_asian_width(ch) in ("W", "F")


def char_cells(text: str) -> int:
    if text.isascii():
        return len(text)
    return sum(2 if is_wide(c) else 1 for c in text)


def split_by_width(text: str) -> List[Tuple[str, bool]]:
    """Split text into [(fragment, is full-width)]"""
    if text.isascii():
        return [(text, False)] if text else []
    out: List[Tuple[str, bool]] = []
    buf, cur = [], None
    for ch in text:
        w = is_wide(ch)
        if cur is None or w == cur:
            buf.append(ch)
            cur = w
        else:
            out.append(("".join(buf), cur))
            buf, cur = [ch], w
    if buf:
        out.append(("".join(buf), bool(cur)))
    return out


def strip_ansi(text: str) -> str:
    """Remove all ANSI control codes"""
    return _OTHER_ESC.sub("", _CSI.sub("", _OSC.sub("", text)))


class AnsiParser:
    """Stateful ANSI SGR parser: feed(one line) -> [Span]"""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.fg: Optional[int] = None
        self.bg: Optional[int] = None
        self.bold = False

    def _sgr(self, params: str) -> None:
        codes = [int(x) if x.isdigit() else 0 for x in (params.split(";") if params else ["0"])]
        i = 0
        while i < len(codes):
            c = codes[i]
            if c == 0:
                self.reset()
            elif c == 1:
                self.bold = True
            elif c == 22:
                self.bold = False
            elif 30 <= c <= 37:
                self.fg = c - 30
            elif 90 <= c <= 97:
                self.fg = c - 90 + 8
            elif c == 39:
                self.fg = None
            elif 40 <= c <= 47:
                self.bg = c - 40
            elif 100 <= c <= 107:
                self.bg = c - 100 + 8
            elif c == 49:
                self.bg = None
            elif c in (38, 48):     # 256-color / truecolor: unsupported, skip the parameters
                if i + 1 < len(codes) and codes[i + 1] == 5:
                    i += 2
                elif i + 1 < len(codes) and codes[i + 1] == 2:
                    i += 4
            i += 1

    def feed(self, line: str) -> List[Span]:
        line = _OSC.sub("", line)
        out: List[Span] = []
        pos = 0
        for m in _CSI.finditer(line):
            if m.start() > pos:
                seg = _OTHER_ESC.sub("", line[pos:m.start()])
                if seg:
                    out.append((seg, self.fg, self.bg, self.bold))
            if m.group(3) == "m" and not m.group(2):
                self._sgr(m.group(1))
            pos = m.end()
        if pos < len(line):
            seg = _OTHER_ESC.sub("", line[pos:])
            if seg:
                out.append((seg, self.fg, self.bg, self.bold))
        return out


class LogView(QPlainTextEdit):
    """See the module docstring. max_lines: lines kept at most; wrap: wrap long lines (recommended for narrow layouts)"""

    _wake = Signal()

    FLUSH_INTERVAL_MS = 30       # interval between batched writes
    FLUSH_BUDGET_MS = 12         # maximum time per batch (the rest waits for the next one)
    FLUSH_CHUNK = 40             # lines written between time checks (measured ~0.15 ms each: 40 is ~6 ms, keeps the budget)

    def __init__(self, parent: Optional[QWidget] = None, max_lines: int = 5000, wrap: bool = True):
        super().__init__(parent)
        t = TH.current_theme()
        self.setObjectName("qtkitLog")
        self.setReadOnly(True)
        self.setUndoRedoEnabled(False)
        self.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
        self._max = max(10, int(max_lines))
        self.setMaximumBlockCount(self._max)
        self._parser = AnsiParser()
        self._raw: Deque[List[Span]] = deque(maxlen=self._max)
        self._n_lines = 0
        self._fmts = {}
        self._lock = threading.Lock()
        self._pending: Deque[str] = deque()
        self._scheduled = False
        self.dropped_lines = 0                # lines dropped because the queue was too long (for tests and debugging)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._flush_some)
        self._wake.connect(self._on_wake, Qt.QueuedConnection)
        self.set_wrap(wrap)
        self.qtkit_apply_theme(t)

    # ── Theme and fonts ──
    def qtkit_apply_theme(self, t: TH.Theme) -> None:
        self._theme = t
        mono = QFont(TH.pick_family(t.mono_fonts))
        mono.setStyleHint(QFont.Monospace)
        mono.setFixedPitch(True)
        mono.setPointSizeF(t.base_pt)
        mono.setHintingPreference(QFont.PreferNoHinting)
        self._mono = mono
        wide = QFont(TH.pick_family(t.ui_fonts))
        wide.setHintingPreference(QFont.PreferNoHinting)
        adv = QFontMetricsF(mono).horizontalAdvance("0")
        size = float(t.base_pt)
        self._wide_spacing = 0.0
        if adv > 0:
            for _ in range(6):         # adjust the size: one full-width character is about two half-width ones
                wide.setPointSizeF(max(4.0, size))
                w = QFontMetricsF(wide).horizontalAdvance("\u4e2d")
                if w <= 0 or abs(w - 2 * adv) < 0.02:
                    break
                size = size * (2 * adv) / w
            wide.setPointSizeF(max(4.0, size))
            w = QFontMetricsF(wide).horizontalAdvance("\u4e2d")
            if w > 0 and abs(w - 2 * adv) > 0.01:       # letter spacing covers the remaining gap
                self._wide_spacing = 2 * adv - w
                wide.setLetterSpacing(QFont.AbsoluteSpacing, self._wide_spacing)
        self._wide = wide
        self._fmts = {}
        self.setFont(mono)
        bw = t.border_width
        self.setStyleSheet(
            f"QPlainTextEdit#qtkitLog {{ background:{t.log_bg_color}; color:{t.log_text_color};"
            f" border:{bw}px solid {t.border}; border-radius:{t.radius_for(t.control_h * 2)}px;"
            f" padding:{t.pad_v}px {t.space}px; selection-background-color:{t.selection};"
            f" selection-color:{t.on_selection}; }}")
        self._rerender()

    def cell_widths(self) -> Tuple[float, float]:
        """(half-width advance, full-width advance with spacing), for tests to confirm 2:1"""
        narrow = QFontMetricsF(self._mono).horizontalAdvance("0")
        wide_f = QFont(self._wide)
        wide_f.setLetterSpacing(QFont.AbsoluteSpacing, 0)
        wide = QFontMetricsF(wide_f).horizontalAdvance("\u4e2d") + self._wide_spacing
        return narrow, wide

    def _format(self, fg: Optional[int], bg: Optional[int], bold: bool, wide: bool) -> QTextCharFormat:
        key = (fg, bg, bold, wide)
        fmt = self._fmts.get(key)
        if fmt is None:
            t = self._theme
            base = self._wide if wide else self._mono
            fmt = QTextCharFormat()
            fmt.setFontFamilies([base.family()])
            fmt.setFontPointSize(base.pointSizeF())
            fmt.setFontHintingPreference(QFont.PreferNoHinting)
            fmt.setFontWeight(QFont.Bold if bold else QFont.Normal)
            fmt.setFontItalic(False)
            if wide:
                fmt.setFontLetterSpacingType(QFont.AbsoluteSpacing)
                fmt.setFontLetterSpacing(self._wide_spacing)
            else:
                fmt.setFontFixedPitch(True)
                fmt.setFontStyleHint(QFont.Monospace)
            fmt.setForeground(TH.qcolor(t.ansi[fg] if fg is not None else t.log_text_color))
            if bg is not None:
                fmt.setBackground(TH.qcolor(t.ansi[bg]))
            self._fmts[key] = fmt
        return fmt

    # ── Writing ──
    def _insert(self, lines: Sequence[List[Span]]) -> None:
        if not lines:
            return
        sb = self.verticalScrollBar()
        at_bottom = sb.value() >= sb.maximum() - 2
        old_val = sb.value()
        old_blocks = self.document().blockCount() if self._n_lines else 0
        cur = QTextCursor(self.document())
        cur.movePosition(QTextCursor.End)
        cur.beginEditBlock()
        for spans in lines:
            if self._n_lines:
                cur.insertBlock()
            for text, fg, bg, bold in spans:
                for run, wide in split_by_width(text):
                    cur.insertText(run, self._format(fg, bg, bold, wide))
            self._n_lines += 1
        cur.endEditBlock()
        if at_bottom:
            sb.setValue(sb.maximum())
        else:
            # the user has scrolled up: when the oldest lines are trimmed, keep the same content on screen
            removed = old_blocks + len(lines) - self.document().blockCount()
            if removed > 0:
                sb.setValue(max(0, old_val - removed))

    def _spans_of(self, text: str) -> List[List[Span]]:
        out = []
        for ln in text.split("\n"):
            if "\r" in ln:
                ln = ln.rstrip("\r")
                if "\r" in ln:            # progress rewritten in place: keep only the last one
                    ln = ln.rsplit("\r", 1)[1]
            out.append(self._parser.feed(ln))
        return out

    def append_line(self, text: str) -> None:
        """(Main thread) add one or more lines (separated by \\n) immediately"""
        lines = self._spans_of(str(text))
        self._raw.extend(lines)
        self._insert(lines)

    def write(self, text: str) -> None:
        """(Any thread) add one or more lines; written to the screen in batches so it does not freeze"""
        parts = str(text).split("\n")
        with self._lock:
            self._pending.extend(parts)
            over = len(self._pending) - self._max
            if over > 0:
                for _ in range(over):
                    self._pending.popleft()
                self.dropped_lines += over
            need = not self._scheduled
            self._scheduled = True
        if need:
            self._wake.emit()

    def _on_wake(self) -> None:
        if not self._timer.isActive():
            self._timer.start(self.FLUSH_INTERVAL_MS)

    def _flush_some(self) -> None:
        t0 = time.perf_counter()
        budget = self.FLUSH_BUDGET_MS / 1000.0
        while True:
            with self._lock:
                chunk = [self._pending.popleft() for _ in range(min(self.FLUSH_CHUNK, len(self._pending)))]
                if not chunk:
                    self._scheduled = False
                    return
            lines = [self._parser.feed(self._spans_line(s)) for s in chunk]
            self._raw.extend(lines)
            self._insert(lines)
            if time.perf_counter() - t0 > budget:
                break
        with self._lock:
            more = bool(self._pending)
            if not more:
                self._scheduled = False
        if more:
            self._timer.start(self.FLUSH_INTERVAL_MS)

    @staticmethod
    def _spans_line(s: str) -> str:
        if "\r" in s:
            s = s.rstrip("\r")
            if "\r" in s:
                s = s.rsplit("\r", 1)[1]
        return s

    def flush(self) -> None:
        """(Main thread) write everything queued right now (for tests or before the program ends)"""
        while True:
            with self._lock:
                chunk = list(self._pending)
                self._pending.clear()
                self._scheduled = False
            if not chunk:
                return
            lines = [self._parser.feed(self._spans_line(s)) for s in chunk]
            self._raw.extend(lines)
            self._insert(lines)

    def pending_count(self) -> int:
        with self._lock:
            return len(self._pending)

    def _rerender(self) -> None:
        if not self._n_lines:
            return
        raw = list(self._raw)
        sb = self.verticalScrollBar()
        at_bottom = sb.value() >= sb.maximum() - 2
        val = sb.value()
        self.clear()
        self._n_lines = 0
        self._insert(raw)
        sb.setValue(sb.maximum() if at_bottom else min(val, sb.maximum()))

    # ── Misc ──
    def clear_log(self) -> None:
        with self._lock:
            self._pending.clear()
            self._scheduled = False
        self.clear()
        self._raw.clear()
        self._n_lines = 0
        self._parser.reset()

    def line_count(self) -> int:
        return self.document().blockCount() if self._n_lines else 0

    def plain_text(self) -> str:
        return self.toPlainText()

    def max_lines(self) -> int:
        return self._max

    def set_max_lines(self, n: int) -> None:
        self._max = max(10, int(n))
        self.setMaximumBlockCount(self._max)
        self._raw = deque(self._raw, maxlen=self._max)

    def set_wrap(self, on: bool) -> None:
        """True: wrap long lines (narrow layouts, no sideways scrolling); False: no wrap (aligned columns, can scroll)"""
        sb = self.verticalScrollBar()
        at_bottom = sb.value() >= sb.maximum() - 2
        if on:
            self.setLineWrapMode(QPlainTextEdit.WidgetWidth)
            self.setWordWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
            self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        else:
            self.setLineWrapMode(QPlainTextEdit.NoWrap)
            self.setWordWrapMode(QTextOption.NoWrap)
            self.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        if at_bottom:
            sb.setValue(sb.maximum())

    def is_wrapped(self) -> bool:
        return self.lineWrapMode() == QPlainTextEdit.WidgetWidth

    def at_bottom(self) -> bool:
        sb = self.verticalScrollBar()
        return sb.value() >= sb.maximum() - 2

    def reset_colors(self) -> None:
        """Reset the ANSI state (the next line starts with the default colors)"""
        self._parser.reset()

    def contextMenuEvent(self, e) -> None:  # noqa: N802
        from .overlay import show_text_menu

        show_text_menu(self, e.globalPos())
        e.accept()
