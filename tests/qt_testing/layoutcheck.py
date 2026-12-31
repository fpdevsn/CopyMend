# SPDX-License-Identifier: GPL-3.0-or-later
"""
qt_testing.layoutcheck: automatic layout check
================================================================
layout_problems(root, ignore=()) checks every visible button, input, text box and label in root (a window or panel):
  1. Outside the window, or wider than a scroll area that cannot scroll sideways (scrolled out vertically is fine)
  2. Widgets under the same parent overlap each other
  3. Truncated: a non-wrapping label narrower than sizeHint; a wrapping label shorter than heightForWidth; a button
     narrower than sizeHint or squashed in height
     (qtkit.widgets.ElideLabel is exempt, since it elides and the full text can be seen elsewhere; so is any widget
     with the dynamic property qtkitElide)
  4. A vertical scroll area made by qtkit.responsive.vscroll shows a horizontal scroll bar (the content cannot
     shrink to this width)
Returns a list of problems; empty means none found.
ignore: problems whose description contains one of these strings are skipped; widget objects may also be given
(that widget and its children are not checked).
Not caught: table cells, elided text drawn with QPainter, and any layout that breaks no rule but is hard to use,
so the images still have to be looked at.
"""
from __future__ import annotations

from typing import List, Optional, Sequence, Tuple

__all__ = ["layout_problems", "describe"]


def describe(w) -> str:
    from PySide6.QtWidgets import QAbstractButton, QLabel

    name = type(w).__name__
    text = ""
    try:
        if isinstance(w, (QAbstractButton, QLabel)):
            text = (w.text() or "").replace("\n", " ")[:24]
        if not text:
            text = w.accessibleName() or (w.toolTip() or "").split("\n")[0][:24] or w.objectName()
    except Exception:
        pass
    return f"{name} '{text}'" if text else name


def layout_problems(root, ignore: Sequence = (), max_items: int = 80) -> List[str]:
    from PySide6.QtCore import QPoint, QRect, Qt
    from PySide6.QtWidgets import (
        QAbstractButton, QAbstractScrollArea, QAbstractSpinBox, QLabel, QLineEdit, QPlainTextEdit, QTextEdit, QWidget,
    )

    ign_text = [x for x in ignore if isinstance(x, str)]
    ign_widgets = [x for x in ignore if not isinstance(x, str)]
    win = root.window()
    win_rect = QRect(0, 0, win.width(), win.height())
    kinds = (QAbstractButton, QLineEdit, QPlainTextEdit, QTextEdit, QLabel, QAbstractSpinBox)
    problems: List[str] = []

    def top_rect(w) -> QRect:
        return QRect(w.mapTo(win, QPoint(0, 0)), w.size())

    def scroll_clip(w) -> Tuple[Optional[QRect], bool]:
        p = w.parentWidget()
        while p is not None and p is not win:
            gp = p.parentWidget()
            if isinstance(gp, QAbstractScrollArea) and gp.viewport() is p:
                return top_rect(p), gp.horizontalScrollBarPolicy() != Qt.ScrollBarAlwaysOff
            p = gp
        return None, False

    def ignored(w) -> bool:
        p = w
        while p is not None:
            if any(p is x for x in ign_widgets):
                return True
            p = p.parentWidget()
        return False

    def effectively_visible(w) -> bool:
        if not w.isVisible() or w.width() <= 0 or w.height() <= 0:
            return False
        r = top_rect(w)
        p = w.parentWidget()
        while p is not None and p is not win:
            pr = top_rect(p)
            gp = p.parentWidget()
            if isinstance(gp, QAbstractScrollArea) and gp.viewport() is p:
                # Scroll area: only vertically scrolled out counts as invisible; sideways overflow is left for later checks
                if r.bottom() < pr.top() or r.top() > pr.bottom():
                    return False
                p = gp.parentWidget() if gp is not win else None      # the viewport already stands for the scroll area
                continue
            if not pr.intersects(r):
                return False
            p = gp
        return True

    def is_inner(w) -> bool:
        """Child widgets inside another widget (e.g. the text box in a spin box) are not checked separately"""
        p = w.parentWidget()
        return isinstance(p, QAbstractSpinBox)

    items = [w for w in root.findChildren(QWidget)
             if isinstance(w, kinds) and effectively_visible(w) and not ignored(w) and not is_inner(w)]
    if isinstance(root, kinds) and effectively_visible(root):
        items.append(root)
    for w in items:
        r = top_rect(w)
        clip, can_h = scroll_clip(w)
        if clip is None:
            if not win_rect.adjusted(-1, -1, 1, 1).contains(r):
                problems.append(f"outside the window: {describe(w)} {r.x()},{r.y()} {r.width()}x{r.height()}"
                                f" (window {win.width()}x{win.height()})")
        elif not can_h and (r.left() < clip.left() - 1 or r.right() > clip.right() + 1):
            problems.append(f"wider than the scroll area: {describe(w)} x={r.x()} to {r.right()}"
                            f" (visible {clip.left()} to {clip.right()})")
        try:
            if w.property("qtkitElide"):
                continue
            if isinstance(w, QLabel):
                if not w.text() or (w.pixmap() is not None and not w.pixmap().isNull()):
                    continue
                if w.wordWrap():
                    need = w.heightForWidth(w.width())
                    if need > 0 and w.height() < need - 2:
                        problems.append(f"text cut off (not high enough when wrapped): {describe(w)} height {w.height()}, needs {need}")
                elif w.width() < w.sizeHint().width() - 2:
                    problems.append(f"text cut off: {describe(w)} width {w.width()}, needs {w.sizeHint().width()}")
            elif isinstance(w, QAbstractButton) and w.text() and w.layout() is None:
                sh = w.sizeHint()
                if w.width() < sh.width() - 2:
                    problems.append(f"button text cut off: {describe(w)} width {w.width()}, needs {sh.width()}")
                if w.height() < sh.height() - 4:
                    problems.append(f"button squashed: {describe(w)} height {w.height()}, needs {sh.height()}")
            elif isinstance(w, QAbstractButton) and w.layout() is not None and w.hasHeightForWidth():
                need = w.heightForWidth(w.width())
                if need > 0 and w.height() < need - 2:
                    problems.append(f"button not high enough: {describe(w)} height {w.height()}, needs {need}")
        except Exception:
            pass
    by_parent = {}
    for w in items:
        by_parent.setdefault(id(w.parentWidget()), []).append(w)
    for sibs in by_parent.values():
        for i in range(len(sibs)):
            ri = top_rect(sibs[i])
            for j in range(i + 1, len(sibs)):
                it = ri.intersected(top_rect(sibs[j]))
                if it.width() > 2 and it.height() > 2:
                    problems.append(f"overlap: {describe(sibs[i])} and {describe(sibs[j])} ({it.width()}x{it.height()})")
    # A vertical scroll area from qtkit.responsive.vscroll shows a horizontal bar: content cannot shrink to this width
    for sc in [root] + root.findChildren(QAbstractScrollArea):
        if (isinstance(sc, QAbstractScrollArea) and sc.property("qtkitVScroll") and sc.isVisible()
                and sc.horizontalScrollBar().isVisible() and not ignored(sc)):
            inner = sc.widget() if hasattr(sc, "widget") else None
            need = inner.minimumSizeHint().width() if inner is not None else 0
            problems.append(f"horizontal scroll bar in a vertical scroll area (content needs {need}, visible {sc.viewport().width()})"
                            f": {describe(sc)}")
    seen, out = set(), []
    for p in problems:
        if p in seen or any(k in p for k in ign_text):
            continue
        seen.add(p)
        out.append(p)
    return out[:max_items]
