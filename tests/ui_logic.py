# SPDX-License-Identifier: GPL-3.0-or-later
"""UI logic (offscreen, no visual check): run by test_ui.py in a separate process. Usage: ui_logic.py [LANGUAGE]"""
import faulthandler
import functools
import os
import shutil
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.dirname(os.path.abspath(__file__))]
from limits import patient                                        # noqa: E402
from qt_testing.offscreen import answer_dialog, use_offscreen     # noqa: E402

use_offscreen()
faulthandler.dump_traceback_later(patient(100), exit=True)       # time limit; shows where it is stuck
answer_dialog = functools.partial(answer_dialog, timeout_s=patient(10))
from PySide6.QtCore import QEvent, QMimeData, QPoint, QPointF, Qt, QUrl   # noqa: E402
from PySide6.QtGui import QDragEnterEvent, QDropEvent                                  # noqa: E402

import i18n                                                            # noqa: E402
from engine import common as C                                        # noqa: E402
from engine import paths                                               # noqa: E402
from engine import rar as R                                            # noqa: E402
from i18n import tr                                                    # noqa: E402
from qtkit.overlay import top_dialog                                   # noqa: E402
from ui import blockmap, look                                          # noqa: E402

app = look.create_app()
LANG = look.set_language(sys.argv[1] if len(sys.argv) > 1 else "en")
from ui import window as W                                             # noqa: E402
from ui.runner import Runner                                           # noqa: E402
from ui.window import create_window                                    # noqa: E402

D = os.path.join(ROOT, "test_tmp", "ui_logic_" + LANG)
shutil.rmtree(D, ignore_errors=True)
os.makedirs(D)


def spin(until, limit=20):
    end = time.time() + patient(limit)
    while not until():
        app.processEvents()
        time.sleep(0.003)
        assert time.time() < end, "waited too long"


def f(name, data):
    with open(os.path.join(D, name), "wb") as h:
        h.write(data)
    return os.path.join(D, name)


# 1. block map: one bad block in 150,000 stays visible at any width, and hovering nearby describes that block
N = 150000
m = blockmap.BlockMap()
m.setup(N * C.BLOCK, 608 * C.BLOCK)
for width in (300, 777, 1200):
    for bad in (0, 1, 77777, N - 1):
        m.resize(width, m.height())
        s = bytearray([C.OK]) * N
        s[bad] = C.BAD
        m.show_states(s)
        img = m.grab().toImage()
        y = blockmap.TOP + blockmap.BAND // 2
        red = [x for x in range(img.width()) if img.pixelColor(x, y).name() == look.RED.lower()]
        assert 3 <= len(red) <= 5 and red[-1] - red[0] == len(red) - 1, (width, bad, red)
        assert tr("block.one", block="%06d" % bad) in m.describe(sum(red) / len(red)), (width, bad)
        assert tr("map.piece", piece="%03d" % (bad // 608 + 1)) in m.describe(red[1])
assert m.describe(5).count("\n") == 2

# 2. the start button follows the inputs; duplicates, size mismatches and missing files are blocked and explained
w = create_window(paths.Store(D))
w.show()
app.processEvents()
P, sync = w.pages, w.pages["sync"]
a, b, small = f("a.bin", b"a" * 200000), f("b.bin", b"b" * 200000), f("small.bin", b"x" * 5)


def refresh(p):
    p._refresh_now()
    app.processEvents()


refresh(sync)
assert sync.dry.isChecked(), "Compare only must be on at every start"
sync.dry.setChecked(False)
assert not w.bar.go.isEnabled() and w.bar.text.full_text() == tr("sync.ready.no_source")
sync.src.set_path(a)
refresh(sync)
assert w.bar.go.isEnabled() and w.bar.go.text() == tr("sync.start_manifest")
one, two = tr("name.source"), tr("name.target", number=1)
for bad, word in ((a, tr("row.duplicate_of", name=two, other=one)), (small, tr("row.other_size_than_source")),
                  (small, tr("sync.size_differs")), (os.path.join(D, "none"), tr("row.not_found", name=two))):
    sync.dst.set_paths([bad])
    refresh(sync)
    assert not w.bar.go.isEnabled() and word in w.bar.text.full_text() + sync.dst.rows[0].info.text(), (bad, w.bar.text.full_text())
sync.dst.set_paths([b])
refresh(sync)
assert w.bar.go.text() == tr("sync.start") and sync.wbox.objectName() == "boxWrite"
assert sync.wtitle.text() == tr("box.target_write") and tr("row.same_size_as_source") in sync.dst.rows[0].info.text()
sync.dry.setChecked(True)
refresh(sync)
assert w.bar.go.text() == tr("sync.start_compare") and sync.wbox.objectName() == "boxRead"
assert sync.wtitle.text() == tr("box.target_compare")
sync.dry.setChecked(False)
refresh(sync)

st = sync.limit                                             # number field: clamps to range, empty keeps value, typing counts
st.setValue(99999)
assert st.value() == 10000 and st.edit.text() == "10000"
st.edit.setText("")
assert st.value() == 10000
st.edit.setText("7")
assert st.value() == 7 and w.store.settings["max_change_gib"] == 7

# 3. the confirmation before sync lists full paths; Back does nothing
seen = []


def look_then_reject(d):
    from qtkit.widgets import WrapText
    seen.extend(x.text() for x in d.findChildren(WrapText))
    d.reject()


r = answer_dialog(w, look_then_reject)
w.start()
assert r.answered and seen == [a, b] and not w.runner.busy
with open(b, "rb") as h:
    assert h.read() == b"b" * 200000

# 3b. compare only: the result says how much differs per target, and one button switches to writing
sync.dry.setChecked(True)
refresh(sync)
r = answer_dialog(w, "reject")
w.start()
spin(lambda: not w.runner.busy)
r.timer.stop()
text = sync.result.head.text()
assert not r.answered, "comparing writes nothing, so nothing is asked"
assert text.splitlines()[0] == tr("sync.compare_different") and len(text.splitlines()) == 2, text
assert C.human(200000) in text.splitlines()[1], text
with open(b, "rb") as h:
    assert h.read() == b"b" * 200000
go = [x.widget() for x in map(sync.result.actions.flow.itemAt, range(sync.result.actions.flow.count()))]
assert [x.text() for x in go] == [tr("sync.write_now")]
go[0].click()
refresh(sync)
assert not sync.dry.isChecked() and w.bar.go.text() == tr("sync.start") and not w.runner.busy

# 4. drag and drop: three files at once; the first is the source, the rest are targets
mime = QMimeData()
mime.setUrls([QUrl.fromLocalFile(p) for p in (b, a, small)])
sync.src.edit.dropEvent(QDropEvent(QPointF(3, 3), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier, QEvent.Drop))
assert sync.src.path() == b and sync.dst.paths() == [a, small]
mime.setUrls([QUrl.fromLocalFile(a)])                         # dropping on the row title or blank space also counts
enter = QDragEnterEvent(QPoint(3, 3), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
app.sendEvent(sync.src, enter)                                 # Qt needs a drag-enter first to know where the drop goes
assert enter.isAccepted()
app.sendEvent(sync.src, QDropEvent(QPointF(3, 3), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier, QEvent.Drop))
assert sync.src.path() == a

# 5. create manifest -> applied automatically; check -> bad block found -> carried to the repair page
sync.src.set_path(a)
sync.dst.set_paths([])
refresh(sync)
w.start()
assert w.runner.busy and sync.src.edit.isReadOnly() and not w.bar.stop.isHidden()
assert not (w.lang.isEnabled() or w.lang_top.isEnabled() or P["gear"].lang.isEnabled()), "no language change while running"
assert w.switch_language("en" if LANG != "en" else "ja") is None and i18n.language() == LANG
w.go("check")                                               # pages can be switched while busy, but no second job can start
assert w.bar.go.isHidden() and not w.bar.back.isHidden()
w.start()
spin(lambda: not w.runner.busy)
assert w.lang.isEnabled() and w.lang_top.isEnabled() and P["gear"].lang.isEnabled()
assert w.model.man and w.model.man.size == 200000 and not sync.src.edit.isReadOnly()
assert w.model.man.version in P["check"].card.info.text()

# 6. engine questions are passed to the main thread; the default button is Back; Back = False
got = []
assert Runner


class Ask(C.Job):
    KIND = "job"

    def _work(self):
        got.append(self.ask("danger", "Title", "Text"))
        got.append(threading.current_thread() is threading.main_thread())


focus = []
r = answer_dialog(w, lambda d: (focus.append(d.cancel_button.isDefault() and d.cancel_button.text()), d.reject()))
w.runner.start(Ask(), P["rescue"])
spin(lambda: not w.runner.busy)
assert got == [False, False] and focus == [tr("button.back")], (got, focus)
r = answer_dialog(w, "accept")
got.clear()
w.runner.start(Ask(), P["rescue"])
spin(lambda: not w.runner.busy)
assert got[0] is True

# 7. password: split asks twice; rule violations are explained; fields empty once accepted; clearing syncs all pages
pw = P["split"].pw
for x, y, ok in (("abc", "abd", False), ("密碼測試", "密碼測試", False), ("q w", "q w", False), ("Good#1%~", "Good#1%~", True)):
    pw.fields[0].setText(x)
    pw.fields[1].setText(y)
    assert pw.take() is ok, x
    assert x not in pw.note.text()
assert len(w.book) == 1 and not pw.fields[0].text() and tr("password.remembered", count=1) in P["restore"].pw.note.text()
P["restore"].pw._clear()
assert not len(w.book) and tr("password.not_entered") in pw.note.text()

# 7b. clearing the password also empties unsubmitted fields on every page; the button works with only typed text
cards = [P[k].pw for k in ("repair", "split", "restore")]
gear = P["gear"]
for who in [gear.wipe] + [c.wipe for c in cards]:
    for c in cards:
        for e in c.fields:
            e.setText("typed-only")
    app.processEvents()
    assert who.isEnabled(), "typed but not submitted: clearing must be possible"
    who.click()
    app.processEvents()
    assert [e.text() for c in cards for e in c.fields] == [""] * 4, "text is left in a field after clearing"
    assert not len(w.book)

# 8. split page: file name preview and error text, range errors
s = P["split"]
assert s.fmt.value() == "raw", "direct split is the default"
s.name.setText("大檔備份")
refresh(s)
assert s.preview.text() == "大檔備份.001"                   # only one part
assert s.note.text() == i18n.join([tr("split.raw_note"), tr("split.raw_note_read"), tr("split.raw_join")]) and s.pw.isHidden()
s.name.setText("a/b")
refresh(s)
assert s.preview.text() == tr("piece_name.characters", characters=s.name_error.params["characters"])
s.name.setText("大檔備份")
s.out.set_path(D)
s.range.setText("1-9")
refresh(s)
assert s.space.text() == tr("range.out_of_bounds", text="1-9", last=1)
s.range.setText("")
refresh(s)
assert "1" in s.space.text() and s.all_new

# 8a. without WinRAR, encrypted RAR is visible but cannot be chosen, and the reason is shown; with it, it can
real_tools = w.tools
w.tools = R.RarTools(search=False)
refresh(s)
rar_button = s.fmt.button_for("rar")
assert rar_button.isVisibleTo(s) and not rar_button.isEnabled() and s.no_rar.isVisibleTo(s)
assert s.no_rar.text() == tr("split.rar_unavailable", version="7.23", reason=tr("rar.not_found")), s.no_rar.text()
w.tools = real_tools
refresh(s)
assert rar_button.isEnabled() == bool(real_tools.rar) == s.no_rar.isHidden()

# 8b. say every piece is read back from disk and verified only when all are new; say so when some will be skipped
from engine import split as S                                          # noqa: E402
ALL_NEW, MIXED = tr("split.ready.all_new", count=1), tr("split.ready.some_done")
s.fmt.set_value(S.RAW, True)
s.copy.set_path(a)
refresh(s)
assert s.ready() == (True, ALL_NEW), s.ready()
assert S.SplitJob(w.model.man, a, D, "大檔備份", S.RAW, [1], w.book, w.tools, None).run()
refresh(s)
assert s.ready() == (True, MIXED), s.ready()
os.remove(os.path.join(D, "大檔備份.split.json"))         # unverified same-named file: not "all new"
refresh(s)
assert s.ready() == (True, MIXED), s.ready()
for n in ("大檔備份.001", "大檔備份.md5"):
    os.remove(os.path.join(D, n))
refresh(s)
assert s.ready() == (True, ALL_NEW), s.ready()

# 9. restore: never overwrite an existing file
r9 = P["restore"]
r9.src.set_paths([D])
r9.out.set_path(a)
refresh(r9)
assert r9.ready() == (False, tr("restore.exists"))

# 9b. when the destination has a .partial, the UI and the engine use the same judgement
import json                                                            # noqa: E402
from engine.restore import partial_path, progress_path                 # noqa: E402
out9, man9 = os.path.join(D, "還原的檔案"), w.model.man
START9, RESUME9, UNKNOWN9 = tr("restore.start"), tr("restore.row.resume"), tr("restore.row.unknown_partial")


def state9(size, blake3):
    for p in (partial_path(out9), progress_path(out9)):
        if os.path.exists(p):
            os.remove(p)
    if size is not None:
        f("還原的檔案.partial", b"z" * size)
    if blake3:
        f(os.path.basename(progress_path(out9)), json.dumps({"blake3": blake3, "blocks": 1, "done": "00", "checked": "00"}).encode())
    r9.out.set_path(out9)
    refresh(r9)
    return r9.ready()[0], r9.start_text(), r9.out.info.text()


assert state9(None, None)[:2] == (True, START9)
ok9, go9, text9 = state9(man9.size, man9.blake3)
assert (ok9, go9) == (True, tr("button.continue")) and RESUME9 in text9, text9
for size9, hash9 in ((man9.size, None), (77, man9.blake3)):
    ok9, go9, text9 = state9(size9, hash9)
    assert (ok9, go9) == (True, START9) and UNKNOWN9 in text9 and RESUME9 not in text9, text9
ok9, go9, text9 = state9(man9.size, "0" * 64)
assert not ok9 and tr("restore.row.other_version") in text9, text9
assert state9(None, "0" * 64)[:2] == (True, START9)
state9(None, None)
r9.out.set_path("")
refresh(r9)

# 9c. an intact check result is not used to skip the check
from engine.check import CheckResult                                   # noqa: E402
r10, res = P["repair"], CheckResult(man9, man9.size, bytearray([C.OK]))
res.path, res.stamp, res.blake3, res.md5 = a, C.file_stamp(a), man9.blake3, man9.md5
r10.fill(res, [b])
refresh(r10)
assert res.intact and tr("repair.ready.check_first") in r10.ready()[1], r10.ready()

# 9c1. the confirmation before a repair shows both times, and always says that differences may be new content: the
# modification time proves nothing
import datetime                                                        # noqa: E402
made = datetime.datetime.fromisoformat(man9.created).timestamp()
for shift in (-3600, 0, 3600):
    os.utime(a, (made + shift, made + shift))
    text = r10.confirm_text(man9, a)
    assert text.has("repair.confirm.effect") and text.has("repair.confirm.manifest_time") and text.has("repair.confirm.file_time")
    assert man9.created_text() in text and time.strftime("%Y-%m-%d %H:%M", time.localtime(made + shift)) in text, text
    assert text.has("repair.confirm.maybe_changed"), (shift, text)

# 9c2. the check result page warns about every doubtful file, using the same judgement as the engine
from engine.check import CheckJob                                      # noqa: E402
cj = CheckJob(man9, [a, b, small])
for k, state in enumerate((C.BAD, C.UNREADABLE, C.OK), 1):
    x = cj._One(cj, k, cj.paths[k - 1], cj.tracks[k - 1])
    x.result = CheckResult(man9, man9.size, bytearray([state]))
    x.result.path = cj.paths[k - 1]
    cj.items.append(x)
cj.conclusion = tr("check.finished")
P["check"].finish(cj)
assert P["check"].result.head.text().splitlines() == [
    tr("check.finished"), tr("report.row", name=tr("name.file", number=1), text=tr("doubt.other")),
    tr("report.row", name=tr("name.file", number=2), text=tr("doubt.unsure"))], P["check"].result.head.text()

# 9c3. blocks that can be read but differ: the page says that this may be new content and does not suggest repairing;
# blocks that only cannot be read: neither. The judgement does not depend on the modification time
from engine.check import CheckResult as CR                             # noqa: E402
from engine.manifest import Manifest                                   # noqa: E402
man3 = Manifest(3 * C.BLOCK, C.GiB, "0" * 64, "0" * 32, [(0, 3 * C.BLOCK, "0" * 64, "0" * 32)], [bytes(32)] * 3)
NOTE = tr("check.maybe_changed")


def check_page(*states):
    cj = CheckJob(man3, [a, b][:len(states)])
    for k, s in enumerate(states, 1):
        x = cj._One(cj, k, cj.paths[k - 1], cj.tracks[k - 1])
        x.result = CR(man3, man3.size, bytearray(s))
        x.result.path = cj.paths[k - 1]
        cj.items.append(x)
    cj.conclusion = tr("check.finished")
    page = P["check"].result
    page.begin("")
    page.end(cj.conclusion, "bad", cj.report())
    P["check"].finish(cj)
    flow = page.actions.flow
    kinds = [flow.itemAt(i).widget().property("qtkitKind") for i in range(flow.count())]
    return page.head.text().splitlines(), kinds, cj.report()


OK3, BAD3, DEAD3 = ([C.OK, s, C.OK] for s in (C.OK, C.BAD, C.UNREADABLE))
head, kinds, report = check_page(BAD3)
assert head == [tr("check.finished"), NOTE] and NOTE in report and kinds != ["primary"] and len(kinds) == 1, (head, kinds)
head, kinds, report = check_page(DEAD3)
assert head == [tr("check.finished")] and NOTE not in report and kinds == ["primary"], (head, kinds)
head, kinds, report = check_page(BAD3, DEAD3)
assert head.count(NOTE) == 1 and kinds[0] != "primary" and kinds[1] == "primary", (head, kinds)

# 9c4. a file that is only too long can be repaired without a source; anything else still needs one
PATH9 = w.model.path
w.model.use(man3, "")
for result, ready, word in ((CR(man3, man3.size + 9, bytearray(OK3)), True, "repair.ready.only_shorten"),
                            (CR(man3, man3.size + 9, bytearray(BAD3)), False, "repair.ready.no_sources"),
                            (CR(man3, man3.size, bytearray(OK3)), False, "repair.ready.no_sources"),
                            (CR(man3, man3.size, bytearray(DEAD3)), False, "repair.ready.no_sources")):
    result.path = a
    r10.fill(result, [])
    refresh(r10)
    got = r10.ready()
    assert got[0] == ready and got[1].has(word), got
assert r10.ready()[1].has("check.sum.unreadable") and not r10.ready()[1].has("repair.ready.known")
w.model.use(man9, PATH9)
r10.fill(res, [b])
refresh(r10)

# 9c5. the button that turns "compare only" off appears only after a comparison that finished
from engine.sync import SyncJob                                        # noqa: E402


class Out:
    label, changed, extra = "T", [1], 0

    def __init__(self, changed_bytes, extra=0):
        self.changed_bytes, self.extra, self.different = changed_bytes, extra, bool(changed_bytes or extra)


for good, outs, shown, words in ((True, [Out(5)], True, ["sync.differs_by"]), (False, [Out(5)], False, ["sync.differs_by"]),
                                 (True, [Out(0)], False, []), (True, [Out(0, 7), Out(0)], True, ["sync.tail_extra", "sync.differs_not"])):
    sj = SyncJob(a, [b], D, dry_run=True)
    sj.outs, sj._success, sj.conclusion = outs, good, tr("sync.compare_different")
    sync.result.begin("")
    sync.result.end(sj.conclusion, "warn", "")
    sync.finish(sj)
    flow = sync.result.actions.flow
    assert [flow.itemAt(i).widget().text() for i in range(flow.count())] == ([tr("sync.write_now")] if shown else []), (good, shown)
    lines9 = sync.result.head.text().splitlines()
    assert len(lines9) == 1 + len(words), lines9
sync.result.hide()

# 9d. the bottom line elides the middle of long text, so "part 042 ... can be deleted" could make someone delete the
# wrong one. When saying which parts can be deleted, the bottom line may only hold a short sentence
LONG9 = i18n.join([tr("restore.written_wrong", pieces=C.ranges_text([42])), i18n.plain("long text " * 40),
                   tr("restore.deletable", pieces=C.ranges_text([1]))], "line")


class Batch(C.Job):
    KIND = "restore"
    locked_parts, remaining = [], [1]
    man, new_blocks = man9, []

    def __init__(self):
        super().__init__()
        self.tracks = [C.Track("", a, "new", 1)]

    def _work(self):
        self.conclude(LONG9, "bad")
        self.brief = tr("restore.brief_bad")


# "input changed" is sent 0.35 s after a path edit; wait for it first, or it clears the conclusion
spin(lambda: not any(r._wait.isActive() for r in r9.all_rows()))
w.go("restore")
w.runner.start(Batch(), r9)
spin(lambda: not w.runner.busy)
T9 = time.time() + 0.5
spin(lambda: time.time() > T9)
app.processEvents()
r9._refresh_now()
w.bar.refresh()
assert w.bar.text.verdict == tr("restore.brief_bad") and not w.bar.text.is_elided(), w.bar.text.full_text()
assert tr("restore.deletable", pieces=C.ranges_text([1])) in r9.result.head.text()

# 9d2. a verdict that does not fit at the bottom is never shown in part: the good news alone would mislead
line = W.StatusLine("")
mixed = i18n.join([tr("check.finished"), tr("check.n_intact", count=1), tr("check.n_damaged", count=2)])
for room, want in ((-8, tr("bar.see_result")), (8, mixed)):
    line.resize(line.fontMetrics().horizontalAdvance(mixed) + room, 20)
    line.set_verdict(mixed)
    assert line.full_text() == want, line.full_text()
line.resize(line.fontMetrics().horizontalAdvance(i18n.join(W.sentences(LONG9))) + 8, 20)
line.set_verdict(LONG9)
assert line.full_text() != tr("bar.see_result") and "\n" not in line.full_text()

# 9e. changing the language rebuilds the window at once: inputs, passwords, manifest, page and size move over
assert w.book.add("Keep#1") is not False
s.range.setText("1")
sync.dst.set_paths([b, small])
r9.src.set_paths([D])
sync.dry.setChecked(True)
P["rescue"].add_place(D)
w.go("split")
size9, other = w.size(), "ru" if LANG != "ru" else "en"
new = w.switch_language(other)
app.processEvents()
assert new is W.current and new.isVisible() and new.size() == size9 and new.page() is new.pages["split"]
assert i18n.language() == other and new.store.settings["lang"] == other
assert new.nav["split"].text() == i18n.tr_in(other, "page.split") and new.lang.text() == dict(i18n.LANGUAGES)[other]
Q = new.pages
assert (Q["sync"].src.path(), Q["sync"].dst.paths(), Q["sync"].dry.isChecked()) == (sync.src.path(), [b, small], True)
assert (Q["split"].name.text(), Q["split"].range.text(), Q["split"].out.path()) == ("大檔備份", "1", D)
assert Q["restore"].src.paths() == [D] and Q["rescue"].chosen() == P["rescue"].chosen()
assert len(new.book) == 1 and new.model.man.blake3 == man9.blake3 and new.model.path == w.model.path
w = new.switch_language(LANG)                               # and back
app.processEvents()
P, sync, s, r9 = w.pages, w.pages["sync"], w.pages["split"], w.pages["restore"]
assert i18n.language() == LANG and s.name.text() == "大檔備份"
shown = []
orig_menu, W.show_menu = W.show_menu, lambda anchor, items: shown.extend(t for t, _ in items)
for x in (w.lang, w.lang_top, P["gear"].lang):              # the languages are listed in their own script
    shown.clear()
    x.click()
    assert shown == [name for _, name in i18n.LANGUAGES], shown
W.show_menu = orig_menu

# 10. not writable beside the exe: ask for a location; usable without one; settings file holds no password
store = paths.Store(os.path.join(D, "不存在", "x"))
assert store.base is None and store.manifest_dir is None and store.manifests() == []
w2 = create_window(store)
w2.show()
r = answer_dialog(w2, "reject")
w2.after_show()
assert r.answered
w2.go("gear")
refresh(w2.pages["gear"])
assert w2.pages["gear"].base.text() == tr("settings.no_storage")

# 10b. links are opened by the browser, and only after a click
from ui import pages as UP                                             # noqa: E402
opened, real_services = [], UP.QDesktopServices


class NoBrowser:
    @staticmethod
    def openUrl(url):
        opened.append(url.toString())


UP.QDesktopServices = NoBrowser
g2 = UP.SettingsPage(w2)
assert opened == [] and len(g2.links) == 2
for x in g2.links:
    x.click()
UP.QDesktopServices = real_services
assert opened == ["https://github.com/fpdevsn/CopyMend", "https://ko-fi.com/fpdevsn"], opened
g2.deleteLater()

# 10c. the user guide: a window of its own, one only; right language, no broken links; websites open only through open_url
from ui import guide as G                                              # noqa: E402
assert w.guide is None
w.help.click()
g = w.guide
app.processEvents()
assert g.isVisible() and g.isWindow() and g.windowModality() == Qt.NonModal
assert g.name == ("guide.zh-TW.md" if LANG in ("zh-TW", "zh-CN") else "guide.en.md")
P["gear"].help.click()
assert w.guide is g
for name in G.FILES:                                        # the link at the top switches the language of the guide
    g.follow(QUrl(name))
    assert g.name == name
    for width in (360, 560, 900, 1500):
        g.resize(width, 700)
        app.processEvents()
        assert g.problems() == [], (name, width, g.problems()[:3])
        assert g.view.horizontalScrollBar().maximum() == 0, (name, width)
    assert len(g.view.images) == len(G.pictures()) == 2
    tops = []
    for h in g.view.headings:                               # every entry of the table of contents leads to its heading
        assert g.view.go_to(h)
        tops.append(g.view.verticalScrollBar().value())
    assert tops == sorted(tops) and len(set(tops)) > 10, tops
    text = g.view.toPlainText()
    for mark in ("**", "](", "```", "| ", "## "):
        assert mark not in text, (name, mark)
here = g.view.verticalScrollBar().value()
sites = []
g.open_url = sites.append
for bad9 in ("file:///x.exe", "engine.py", "../README.md", "#nowhere", "C:/x"):
    g.follow(QUrl(bad9))
assert sites == [] and g.name == name and g.view.verticalScrollBar().value() == here
g.follow(QUrl("https://example.org/a"))
assert sites == ["https://example.org/a"]
g.view.selectAll()
assert g.view.createMimeDataFromSelection().hasText()
real_folder, G.FOLDER = G.FOLDER, "no_such_folder"
g.show_file(G.ENGLISH)
assert g.view.toPlainText() == tr("help.missing") and g.problems()
G.FOLDER = real_folder
g.show_file(G.ENGLISH)
old_language = w.switch_language(other)                     # the guide moves over, and the old one is gone
assert w.guide is None and old_language.guide.isVisible()
w = old_language.switch_language(LANG)
P, g = w.pages, w.guide
assert g.isVisible()

# 11. closing the window while busy asks first; on agreement the job is cancelled and the window closes
block = threading.Event()


class Slow(C.Job):
    KIND = "job"

    def _work(self):
        while not self.cancelled:
            time.sleep(0.01)
        block.set()


w.runner.start(Slow(), P["rescue"])
g.close()
w.help.click()                                              # the guide can be opened while a job is running
assert w.guide is g and g.isVisible()
r = answer_dialog(w, "reject")
w.close()
assert r.answered and w.isVisible() and w.runner.busy and g.isVisible()
r = answer_dialog(w, "accept")
w.close()
spin(lambda: not w.isVisible())
assert w.guide is None and not g.isVisible()                # it never outlives the main window
assert block.is_set() and not w.runner.busy
with open(os.path.join(D, "settings.json"), encoding="utf-8") as h:
    text = h.read()
assert "bin" not in text and "Good" not in text and "Keep" not in text, text
assert json.loads(text)["lang"] == LANG
assert top_dialog(w) is None
shutil.rmtree(D, ignore_errors=True)
print("UI logic: all passed (%s)" % LANG, flush=True)
os._exit(0)
