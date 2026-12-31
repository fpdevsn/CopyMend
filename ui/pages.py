# SPDX-License-Identifier: GPL-3.0-or-later
"""The pages: sync, check, repair, split, restore, recovery kit, settings.

A page only handles input, display and confirmation; the real work is done by the Job classes in the engine.
Each page provides:
  ready()  -> (can it start, explanation)
  make()   -> create the job (asks first when confirmation is needed; returns None if cancelled)
  rows(job) -> which row shows which block map
  finish(job) -> what to do after the job ends
"""
import os
import time

from PySide6.QtCore import QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QFileDialog, QFrame, QGridLayout, QHBoxLayout, QLineEdit, QVBoxLayout, QWidget

import i18n
from engine import common as C
from engine import manifest as M
from engine import paths as P
from engine import rescue
from engine import split as S
from engine.check import CheckJob, doubt_text
from engine import rar as R
from engine.repair import RepairJob
from engine.restore import RestoreJob, SpotCheckJob, partial_path, partial_state
from engine.sync import SyncJob
from i18n import join, tr
from qtkit.logview import LogView
from qtkit.overlay import ConfirmDialog, StandardDialog, show_menu
from qtkit.responsive import vscroll
from qtkit.widgets import FlowWidget, Segmented, WrapText, set_kind

from .blockmap import Legend
from .parts import (FileRow, ManifestCard, PasswordCard, ResultCard, RowList, Stepper, Switch, box, button, label,
                    manifest_text, paint_level)

GiB = C.GiB


class PathsDialog(ConfirmDialog):
    """Confirmation before writing: lists full paths and the direction. Long paths may wrap anywhere and are never cut off."""

    def __init__(self, parent, title, text, groups, ok_text, danger=False):
        super().__init__(parent, title, text, ok_text, tr("button.back"), danger)
        self.setMinimumWidth(700)
        at = 1
        for kind, heading, paths in groups:
            f, v, _ = box(kind, heading)
            for p in paths:
                w = WrapText(p, 12)          # full path must be visible, not hidden behind a scrollbar
                v.addWidget(w)
            self.body_layout.insertWidget(at, f)
            at += 1


class Page(QWidget):
    KEY = ""
    state = Signal()                        # input changed: update the bottom button and text

    def __init__(self, app):
        super().__init__()
        self.app = app
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        inner = QWidget()
        self.v = QVBoxLayout(inner)
        self.v.setContentsMargins(12, 10, 12, 12)
        self.v.setSpacing(8)
        self.scroll = vscroll(inner)
        outer.addWidget(self.scroll)
        self.result = ResultCard()
        self.quiet = []                     # settings hidden while a job runs, so the block maps fit
        self.lockable = []
        self.compactable = []
        self._timer = QTimer(self, singleShot=True, interval=0)
        self._timer.timeout.connect(self._refresh_now)
        self.build()
        self.v.addWidget(self.result)
        self.v.addStretch(1)
        self.refresh()

    # For subclasses
    def build(self):
        raise NotImplementedError

    def start_text(self):
        return tr("button.start")

    def ready(self):
        return True, ""

    def make(self):
        raise NotImplementedError

    def rows(self, job):
        return []

    def map_size(self, job):
        m = getattr(job, "man", None)
        return (m.size, m.part_size) if m else (getattr(job, "size", 0), getattr(job, "part_size", 0))

    def update_info(self):
        pass

    def finish(self, job):
        pass

    # Shared
    final = None                            # last conclusion (text, level); any input change brings the hint back

    def refresh(self, *_):
        """Input has changed."""
        self.final = None
        self.update_soon()

    def update_soon(self):
        self._timer.start()                 # merge several changes in one event-loop pass

    def _refresh_now(self):
        self.update_info()
        self.state.emit()

    def manifest_ready(self):
        m = self.app.model
        return m.man, "" if m.man else tr("ready.no_manifest")

    # Changing the language builds a new window; what the user already filled in moves over
    CARRY = ()                              # attributes: FileRow, RowList, Switch, Segmented or QLineEdit

    def carry(self, old):
        for name in self.CARRY:
            a, b = getattr(old, name), getattr(self, name)
            if isinstance(a, RowList):
                b.set_paths(a.paths())
            elif isinstance(a, FileRow):
                b.set_path(a.path())
            elif isinstance(a, Switch):
                b.setChecked(a.isChecked())
            elif isinstance(a, Segmented):
                b.set_value(a.value(), True)
            else:
                b.setText(a.text())

    def begin(self, job):
        for w in self.lockable:
            w.lock(True)
        for w in self.quiet:
            w.setVisible(False)
        for r in self.all_rows():
            r.clear_track()
        self.result.hide()
        self.tick(job)

    def all_rows(self):
        out = []
        for w in self.lockable:
            out += w.rows if isinstance(w, RowList) else [w] if isinstance(w, FileRow) else []
        return out

    def tick(self, job):
        size, part = self.map_size(job)
        for row, track in self.rows(job):
            row.show_track(track, size, part)
        if job.messages:
            if not self.result.isVisibleTo(self):
                self.result.begin(tr("state.running"))
            self.result.feed(job.messages)

    def end(self, job, note):
        for w in self.lockable:
            w.lock(False)
        for w in self.quiet:
            w.setVisible(True)
        self.result.begin("")
        self.result.end(job.conclusion, job.conclusion_level, job.report() + ("\n" + note if note else ""))
        for r in self.all_rows():
            r.looked = None
        self.finish(job)
        self.final = job.brief or job.conclusion, job.conclusion_level
        self.update_soon()
        QTimer.singleShot(60, lambda: self.scroll.ensureWidgetVisible(self.result, 0, 0))

    def apply_layout(self, mode):
        for w in self.compactable:
            w.set_compact(not mode.is_wide)

    # Notes on the file rows
    def look(self, rows, want=None, what="source"):
        """Update each row's drive info; want is the expected size, used to mark it same or different.
        Returns the first problem."""
        seen, problem = {}, ""
        for r in rows:
            p = r.path()
            if not p:
                r.show_info()
                continue
            if getattr(r, "looked", None) != p:
                r.lookup()
                r.looked = p
            extra, level = "", "dim"
            key = C.same_path_key(p)
            if key in seen:
                extra, level = tr("row.duplicate", other=seen[key]), "bad"
                problem = problem or tr("row.duplicate_of", name=r.title.text(), other=seen[key])
            seen[key] = r.title.text()
            if not extra and r.exists and want and r.length is not None:
                extra, level = (tr("row.same_size_as_" + what), "ok") if r.length == want else \
                    (tr("row.other_size_than_" + what), "warn")
            r.show_info(extra, level)
            if not r.exists and r.kind != "save":
                problem = problem or tr("row.not_found", name=r.title.text())
        return problem

    def paths_confirm(self, title, text, groups, ok_text, danger=False):
        return self.app.confirm_paths(title, text, groups, ok_text, danger)


# ═══════════════════════════ Sync ═══════════════════════════

class SyncPage(Page):
    KEY = "sync"
    CARRY = ("src", "dst", "dry", "full")

    def build(self):
        f, v, _ = box("Read", tr("box.source_read"))
        self.src = FileRow(tr("name.source"), tr("sync.hint.source"))
        self.src.changed.connect(self.refresh)
        self.src.dropped.connect(self._drop)
        v.addWidget(self.src)
        self.v.addWidget(f)
        self.wbox, v, self.wtitle = box("Write", "")
        self.dst = RowList("name.target", tr("sync.hint.target"), "file", 2, tr("sync.add_target"))
        self.dst.changed.connect(self.refresh)
        v.addWidget(self.dst)
        self.v.addWidget(self.wbox)
        self.v.addWidget(Legend())
        self.opt, v, _ = box("Plain", tr("page.gear"))
        self.dry = Switch(tr("sync.compare_only"), True)    # on at every start and never remembered: writing is a choice
        self.full = Switch(tr("sync.full_check"), True)
        g = QGridLayout()
        g.setHorizontalSpacing(18)
        g.setVerticalSpacing(8)
        s = self.app.store.settings
        self.limit = Stepper(tr("sync.limit"), 1, 10000, int(s.get("max_change_gib", 1)), "GiB", tr("sync.limit_tip"))
        self.part = Stepper(tr("sync.piece_size"), 1, 100, int(s.get("part_gib", 19)), "GiB", tr("sync.piece_size_tip"))
        self.limit.changed.connect(lambda n: self.app.store.set("max_change_gib", n))
        self.part.changed.connect(lambda n: self.app.store.set("part_gib", n))
        for w in (self.dry, self.full):
            v.addWidget(w)
            w.toggled.connect(self.refresh)
        self.opts = g
        v.addLayout(g)
        self.v.addWidget(self.opt)
        self.quiet = [self.opt]
        self.lockable = [self.src, self.dst]
        self.compactable = [self.src, self.dst]
        self._place(False)

    def _place(self, compact):
        for w in (self.limit, self.part):
            self.opts.removeWidget(w)
        self.opts.addWidget(self.limit, 0, 0)
        self.opts.addWidget(self.part, 1 if compact else 0, 0 if compact else 1)

    def apply_layout(self, mode):
        super().apply_layout(mode)
        self._place(not mode.is_wide)

    def _drop(self, _row, paths):
        """Several dropped at once: the first is the source, the rest are targets."""
        self.src.set_path(paths[0])
        if len(paths) > 1:
            self.dst.set_paths(paths[1:])

    def update_info(self):
        dry = self.dry.isChecked()
        self.full.setEnabled(not dry)
        self.wbox.setObjectName("boxRead" if dry else "boxWrite")
        self.wtitle.setText(tr("box.target_compare") if dry else tr("box.target_write"))
        for w in (self.wbox, self.wtitle):
            w.style().unpolish(w)
            w.style().polish(w)
        self.look([self.src])
        rows = self.dst.used()
        self.problem, self.tail_only = self.look([self.src] + rows, self.src.length, "source"), False
        self.src.show_info()
        if not self.problem and any(r.length != self.src.length for r in rows):
            # A few zero bytes past the end may be left by an interrupted write; the engine looks at them and decides
            self.tail_only = all(r.length is not None and 0 <= r.length - (self.src.length or 0) < 4096 for r in rows)
            self.problem = tr("sync.size_tail_only" if self.tail_only else "sync.size_differs")

    def start_text(self):
        return tr("sync.start_manifest") if not self.dst.paths() else tr("sync.start_compare") if self.dry.isChecked() \
            else tr("sync.start")

    def ready(self):
        if not self.src.path():
            return False, tr("sync.ready.no_source")
        if self.src.length is None:
            return False, tr("sync.ready.source_missing")
        if self.problem:
            return self.tail_only, self.problem
        n = len(self.dst.paths())
        return True, tr("sync.ready.manifest") if not n else \
            tr("sync.ready.compare", count=n) if self.dry.isChecked() else tr("sync.ready.write", count=n)

    def make(self):
        src, dst = self.src.path(), self.dst.paths()
        if not self.app.need_store():
            return None
        if dst and not self.dry.isChecked() and not self.paths_confirm(
                tr("sync.start"), tr("sync.confirm.text"),
                [("Read", tr("box.source_read"), [src]), ("Write", tr("sync.confirm.target"), dst)], tr("sync.start")):
            return None
        return SyncJob(src, dst, self.app.store.manifest_dir, self.part.value() * GiB, self.dry.isChecked(),
                       self.full.isChecked(), max_change=self.limit.value() * GiB)

    def rows(self, job):
        return list(zip([self.src] + self.dst.used(), job.tracks))

    def finish(self, job):
        if job.man:
            self.app.model.use(job.man, job.manifest_path)
        self.app.note_copies([job.source] + job.targets)
        if not job.dry_run or not any(w.different for w in job.outs):
            return
        lines = [job.conclusion]
        for w in job.outs:
            if w.changed_bytes:
                lines.append(tr("sync.differs_by", target=w.label, size=C.human(w.changed_bytes), count=len(w.changed)))
            elif not w.extra:
                lines.append(tr("sync.differs_not", target=w.label))
            if w.extra:
                lines.append(tr("sync.tail_extra", target=w.label, bytes=C.commas(w.extra)))
        self.result.head.setText(join(lines, "line"))
        if job.ok():                                        # after a failure or a cancel nobody knows yet what would be written
            self.result.action(tr("sync.write_now"), lambda: self.dry.setChecked(False))


# ═══════════════════════════ Check ═══════════════════════════

class CheckPage(Page):
    KEY = "check"
    CARRY = ("files",)

    def build(self):
        self.card = ManifestCard(self.app.model, tr("check.manifest"))
        self.v.addWidget(self.card)
        f, v, _ = box("Read", tr("box.check_read"))
        self.files = RowList("name.file", tr("check.hint.files"), "file", 1, tr("check.add_file"))
        self.files.changed.connect(self.refresh)
        v.addWidget(self.files)
        self.v.addWidget(f)
        self.v.addWidget(Legend())
        self.lockable = [self.card, self.files]
        self.compactable = [self.files]
        self.app.model.changed.connect(self.refresh)

    def update_info(self):
        man = self.app.model.man
        self.problem = self.look(self.files.used(), man.size if man else None, "manifest")

    def start_text(self):
        return tr("check.start")

    def ready(self):
        man, why = self.manifest_ready()
        if not man:
            return False, why
        n = len(self.files.paths())
        if not n:
            return False, tr("check.ready.no_files")
        return not self.problem, self.problem or tr("check.ready.go", count=n)

    def make(self):
        return CheckJob(self.app.model.man, self.files.paths())

    def rows(self, job):
        return list(zip(self.files.used(), job.tracks))

    def finish(self, job):
        self.app.note_copies(job.paths)
        doubts = [tr("report.row", name=tr("name.file", number=x.k), text=doubt_text(x.result.version_doubt))
                  for x in job.items if x.result and x.result.version_doubt]
        if any(x.result and x.result.maybe_changed for x in job.items):
            doubts.append(tr("check.maybe_changed"))
        if doubts:
            self.result.head.setText(join([job.conclusion] + doubts, "line"))
        for x in job.items:
            r = x.result
            if r is None or r.intact:
                continue
            others = [y.path for y in job.items if y is not x and y.result and
                      (not r.damaged or any(y.result.states[i] == C.OK for i in r.damaged))]
            # What differs but can be read may be new content, so repairing is offered but not suggested
            self.result.action(tr("check.repair_file", number=x.k), lambda r=r, o=others: self.app.go_repair(r, o),
                               "" if r.differs else "primary")


# ═══════════════════════════ Repair ═══════════════════════════

class RepairPage(Page):
    KEY = "repair"
    CARRY = ("dst", "src")

    def build(self):
        self.known = None                   # check result currently known
        self.again = False
        self.card = ManifestCard(self.app.model, tr("repair.manifest"))
        self.v.addWidget(self.card)
        f, v, _ = box("Write", tr("box.repair_write"))
        self.dst = FileRow(tr("name.repair_target"), tr("repair.hint.target"))
        self.dst.changed.connect(self.refresh)
        self.dst.dropped.connect(lambda r, ps: r.set_path(ps[0]))
        v.addWidget(self.dst)
        self.v.addWidget(f)
        f, v, _ = box("Read", tr("box.good_source_read"))
        self.src = RowList("name.source_n", tr("repair.hint.sources"), "any", 1, tr("sources.add"), 40)
        self.src.changed.connect(self.refresh)
        v.addWidget(self.src)
        self.v.addWidget(f)
        self.v.addWidget(Legend())
        self.pw = PasswordCard(self.app.book, False, self.app.bus)
        self.v.addWidget(self.pw)
        self.lockable = [self.card, self.dst, self.src, self.pw]
        self.compactable = [self.dst, self.src, self.pw]
        self.quiet = [self.pw]
        self.app.model.changed.connect(self.refresh)

    def fill(self, result, sources):
        """Brought over from the check page: the fields are filled in automatically."""
        self.known, self.again = result, False
        self.dst.set_path(result.path)
        self.src.set_paths(sources)
        self.result.hide()
        self.refresh()

    def _usable(self):
        """The known check result. An "intact" one does not count: saying a file is intact requires having actually
        read it this time, and the engine would not use it either."""
        r, man = self.known, self.app.model.man
        return r if r and man and not r.intact and r.path and r.man.blake3 == man.blake3 and self.dst.path() and \
            C.same_path_key(r.path) == C.same_path_key(self.dst.path()) else None

    def update_info(self):
        man = self.app.model.man
        self.problem = self.look([self.dst] + self.src.used(), man.size if man else None, "manifest")
        if self._usable() is None:
            self.again = False
        for r in self.src.used():           # piece files naturally differ in size from the file: not a fault
            if r.exists and r.length is not None and man and r.length != man.size:
                r.show_info(tr("repair.piece_or_other_size"))

    def start_text(self):
        return tr("button.continue") if self.again else tr("repair.start")

    def ready(self):
        man, why = self.manifest_ready()
        if not man:
            return False, why
        if not self.dst.path():
            return False, tr("repair.ready.no_target")
        if self.problem:
            return False, self.problem
        r, known = self._usable(), [tr("repair.ready.check_first")]
        if r:
            dead = len(r.unreadable)
            n = len(r.damaged) - dead
            known = [tr("repair.ready.known", count=n) if n else "", tr("check.sum.unreadable", count=dead) if dead else ""]
        if not self.src.paths():
            # A file that is only too long needs nothing from a source. Without a check result only the engine can tell
            if (not r.damaged and r.actual_size > man.size) if r else (self.dst.length or 0) > man.size:
                return True, join(known + [tr("repair.ready.only_shorten")])
            return False, join(known + [tr("repair.ready.no_sources")])
        return True, join(known + [tr("repair.ready.go")])

    def make(self):
        if not self.pw.take():
            return None
        man, dst, src = self.app.model.man, self.dst.path(), self.src.paths()
        if not self.paths_confirm(tr("repair.start"), self.confirm_text(man, dst),
                                  [("Write", tr("box.repair_write"), [dst])] +
                                  ([("Read", tr("box.good_source_read"), src)] if src else []), tr("repair.start")):
            return None
        return RepairJob(man, dst, src, self.app.book, self.app.tools, self._usable())

    @staticmethod
    def confirm_text(man, path):
        """What a repair does, with both times side by side: a file changed on purpose after the manifest was made is not
        damaged, and a repair would undo that change. This is always said, whatever the times are: VeraCrypt, for one, puts
        the old modification time back."""
        try:
            changed = os.path.getmtime(path)
        except OSError:
            changed = None
        lines = [tr("repair.confirm.manifest_time", version=man.version, created=man.created_text())]
        if changed is not None:
            lines.append(tr("repair.confirm.file_time", modified=time.strftime("%Y-%m-%d %H:%M", time.localtime(changed))))
        return join([tr("repair.confirm.effect"), join(lines, "line"), tr("repair.confirm.maybe_changed")], "para")

    def rows(self, job):
        return [(self.dst, job.tracks[0])]

    def finish(self, job):
        self.known = job.result
        self.again = bool(job.remaining and job.result)
        self.app.note_copies([job.target])
        if job.locked_parts:
            self.pw.refresh(tr("password.locked_pieces", count=len(job.locked_parts)), "bad")


# ═══════════════════════════ Split ═══════════════════════════

class SplitPage(Page):
    KEY = "split"
    CARRY = ("copy", "out", "fmt", "name", "range")

    def build(self):
        self.card = ManifestCard(self.app.model, tr("split.manifest"))
        self.v.addWidget(self.card)
        f, v, _ = box("Read", tr("box.copy_read"))
        self.copy = FileRow(tr("name.copy"), tr("split.hint.copy"))
        self.copy.changed.connect(self.refresh)
        self.copy.dropped.connect(lambda r, ps: r.set_path(ps[0]))
        v.addWidget(self.copy)
        self.v.addWidget(f)
        f, v, _ = box("Write", tr("box.output_write"))
        self.out = FileRow(tr("name.output_folder"), tr("split.hint.output"), "folder")
        self.out.changed.connect(self.refresh)
        self.out.dropped.connect(lambda r, ps: r.set_path(ps[0]))
        v.addWidget(self.out)
        self.v.addWidget(f)
        self.v.addWidget(Legend())

        self.opt, v, _ = box("Plain", tr("split.options"))
        self.fmt = Segmented([(S.RAW, tr("split.format_raw"), tr("split.format_raw_short")),
                              (S.RAR, tr("split.format_rar"), tr("split.format_rar_short"))])
        self.fmt.changed.connect(lambda _: self.refresh())
        v.addWidget(self.fmt)
        self.no_rar = label("", "small", wrap=True)
        v.addWidget(self.no_rar)
        self.note = label("", "small", wrap=True)
        v.addWidget(self.note)
        self.name = QLineEdit()
        self.name.setPlaceholderText(tr("split.hint.name"))
        self.range = QLineEdit()
        self.range.setPlaceholderText(tr("split.hint.range"))
        for e, t in ((self.name, tr("split.name")), (self.range, tr("split.which"))):
            e.setAccessibleName(t)
            e.setMinimumWidth(80)
            e.textChanged.connect(self.refresh)
        g = QGridLayout()
        g.setHorizontalSpacing(8)
        g.setVerticalSpacing(5)
        g.setColumnStretch(1, 1)
        self.preview = label("", "small", wrap=True)
        g.addWidget(label(tr("split.name")), 0, 0)
        g.addWidget(self.name, 0, 1, 1, 2)
        g.addWidget(self.preview, 1, 1, 1, 2)
        g.addWidget(label(tr("split.which")), 2, 0)
        g.addWidget(self.range, 2, 1)
        self.cmp = button(tr("split.compare"), self._compare_menu)
        g.addWidget(self.cmp, 2, 2)
        v.addLayout(g)
        self.diff = label("", wrap=True)
        self.only = button(tr("split.only_changed"), self._only_changed)
        v.addWidget(self.diff)
        h = QHBoxLayout()
        h.addWidget(self.only)
        h.addStretch(1)
        v.addLayout(h)
        self.diff.hide()
        self.only.hide()
        self.rec = Stepper(tr("split.recovery"), 1, 10, int(self.app.store.settings.get("recovery", 5)), "%",
                           tr("split.recovery_tip"))
        self.rec.changed.connect(lambda n: (self.app.store.set("recovery", n), self.refresh()))
        v.addWidget(self.rec)
        self.space = label("", wrap=True)
        v.addWidget(self.space)
        self.v.addWidget(self.opt)
        self.pw = PasswordCard(self.app.book, True, self.app.bus)
        for e in self.pw.fields:
            e.textChanged.connect(self.refresh)
        self.v.addWidget(self.pw)
        self.changed_parts = []
        self.quiet = [self.opt]
        self.lockable = [self.card, self.copy, self.out, self.pw]
        self.compactable = [self.copy, self.out, self.pw]
        self.app.model.changed.connect(self._new_manifest)
        self.app.bus.changed.connect(self.refresh)

    def _new_manifest(self):
        self.diff.hide()
        self.only.hide()
        self.refresh()

    # Compare with an older manifest
    def _compare_menu(self):
        m = self.app.model
        if not m.man:
            self._show_diff(tr("ready.no_manifest"), "bad")
            return
        items = []
        for p in self.app.store.manifests()[:15]:
            if m.path and C.same_path_key(p) == C.same_path_key(m.path):
                continue
            items.append((M.file_label(p), lambda p=p: self.compare_with(p)))
        items.append((tr("split.other_manifest"), self._pick_old))
        show_menu(self.cmp, items)

    def _pick_old(self):
        p = QFileDialog.getOpenFileName(self.window(), tr("split.pick_old"), self.app.store.manifest_dir or "",
                                        "%s (*.txt)" % tr("filter.manifest"))[0]
        if p:
            self.compare_with(p)

    def compare_with(self, path):
        try:
            old = M.load(path)
            nums = M.compare(old, self.app.model.man)
        except C.CopyError as e:
            self._show_diff(e.text, "bad")
            return
        self.changed_parts = nums
        if nums:
            self._show_diff(join([tr("split.changed", version=old.version, created=old.created_text(),
                                     pieces=C.ranges_text(nums), count=len(nums)),
                                  tr("split.unchanged", count=self.app.model.man.nparts - len(nums))]), "info")
        else:
            self._show_diff(tr("split.all_unchanged", version=old.version), "ok")
        self.only.setVisible(bool(nums))

    def _show_diff(self, text, level):
        self.only.hide()
        self.diff.setText(text)
        self.diff.show()
        paint_level(self.diff, level)

    def _only_changed(self):
        self.range.setText(", ".join("%d-%d" % (a, b) if a != b else "%d" % a for a, b in C.runs_of(self.changed_parts)))

    # State
    def numbers(self):
        return C.parse_ranges(self.range.text(), self.app.model.man.nparts)

    def update_info(self):
        t = self.app.tools
        if not t.rar and self.fmt.value() == S.RAR:         # WinRAR is gone: fall back to what still works
            self.fmt.set_value(S.RAW)
        self.fmt.button_for(S.RAR).setEnabled(bool(t.rar))
        self.no_rar.setVisible(not t.rar)
        self.no_rar.setText("" if t.rar else tr("split.rar_unavailable", version="%d.%d" % R.MIN_VERSION, reason=t.note))
        paint_level(self.no_rar, "dim")
        man, rar = self.app.model.man, self.fmt.value() == S.RAR
        self.problem = self.look([self.copy], man.size if man else None, "manifest") or self.look([self.out])
        self.out.show_info()
        self.pw.setVisible(rar)
        self.rec.setVisible(rar)
        self.note.setText(join([tr("split.rar_note"), tr("split.rar_password_note")]) if rar else
                          join([tr("split.raw_note"), tr("split.raw_note_read"), tr("split.raw_join")]))
        paint_level(self.note, "dim" if rar else "warn")
        name = self.name.text()
        self.name_error = ""
        try:
            if name:
                S.check_name(name)
                n = man.nparts if man else 1
                a, b = S.file_name(name, 1, self.fmt.value()), S.file_name(name, n, self.fmt.value())
                self.preview.setText(a if n == 1 else "%s … %s" % (a, b))
            else:
                self.preview.setText(tr("split.preview"))
        except C.CopyError as e:
            self.name_error = e.text
            self.preview.setText(self.name_error)
        paint_level(self.preview, "bad" if self.name_error else "info" if name else "dim")
        self.space.hide()
        self.range_error, self.all_new = "", False
        if man:
            try:
                nums = self.numbers()
                if self.out.exists and self.out.length is None and self.out.path() and name and not self.name_error:
                    plan = S.Plan(man, self.out.path(), name, self.fmt.value(), nums, self.rec.value())
                    self.all_new = len(plan.todo) == len(nums) and not plan.exists
                    self.space.setText(plan.text())
                    paint_level(self.space, "ok" if plan.fits == len(plan.todo) else "warn")
                    self.space.show()
            except C.CopyError as e:
                self.range_error = e.text
                self.space.setText(self.range_error)
                paint_level(self.space, "bad")
                self.space.show()
            except OSError:
                pass

    def start_text(self):
        return tr("split.start")

    def ready(self):
        man, why = self.manifest_ready()
        rar = self.fmt.value() == S.RAR
        for bad, text in ((not man, why), (not self.copy.path(), tr("split.ready.no_copy")), (self.problem, self.problem),
                          (not self.out.path(), tr("split.ready.no_output")),
                          (self.out.length is not None, tr("split.ready.not_folder")),
                          (not self.name.text(), tr("piece_name.empty")), (self.name_error, self.name_error),
                          (self.range_error, self.range_error), (rar and not self.app.tools.rar, tr("rar.not_found")),
                          (rar and not len(self.app.book) and not self.pw.fields[0].text(), tr("password.empty"))):
            if bad:
                return False, text
        return True, tr("split.ready.all_new", count=len(self.numbers())) if self.all_new else tr("split.ready.some_done")

    def make(self):
        rar = self.fmt.value() == S.RAR
        if rar and not self.pw.take():
            return None
        if not self.app.need_store():
            return None
        return S.SplitJob(self.app.model.man, self.copy.path(), self.out.path(), self.name.text(), self.fmt.value(),
                          self.numbers(), self.app.book, self.app.tools, self.app.store.manifest_dir, self.rec.value())

    def rows(self, job):
        return [(self.copy, job.tracks[0]), (self.out, job.tracks[1])]

    def finish(self, job):
        self.app.note_copies([job.copy])



# ═══════════════════════════ Restore ═══════════════════════════

class RestorePage(Page):
    KEY = "restore"
    CARRY = ("mode", "src", "out")

    def build(self):
        self.again = False
        self.mode = Segmented([("full", tr("restore.mode_full"), tr("restore.mode_full_short")),
                               ("spot", tr("restore.mode_spot"), tr("restore.mode_spot_short"))])
        self.mode.changed.connect(lambda _: self.refresh())
        self.v.addWidget(self.mode)
        self.card = ManifestCard(self.app.model, tr("restore.manifest"))
        self.v.addWidget(self.card)
        f, v, _ = box("Read", tr("box.source_read"))
        self.src = RowList("name.source_n", tr("restore.hint.sources"), "any", 1, tr("sources.add"), 40)
        self.src.changed.connect(self.refresh)
        v.addWidget(self.src)
        self.v.addWidget(f)
        self.wbox, v, _ = box("Write", tr("box.restore_write"))
        self.out = FileRow(tr("name.new_file"), tr("restore.hint.output"), "save")
        self.out.changed.connect(self.refresh)
        self.out.dropped.connect(lambda r, ps: r.set_path(ps[0]))
        v.addWidget(self.out)
        self.v.addWidget(self.wbox)
        self.v.addWidget(Legend())
        self.pw = PasswordCard(self.app.book, False, self.app.bus)
        self.v.addWidget(self.pw)
        self.lockable = [self.card, self.src, self.out, self.pw]
        self.compactable = [self.src, self.out, self.pw]
        self.quiet = [self.pw, self.mode]
        self.app.model.changed.connect(self.refresh)

    def update_info(self):
        man, full = self.app.model.man, self.mode.value() == "full"
        self.wbox.setVisible(full)
        self.problem = self.look(self.src.used())
        if not full:
            return
        self.look([self.out])
        p = self.out.path()
        folder = os.path.dirname(p)
        half = bool(p) and os.path.exists(partial_path(p))
        state = partial_state(p, man)[0] if half and man else "none"        # same test as the engine uses
        self.again = state == "resume"
        self.out_error = ""
        if p and os.path.exists(p):
            self.out_error = tr("restore.exists")
        elif p and not os.path.isdir(folder):
            self.out_error = tr("restore.no_folder")
        elif state == "other":
            self.out_error = tr("restore.row.other_version")
        elif p and man and not half:
            import shutil
            try:
                free = shutil.disk_usage(folder).free
                if free < man.size:
                    self.out_error = tr("restore.no_space", need=C.human(man.size), free=C.human(free))
            except OSError:
                pass
        text, level = {"resume": (tr("restore.row.resume"), "info"),
                       "ask": (tr("restore.row.unknown_partial"), "warn")}.get(state, ("", "dim"))
        self.out.show_info(self.out_error or text, "bad" if self.out_error else level)

    def start_text(self):
        return tr("restore.start_spot") if self.mode.value() == "spot" else tr("button.continue") if self.again else \
            tr("restore.start")

    def ready(self):
        man, why = self.manifest_ready()
        if not man:
            return False, why
        if not self.src.paths():
            return False, tr("restore.no_sources")
        if self.problem:
            return False, self.problem
        if self.mode.value() == "spot":
            return True, tr("restore.ready.spot")
        if not self.out.path():
            return False, tr("restore.ready.no_output")
        return not self.out_error, self.out_error or tr("restore.ready.go")

    def make(self):
        if not self.pw.take():
            return None
        man, src = self.app.model.man, self.src.paths()
        if self.mode.value() == "spot":
            return SpotCheckJob(man, src, self.app.book, self.app.tools)
        return RestoreJob(man, src, self.out.path(), self.app.book, self.app.tools)

    def rows(self, job):
        return [(self.src.used()[0] if isinstance(job, SpotCheckJob) else self.out, job.tracks[0])]

    def finish(self, job):
        if job.locked_parts:
            self.pw.refresh(tr("password.locked_pieces", count=len(job.locked_parts)), "bad")
        if isinstance(job, RestoreJob) and job.ok():
            self.app.note_copies([job.out])


# ═══════════════════════════ Recovery kit ═══════════════════════════

class RescuePage(Page):
    KEY = "rescue"

    def carry(self, old):
        for folder, s in old.places.values():
            self.add_place(folder)
            self.places[C.same_path_key(folder)][1].setChecked(s.isChecked())

    def build(self):
        self.v.addWidget(label(tr("kit.about"), "dim", wrap=True))
        self.card = ManifestCard(self.app.model, tr("kit.manifest"))
        self.v.addWidget(self.card)
        f, self.list, _ = box("Write", tr("box.kit_write", folder=rescue.FOLDER))
        self.empty = label(tr("kit.empty"), "dim", wrap=True)
        self.list.addWidget(self.empty)
        self.add_btn = button(tr("kit.add"), self._add)
        fl = FlowWidget()
        fl.add(self.add_btn)
        self.list.addWidget(fl)
        self.v.addWidget(f)
        self.places = {}                    # folder key -> (folder, switch)
        self.lockable = [self.card]
        self.app.model.changed.connect(self.refresh)

    def _add(self):
        p = QFileDialog.getExistingDirectory(self.window(), tr("kit.pick"))
        if p:
            self.add_place(os.path.normpath(p))

    def add_place(self, folder):
        key = C.same_path_key(folder)
        if key in self.places:
            return
        r = QFrame()
        r.setObjectName("row")
        v = QVBoxLayout(r)
        v.setContentsMargins(8, 6, 8, 6)
        v.setSpacing(4)
        s = Switch(C.drive_tag(folder), True)
        s.toggled.connect(self.refresh)
        v.addWidget(s)
        v.addWidget(WrapText(folder, 3))
        self.places[key] = (folder, s)
        self.list.insertWidget(self.list.count() - 1, r)
        self.empty.hide()
        self.refresh()

    def chosen(self):
        return [f for f, s in self.places.values() if s.isChecked()]

    def start_text(self):
        return tr("kit.start")

    def ready(self):
        m = self.app.model
        if not m.man or not m.path:
            return False, tr("ready.no_manifest")
        n = len(self.chosen())
        return bool(n), tr("kit.ready", count=n) if n else tr("kit.no_places")

    def make(self):
        d = self.app.store.manifest_dir
        md5 = [os.path.join(d, n) for n in sorted(os.listdir(d)) if n.lower().endswith(".md5")] if d and os.path.isdir(d) else []
        return rescue.RescueJob(self.chosen(), [self.app.model.path], md5)


# ═══════════════════════════ Settings ═══════════════════════════

PROJECT_URL = "https://github.com/fpdevsn/CopyMend"
SUPPORT_URL = "https://ko-fi.com/fpdevsn"


class TextDialog(StandardDialog):
    """A long text to read, such as a licence."""

    def __init__(self, parent, title, text):
        super().__init__(parent, title)
        self.setMinimumWidth(720)
        view = LogView(max_lines=20000)
        view.setMinimumHeight(420)
        view.write(text)
        view.flush()
        view.verticalScrollBar().setValue(0)
        self.view = view
        self.body_layout.addWidget(view)
        self.add_button(tr("qtkit.close"), "primary", self.accept)


def licence_texts():
    """Everything the bundled components require to be shown: the notices, then each licence in full."""
    out = []
    folder = P.resource("licenses")
    names = [P.resource("THIRD_PARTY_NOTICES.md")]
    names += [os.path.join(folder, n) for n in sorted(os.listdir(folder))] if os.path.isdir(folder) else []
    for p in names:
        try:
            with open(p, encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            continue
        out.append(text if not out else "%s\n%s\n%s\n\n%s" % ("=" * 78, os.path.basename(p), "=" * 78, text))
    return "\n\n".join(out)


class SettingsPage(Page):
    KEY = "gear"

    def build(self):
        f, v, _ = box("Plain", tr("settings.language"))
        self.lang = button(dict(i18n.LANGUAGES)[i18n.language()], lambda: self.app.language_menu(self.lang))
        fl = FlowWidget()
        fl.add(self.lang)
        v.addWidget(fl)
        self.v.addWidget(f)
        f, v, _ = box("Plain", "WinRAR")
        v.addWidget(label(tr("settings.winrar_use"), "small", wrap=True))
        self.rar = label("", wrap=True)
        v.addWidget(self.rar)
        fl = FlowWidget()
        fl.add(button(tr("settings.pick_rar"), self._pick_rar))
        fl.add(button(tr("settings.find_rar"), lambda: self._set_rar("")))
        v.addWidget(fl)
        self.v.addWidget(f)
        f, v, _ = box("Plain", tr("settings.storage"))
        v.addWidget(label(tr("settings.storage_about", manifests=P.MANIFESTS, logs=P.LOGS), "small", wrap=True))
        self.base = WrapText("", 3)
        v.addWidget(self.base)
        self.pick = button(tr("settings.pick_storage"), self.app.pick_base)
        fl = FlowWidget()
        fl.add(self.pick)
        v.addWidget(fl)
        self.v.addWidget(f)
        f, v, _ = box("Plain", tr("password.title"))
        self.pw = label("", wrap=True)
        v.addWidget(self.pw)
        self.wipe = button(tr("password.clear"), lambda: self.app.bus.wipe(self.app.book))
        fl = FlowWidget()
        fl.add(self.wipe)
        v.addWidget(fl)
        self.v.addWidget(f)
        f, v, _ = box("Plain", tr("settings.about"))
        v.addWidget(label("%s %s" % (C.NAME, C.VERSION)))
        v.addWidget(label(tr("settings.licence"), "small", wrap=True))
        fl = FlowWidget()
        self.help = fl.add(button(tr("help.open"), lambda: self.app.show_guide()))      # the narrow layout has no sidebar
        self.links = [fl.add(button(text, lambda u=url: self.open_url(u), tip=url)) for text, url in (
            (tr("settings.project"), PROJECT_URL), (tr("settings.support"), SUPPORT_URL))]
        self.licence = fl.add(button(tr("settings.show_licence"), lambda: self._show(
            tr("settings.show_licence"), self._file("LICENSE"))))
        self.notices = fl.add(button(tr("settings.third_party"), lambda: self._show(tr("settings.third_party"), licence_texts())))
        v.addWidget(fl)
        v.addWidget(label(tr("settings.links_note"), "small", wrap=True))
        self.v.addWidget(f)
        self.app.bus.changed.connect(self.refresh)

    @staticmethod
    def open_url(url):
        """The only place that leaves the program, and only ever from a click."""
        QDesktopServices.openUrl(QUrl(url))

    @staticmethod
    def _file(name):
        try:
            with open(P.resource(name), encoding="utf-8") as f:
                return f.read()
        except OSError as e:
            return C.error_text(e)

    def _show(self, title, text):
        d = TextDialog(self.window(), title, text)
        d.exec()
        d.deleteLater()

    def _pick_rar(self):
        p = QFileDialog.getOpenFileName(self.window(), tr("settings.pick_rar_title"), "", "Rar.exe (Rar.exe)")[0]
        if p:
            self._set_rar(os.path.normpath(p))

    def _set_rar(self, path):
        self.app.set_rar(path)
        self.refresh()

    def update_info(self):
        t = self.app.tools
        self.rar.setText(t.note if t.rar else join([t.note, tr("settings.get_winrar", version="%d.%d" % R.MIN_VERSION)]))
        paint_level(self.rar, "ok" if t.rar else "warn")
        b = self.app.store.base
        self.base.set_text(b or tr("settings.no_storage"))
        n = len(self.app.book)
        self.pw.setText(tr("password.remembered", count=n) if n else tr("password.none"))
        self.lang.setEnabled(not self.app.runner.busy)

    def start_text(self):
        return ""

    def ready(self):
        return False, ""


PAGES = (SyncPage, CheckPage, RepairPage, SplitPage, RestorePage, RescuePage, SettingsPage)
assert set_kind and manifest_text and GiB
