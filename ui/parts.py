# SPDX-License-Identifier: GPL-3.0-or-later
"""Widgets shared by the pages: path rows, manifest picker, password, number stepper, result area."""
import os

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtGui import QIntValidator
from PySide6.QtWidgets import (QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout,
                               QWidget)

from engine import common as C
from engine import manifest as M
from engine import rar as R
from i18n import join, tr
from qtkit.logview import LogView
from qtkit.overlay import confirm, inform, show_menu
from qtkit.widgets import FlowWidget, ToggleSwitch, set_kind

from . import look
from .blockmap import BlockMap


# ───────────────────────── Small widgets ─────────────────────────

def label(text="", role="", wrap=False, name=""):
    w = QLabel(text)
    w.setTextFormat(Qt.PlainText)
    if role:
        w.setProperty("qtkitRole", role)
    if name:
        w.setObjectName(name)
    if wrap:
        w.setWordWrap(True)
        w.setMinimumWidth(40)
    return w


def paint_level(w, level):
    w.setStyleSheet("color:%s;" % look.LEVELS.get(level, look.LEVELS["dim"]))


def button(text, fn, kind="", small=False, tip=""):
    b = QPushButton(text)
    if kind:
        set_kind(b, kind)
    if small:
        b.setProperty("small", "1")
    if tip:
        b.setToolTip(tip)
    b.clicked.connect(lambda _=False: fn())
    return b


def box(kind, title):
    """A frame whose color has a meaning. kind: "Read" (green, read only) / "Write" (orange, will be written) / "Plain".
    Returns (frame, content layout, title)."""
    f = QFrame()
    f.setObjectName("box" + kind)
    v = QVBoxLayout(f)
    v.setContentsMargins(10, 8, 10, 10)
    v.setSpacing(6)
    t = label(title, wrap=True)
    t.setProperty("boxTitle", "1")
    v.addWidget(t)
    return f, v, t


class Switch(QWidget):
    """A switch with text; clicking the text also toggles it."""
    toggled = Signal(bool)

    def __init__(self, text, on=False):
        super().__init__()
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(8)
        self.s, self.t = ToggleSwitch(on), label(text, wrap=True)
        self.s.setAccessibleName(text)
        h.addWidget(self.s, 0, Qt.AlignVCenter)
        h.addWidget(self.t, 1)
        self.s.toggled.connect(self.toggled)

    def mousePressEvent(self, e):
        if self.isEnabled():
            self.s.toggle()

    def isChecked(self):
        return self.s.isChecked()

    def setChecked(self, on):
        self.s.setChecked(on)


class Stepper(QWidget):
    """A number with a unit and a step button on each side; it can also be typed. The mouse wheel does not change it
    (so scrolling the page cannot change it by accident)."""
    changed = Signal(int)

    def __init__(self, text, low, high, value, unit, tip=""):
        super().__init__()
        self.low, self.high = low, high
        self._value = min(high, max(low, value))
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(4)
        self.name = label(text)
        self.edit = QLineEdit(str(self._value))
        self.edit.setValidator(QIntValidator(0, high, self))
        self.edit.setAlignment(Qt.AlignCenter)
        self.edit.setAccessibleName(text)
        self.edit.setFixedWidth(self.edit.fontMetrics().horizontalAdvance(str(high) + "0") + 30)
        self.edit.editingFinished.connect(lambda: self.setValue(self.edit.text()))
        less, more = (button(t, lambda d=d: self.setValue(self.value() + d), small=True) for t, d in (("\u2212", -1), ("+", 1)))
        for x in (less, more):
            x.setAutoRepeat(True)
        for w in (self.name, less, self.edit, more, label(unit)):
            h.addWidget(w)
        h.addStretch(1)
        if tip:
            for w in (self.edit, self.name):
                w.setToolTip(tip)

    def value(self):
        """The current number; text still being typed in the field counts too."""
        self._take(self.edit.text())
        return self._value

    def _take(self, v):
        try:
            v = min(self.high, max(self.low, int(v)))
        except ValueError:
            v = self._value                 # empty or mistyped: keep the old number
        if v != self._value:
            self._value = v
            self.changed.emit(v)

    def setValue(self, v):
        self._take(v)
        self.edit.setText(str(self._value))


class PathEdit(QLineEdit):
    """A path field that files or folders can be dragged into. When several are dropped, `dropped` lets the owner
    handle them together."""
    dropped = Signal(list)

    def __init__(self, hint):
        super().__init__()
        self.setPlaceholderText(hint)
        self.setAcceptDrops(True)
        self.setMinimumWidth(60)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls() and not self.isReadOnly():
            e.acceptProposedAction()

    dragMoveEvent = dragEnterEvent

    def dropEvent(self, e):
        paths = [os.path.normpath(u.toLocalFile()) for u in e.mimeData().urls() if u.isLocalFile()]
        if paths and not self.isReadOnly():
            self.dropped.emit(paths)
            e.acceptProposedAction()

    def path(self):
        t = self.text().strip().strip('"')
        return os.path.normpath(t) if t else ""


class FileRow(QFrame):
    """One row: name, path, browse button; drive letter and size below; block map and status are added while running.

    kind: "file" / "folder" / "any" (file or folder) / "save" (new file).
    """
    changed = Signal()
    dropped = Signal(object, list)

    def __init__(self, title, hint, kind="file", remove=None):
        super().__init__()
        self.setObjectName("row")
        self.kind, self.length, self.exists = kind, None, False
        v = QVBoxLayout(self)
        v.setContentsMargins(8, 6, 8, 6)
        v.setSpacing(4)
        self.title = label(title)
        self.edit = PathEdit(hint)
        self.edit.setAccessibleName(title)
        self.edit.dropped.connect(lambda ps: self.dropped.emit(self, ps))
        self.setAcceptDrops(True)                           # drop anywhere on the row, not just the field
        self.buttons = []
        if kind in ("file", "any"):
            self.buttons.append(button(tr("row.pick_file") if kind == "any" else tr("row.pick"), self._pick_file))
        if kind in ("folder", "any"):
            self.buttons.append(button(tr("row.pick_folder"), self._pick_folder))
        if kind == "save":
            self.buttons.append(button(tr("row.pick_place"), self._pick_save))
        self.top = QGridLayout()
        self.top.setHorizontalSpacing(6)
        self.top.setVerticalSpacing(4)
        self.top.setColumnStretch(1, 1)
        self.remove_btn = button("✕", lambda: remove(self), tip=tr("row.remove")) if remove else None
        v.addLayout(self.top)
        self.info = label("", "small", wrap=True)
        self.map = BlockMap()
        self.status = label("", wrap=True)
        for w in (self.info, self.map, self.status):
            v.addWidget(w)
            w.hide()
        self.compact = None
        self.set_compact(False)
        self._wait = QTimer(self, singleShot=True, interval=350)
        self._wait.timeout.connect(self.changed)
        self.edit.textChanged.connect(self._typed)

    def dragEnterEvent(self, e):
        self.edit.dragEnterEvent(e)

    dragMoveEvent = dragEnterEvent

    def dropEvent(self, e):
        self.edit.dropEvent(e)

    def set_compact(self, on):
        """Narrow layout: the path gets its own line and the buttons move up to the title line."""
        if on == self.compact:
            return
        self.compact = on
        every = [self.title, self.edit] + self.buttons + ([self.remove_btn] if self.remove_btn else [])
        for w in every:
            self.top.removeWidget(w)
        self.top.addWidget(self.title, 0, 0)
        tail = self.buttons + ([self.remove_btn] if self.remove_btn else [])
        for k, b in enumerate(tail):
            self.top.addWidget(b, 0, 2 + k)
        self.top.addWidget(self.edit, 1 if on else 0, 0 if on else 1, 1, 2 + len(tail) if on else 1)

    def _typed(self, _):
        self.clear_track()                  # new file: the old block map is not its map
        self._wait.start()

    # Browse
    def _pick_file(self):
        p = QFileDialog.getOpenFileName(self.window(), tr("row.pick_file_title"))[0]
        if p:
            self.set_path(p)

    def _pick_folder(self):
        p = QFileDialog.getExistingDirectory(self.window(), tr("row.pick_folder_title"))
        if p:
            self.set_path(p)

    def _pick_save(self):
        p = QFileDialog.getSaveFileName(self.window(), tr("row.pick_place_title"), "",
                                        options=QFileDialog.DontConfirmOverwrite)[0]
        if p:
            self.set_path(p)

    def set_path(self, p):
        self.edit.setText(os.path.normpath(p) if p else "")
        self._wait.stop()
        self.changed.emit()

    def path(self):
        return self.edit.path()

    def tag(self):
        p = self.path()
        if p != self._tag[0]:
            self._tag = p, C.drive_tag(p) if p else ""
        return self._tag[1]

    # Display
    _tag = ("", "")

    def lookup(self):
        p, self.length, self.exists = self.path(), None, False
        try:
            if p and os.path.isfile(p):
                self.length, self.exists = os.path.getsize(p), True
            elif p and os.path.isdir(p):
                self.exists = True
        except OSError:
            pass

    def show_info(self, extra="", level="dim"):
        p = self.path()
        self.info.setVisible(bool(p) and self.map.isHidden())       # with a block map, drive info joins the status line
        if not p:
            return
        if self.kind == "save":
            parts = [self.tag(), extra]
        elif not self.exists or self.kind == "file" and self.length is None or self.kind == "folder" and self.length is not None:
            parts, level = [tr("row.no_" + (self.kind if self.kind in ("file", "folder") else "path"))], "bad"
        else:
            parts = [self.tag(), C.human(self.length) if self.length is not None else tr("row.is_folder"), extra]
        self.info.setText(join(parts, "gap"))
        paint_level(self.info, level)

    def show_track(self, track, man_size=0, part_size=0):
        self.map.setup(man_size, part_size)
        self.map.show_states(track.states, track.verified)
        self.map.show()
        self.info.hide()                    # while running, merge into the status line: room for more maps
        self.set_status(join([self.tag(), track.text], "gap"), track.level)

    def set_status(self, text, level="dim"):
        self.status.setText(text)
        self.status.setVisible(bool(text))
        paint_level(self.status, level)

    def clear_track(self):
        self.map.hide()
        self.map.show_states(b"")
        self.status.hide()

    def lock(self, on):
        self.edit.setReadOnly(on)
        for b in self.buttons + ([self.remove_btn] if self.remove_btn else []):
            b.setEnabled(not on)


class RowList(QWidget):
    """A list of file rows that can grow and shrink. Dropping several files fills the empty rows and adds new ones."""
    changed = Signal()

    def __init__(self, name, hint, kind, start, add_text, limit=12):
        """name: the translation key of a row's title; it takes {number}."""
        super().__init__()
        self.name, self.hint, self.kind, self.limit = name, hint, kind, limit
        self.v = QGridLayout(self)
        self.v.setContentsMargins(0, 0, 0, 0)
        self.v.setSpacing(6)
        self.v.setColumnStretch(0, 1)
        self.v.setColumnStretch(1, 1)
        self.rows, self.compact = [], False
        self.add_btn = button(add_text, self.add)
        for _ in range(start):
            self.add()

    def add(self):
        if len(self.rows) >= self.limit:
            return None
        r = FileRow("", self.hint, self.kind, self.remove)
        r.set_compact(self.compact)
        r.changed.connect(self.changed)
        r.dropped.connect(self._drop)
        self.rows.append(r)
        self._renumber()
        return r

    def remove(self, r):
        if len(self.rows) > 1:
            self.rows.remove(r)
            r.setParent(None)
            r.deleteLater()
            self._renumber()
            self.changed.emit()
        else:
            r.set_path("")
            r.clear_track()

    def _drop(self, row, paths):
        order = [row] + [r for r in self.rows if r is not row and not r.path()]
        for p in paths:
            r = order.pop(0) if order else self.add()
            if r is None:
                break
            r.edit.setText(p)
        self.changed.emit()

    def _renumber(self):
        for i, r in enumerate(self.rows, 1):
            r.title.setText(tr(self.name, number=i))
            r.edit.setAccessibleName(r.title.text())
        for w in self.rows + [self.add_btn]:
            self.v.removeWidget(w)
        n, cols = len(self.rows), 1 if self.compact else 2      # wide layout: two per line
        for k, r in enumerate(self.rows):
            alone = cols == 1 or n == 1
            self.v.addWidget(r, k // cols, k % cols, 1, 2 if alone else 1, Qt.AlignTop)
        self.v.addWidget(self.add_btn, n // cols + 1, 0, 1, 2, Qt.AlignLeft)
        self.add_btn.setVisible(len(self.rows) < self.limit)

    def set_paths(self, paths):
        while len(self.rows) < len(paths) and self.add():
            pass
        for r, p in zip(self.rows, list(paths) + [""] * len(self.rows)):
            r.edit.setText(p)
            r.clear_track()
        self.changed.emit()

    def used(self):
        return [r for r in self.rows if r.path()]

    def paths(self):
        return [r.path() for r in self.used()]

    def set_compact(self, on):
        self.compact = on
        for r in self.rows:
            r.set_compact(on)
        self._renumber()

    def lock(self, on):
        self.add_btn.setVisible(not on and len(self.rows) < self.limit)
        for r in self.rows:
            r.lock(on)


# ───────────────────────── Manifest ─────────────────────────

class ManifestModel(QObject):
    """The manifest currently in use; all pages share it."""
    changed = Signal()

    def __init__(self, store):
        super().__init__()
        self.store, self.man, self.path, self.error = store, None, "", ""

    def load(self, path):
        try:
            self.man, self.path, self.error = M.load(path), path, ""
        except C.CopyError as e:
            self.man, self.path, self.error = None, path, e.text
        self.changed.emit()
        return self.man is not None

    def use(self, man, path):
        self.man, self.path, self.error = man, path or "", ""
        self.changed.emit()

    def load_newest(self):
        if not self.man:
            for p in self.store.manifests()[:1]:
                self.load(p)


def manifest_text(man):
    return join([tr("manifest.info.version", version=man.version), tr("manifest.info.created", created=man.created_text()),
                 tr("manifest.info.size", size=C.human(man.size)), tr("manifest.info.pieces", count=man.nparts)], "gap")


class ManifestCard(QFrame):
    """Manifest picker. Wherever a manifest is used, show its version ID, creation time and file size."""
    dropped = Signal(object, list)

    def __init__(self, model, title):
        super().__init__()
        self.model = model
        self.setObjectName("boxPlain")
        self.setAcceptDrops(True)
        g = QGridLayout(self)
        g.setContentsMargins(10, 8, 10, 8)
        g.setColumnStretch(0, 1)
        t = label(title, wrap=True)                         # long in some languages; the buttons keep their width
        t.setProperty("boxTitle", "1")
        self.info = label("", wrap=True, name="mono")
        self.recent = button(tr("manifest.recent"), self._menu)
        self.pick = button(tr("manifest.pick"), self._pick)
        g.addWidget(t, 0, 0)
        g.addWidget(self.recent, 0, 1)
        g.addWidget(self.pick, 0, 2)
        g.addWidget(self.info, 1, 0, 1, 3)
        model.changed.connect(self.refresh)
        self.refresh()

    def refresh(self):
        m = self.model
        if m.man:
            self.info.setText(manifest_text(m.man))
            paint_level(self.info, "info")
        else:
            self.info.setText(m.error or tr("manifest.none"))
            paint_level(self.info, "bad" if m.error else "dim")

    def _menu(self):
        items = []
        for p in self.model.store.manifests()[:12]:
            items.append((M.file_label(p), lambda p=p: self.model.load(p)))
        show_menu(self.recent, items or [(tr("manifest.none_saved"), None)])

    def _pick(self):
        p = QFileDialog.getOpenFileName(self.window(), tr("manifest.pick_title"), self.model.store.manifest_dir or "",
                                        "%s (*.txt)" % tr("filter.manifest"))[0]
        if p:
            self.model.load(os.path.normpath(p))

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls() and self.pick.isEnabled():
            e.acceptProposedAction()

    def dropEvent(self, e):
        for u in e.mimeData().urls()[:1]:
            self.model.load(os.path.normpath(u.toLocalFile()))

    def lock(self, on):
        self.pick.setEnabled(not on)
        self.recent.setEnabled(not on)


# ───────────────────────── Password ─────────────────────────

class PasswordCard(QFrame):
    """RAR password. Handed only to the in-memory PasswordBook; the input field is cleared as soon as it is added."""
    added = Signal()

    def __init__(self, book, twice, bus):
        super().__init__()
        self.book, self.twice, self.bus = book, twice, bus
        self.setObjectName("boxPlain")
        v = QVBoxLayout(self)
        v.setContentsMargins(10, 8, 10, 8)
        v.setSpacing(6)
        t = label(tr("password.title"))
        t.setProperty("boxTitle", "1")
        v.addWidget(t)
        v.addWidget(label(tr("password.advice"), "small", wrap=True))
        self.fields = []
        self.grid = QGridLayout()
        self.grid.setHorizontalSpacing(6)
        for hint in (tr("password.enter"), tr("password.repeat"))[:2 if twice else 1]:
            e = QLineEdit()
            e.setEchoMode(QLineEdit.Password)
            e.setPlaceholderText(hint)
            e.setAccessibleName(hint)
            e.setMinimumWidth(80)
            e.returnPressed.connect(self.take)
            e.textChanged.connect(lambda _: self._can_wipe())
            self.fields.append(e)
        self.ok = button(tr("password.use"), self.take)
        self.wipe = button(tr("password.clear"), self._clear)
        for w in self.fields + [self.ok, self.wipe]:
            self.grid.addWidget(w)
        v.addLayout(self.grid)
        self.note = label("", "small", wrap=True)
        v.addWidget(self.note)
        bus.changed.connect(self.refresh)
        bus.wiped.connect(self._empty)
        self.compact = None
        self.set_compact(False)
        self.refresh()

    def set_compact(self, on):
        if on == self.compact:
            return
        self.compact = on
        for w in self.fields + [self.ok, self.wipe]:
            self.grid.removeWidget(w)
        n = len(self.fields)
        for k, e in enumerate(self.fields):
            self.grid.addWidget(e, k if on else 0, 0 if on else k, 1, 3 if on else 1)
        self.grid.addWidget(self.ok, n if on else 0, 0 if on else n)
        self.grid.addWidget(self.wipe, n if on else 0, 1 if on else n + 1)
        for c in range(6):
            self.grid.setColumnStretch(c, 0)
        for c in ([2] if on else range(n)):
            self.grid.setColumnStretch(c, 1)

    def refresh(self, message="", level="dim"):
        n = len(self.book)
        self.note.setText(message or (tr("password.not_entered") if not n else join([
            tr("password.remembered", count=n), tr("password.uses_latest" if self.twice else "password.tries_all")])))
        paint_level(self.note, level if message else "ok" if n else "dim")
        self._can_wipe()

    locked = False

    def _can_wipe(self):
        """Both remembered passwords and text typed but not yet submitted can be cleared."""
        self.wipe.setEnabled(not self.locked and (len(self.book) > 0 or any(e.text() for e in self.fields)))

    def _empty(self):
        for e in self.fields:
            e.clear()

    def take(self):
        """Take the password from the input fields. Returns True if nothing was typed (the remembered ones are used);
        returns False and explains if there is a problem."""
        texts = [e.text() for e in self.fields]
        if not any(texts):
            return True
        try:
            if self.twice and texts[0] != texts[1]:
                raise C.CopyError("password.mismatch")
            R.validate_password(texts[0])
        except C.CopyError as e:
            self.refresh(e.text, "bad")
            return False
        self.book.add(texts[0])
        self._empty()
        self.bus.changed.emit()
        self.added.emit()
        return True

    def _clear(self):
        self.bus.wipe(self.book)

    def lock(self, on):
        self.locked = on
        for w in self.fields + [self.ok]:
            w.setEnabled(not on)
        self._can_wipe()


class Bus(QObject):
    """Tell the pages when passwords change."""
    changed = Signal()
    wiped = Signal()

    def wipe(self, book):
        """Clear passwords: the remembered ones and any unsubmitted text in every page's input fields.
        All "clear password" buttons go through here."""
        book.clear()
        self.wiped.emit()
        self.changed.emit()


# ───────────────────────── Result ─────────────────────────

class ResultCard(QFrame):
    """When finished: one clear conclusion, then the details. While running: a live account of the current step."""

    def __init__(self):
        super().__init__()
        self.setObjectName("boxPlain")
        v = QVBoxLayout(self)
        v.setContentsMargins(10, 8, 10, 10)
        v.setSpacing(6)
        self.head = label("", wrap=True, name="head")
        v.addWidget(self.head)
        self.actions = FlowWidget()
        v.addWidget(self.actions)
        self.log = LogView(max_lines=3000)
        self.log.setMinimumHeight(150)
        v.addWidget(self.log)
        self.actions.hide()
        self.hide()
        self._shown = 0

    def begin(self, text):
        self.show()
        self.actions.clear()
        self.actions.hide()
        self.log.clear_log()
        self._shown = 0
        self.head.setText(text)
        paint_level(self.head, "dim")

    def feed(self, messages):
        for m in messages[self._shown:]:
            self.log.write(m)
        self._shown = len(messages)

    def end(self, text, level, report):
        self.head.setText(text)
        paint_level(self.head, level)
        self.log.clear_log()
        self.log.write(report)
        self.log.flush()
        QTimer.singleShot(0, lambda: self.log.verticalScrollBar().setValue(0))      # show the report from the top

    def action(self, text, fn, kind=""):
        b = button(text, fn, kind)
        self.actions.add(b)
        self.actions.show()
        return b


__all__ = [n for n in dir() if not n.startswith("_")]
assert confirm and inform
