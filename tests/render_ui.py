# SPDX-License-Identifier: GPL-3.0-or-later
"""Offscreen rendering: one screenshot and layout check per important state.
One size and language at a time: python tests\\render_ui.py <size name> <output folder> [language]

Nothing appears on screen. All data is fake; the block map uses a 6 TB scale (about 179,000 blocks).
"""
import os
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from qt_testing.render import RenderSession, pump          # noqa: E402

sys.dont_write_bytecode = True
LANG = sys.argv[3] if len(sys.argv) > 3 else "en"


def make_app():
    from ui import look
    app = look.create_app()
    look.set_language(LANG)
    return app


SES = RenderSession.from_argv(sys.argv, app_factory=make_app)
from PySide6.QtCore import QPointF, Qt, QTimer                  # noqa: E402
from PySide6.QtGui import QMouseEvent                           # noqa: E402

from engine import common as C                                  # noqa: E402
from engine import manifest as M                                # noqa: E402
from engine import paths                                        # noqa: E402
from engine import rar as R                                     # noqa: E402
from i18n import join, tr                                       # noqa: E402
from qtkit.overlay import close_all_overlays, top_dialog       # noqa: E402
from ui import pages as UP                                      # noqa: E402
from ui.window import create_window                             # noqa: E402

D = os.path.join(ROOT, "test_tmp", "render_%s_%s_%d" % (LANG, SES.target.name.split("@")[0], os.getpid()))
shutil.rmtree(D, ignore_errors=True)
SIZE = 6_000_000_000_000
N = (SIZE + C.BLOCK - 1) // C.BLOCK


def fake_manifest(seed):
    """A 6 TB manifest: the hashes are fake, for display only."""
    part = M.PART_DEFAULT
    n = (SIZE + part - 1) // part
    h = lambda k: bytes([seed, k % 251]) * 16
    parts = [(i * part, min(part, SIZE - i * part), h(i if i not in (0, 128, n - 1) else i + seed).hex(), (b"%02d" % (i % 90) * 8).hex())
             for i in range(n)]
    return M.Manifest(SIZE, part, bytes([seed * 16 + 5, 0x7C, 0x1E, 0x93]).hex() + "00" * 28, "ab" * 16, parts, [h(i) for i in range(N)])


def sparse(name):
    """An empty file that looks like 6 TB (sparse, takes no space)."""
    from engine import winfile
    p = os.path.join(D, name)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    f = winfile.create_new(p)
    winfile.set_sparse(f)
    f.set_size(SIZE)
    f.close()
    return p


os.makedirs(D)
store = paths.Store(D)
man, old = fake_manifest(3), fake_manifest(9)
old.save(store.manifest_dir)
mpath = man.save(store.manifest_dir)
LONG = "a test path in a deeply nested folder with a very very long name 很長的路徑_ABCDEFGHIJKLMNOPQRSTUVWXYZ_0123456789"
src = sparse("disk.img")
copies = [sparse(os.path.join("backup%d" % i, "disk_copy_%d.img" % i)) for i in range(1, 4)] + \
    [sparse(os.path.join(LONG, "copy_4_" + LONG[:40] + ".img"))]

w = create_window(store)
SES.show(w)
P = w.pages
TARGET = [tr("name.target_on", number=i, drive=C.drive_tag(D)) for i in range(1, 7)]


def ranges(*nums):
    return C.ranges_text(list(nums))


def settle():
    pump()
    for p in P.values():
        p._refresh_now()
    pump()


def shot(name, **k):
    settle()
    SES.shot(w, name, **k)


class Fake(C.Job):
    """A job that never runs; it only provides the fields the UI reads."""

    def __init__(self, kind, tracks, man_=man):
        super().__init__()
        self.KIND, self.man, self.tracks = kind, man_, tracks
        self.locked_parts, self.remaining, self.result = [], [], None

    def _report_body(self):
        return [tr("report.manifest", version=man.version, created=man.created_text(), bytes=C.commas(SIZE))] + \
               ["[%s] %s" % (t, tr("report.compared", bytes=C.commas(SIZE), changed="262,144", count=3)) for t in TARGET]


def track(name, path, role, upto, special=(), verified=0.0, text="", level="dim"):
    t = C.Track(name, path, role, N)
    t.states[:upto] = bytes([C.OK]) * upto
    for i, s in special:
        t.states[i] = s
    t.verified = verified
    t.say(text, level)
    return t


def run_fake(page, job, done):
    w.runner.job, w.runner.page = job, page
    page.begin(job)
    job.done, job.total = done, SIZE
    left = tr("bar.remaining", time=tr("time.hours", hours=4, minutes="07"))
    w.runner.stats = lambda: join(["212 MB/s", left] + ([tr("bar.slowest", name=job.slowest)] if job.slowest else []), "gap")
    page.tick(job)
    w.bar.refresh()
    w.bar.tick(job)


def end_fake(page, job, text, level):
    job.started = job.ended = 1766491200
    job.conclude(text, level)
    w.runner.job = None
    page.end(job, "")
    w.bar.refresh()
    pump(120)
    assert not w.bar.text.is_elided(), w.bar.text.text()        # a verdict is never cut inside a sentence


def dialog(name, fn):
    """Open a dialog that waits for a click, take a screenshot, then press Back."""
    seen = []

    def later():
        d = top_dialog(w)
        SES.shot(w, name)
        for b in (getattr(d, "ok_button", None), getattr(d, "cancel_button", None)):       # always reachable
            if b is not None:
                r = b.rect().translated(b.mapTo(w, b.rect().topLeft()))
                assert b.isVisible() and w.rect().contains(r) and b.width() >= b.sizeHint().width() - 1, (name, b.text(), r)
        seen.append(d)
        d.reject()
    QTimer.singleShot(350, later)
    fn()
    assert seen, name


# 1. sync
shot("01_sync_first_start")
P["sync"]._drop(None, [src] + copies)
settle()
shot("02_sync_compare_only")
P["sync"].dry.setChecked(False)
shot("02b_sync_will_write")
dialog("03_sync_confirm", lambda: P["sync"].make())
half = int(N * 0.43)
job = Fake("sync", [track(tr("name.source"), src, "read", half + 40, text=tr("sync.track.read", size="2.58 TB"), level="ok")] + [
    track(TARGET[i - 1], p, "write", half - 90 * i, [(1200 * i, C.FIXED), (30000 + i, C.FIXED), (0, C.FIXED)],
          text=join([tr("state.running"), tr("sync.track.different", size="262 KB", count=3)] +
                    ([tr("sync.track.behind", size="3.02 GB")] if i == len(copies) else []), "gap")) for i, p in enumerate(copies, 1)])
job.phase, job.slowest = "updating", TARGET[3]
job.outs, job.source, job.targets, job.dry_run, job.manifest_path = [], src, copies, False, mpath
run_fake(P["sync"], job, int(SIZE * 0.427))
shot("04_sync_running")
w.go("check")
shot("05_other_page_while_running")
w.go("sync")
for i, t in enumerate(job.tracks):
    t.states[:] = bytes([C.OK]) * N
    t.states[1200 * i] = C.FIXED if i else C.OK
    t.verified = 1.0 if i else 0
    t.say(join([tr("state.done"), tr("sync.track.different", size="262 KB", count=3), tr("sync.track.same_hashes")], "gap") if i
          else tr("sync.track.source_done"), "ok")
P["sync"].tick(job)
end_fake(P["sync"], job, tr("sync.done_full", count=4), "ok")
shot("06_sync_done")


class Out:
    def __init__(self, i, changed):
        self.label, self.changed_bytes, self.changed = TARGET[i], changed, [0] * (3 if changed else 0)
        self.extra = 0 if i else 3584
        self.different = bool(changed or self.extra)


job.dry_run, job.outs = True, [Out(0, 262144), Out(1, 0), Out(2, 7 * C.BLOCK), Out(3, 5 * 10 ** 9)]
job._success = True
end_fake(P["sync"], job, tr("sync.compare_different"), "warn")
shot("06b_sync_differences")

# 2. check: only one bad block out of 150,000
w.go("check")
P["check"].files.set_paths(copies[:3])
settle()
shot("07_check_ready")
from engine.check import CheckJob, CheckResult                  # noqa: E402
cj = CheckJob(man, copies[:3])
for t, bad in zip(cj.tracks, ([], [98765], [5, 6, 7, 120000])):
    t.states[:] = bytes([C.OK]) * N
    for i in bad:
        t.states[i] = C.BAD
    t.verified = 0
    t.say(tr("check.sum.damaged", count=len(bad)) if bad else tr("check.sum.intact"), "bad" if bad else "ok")
cj.items = []
for k, (p, t) in enumerate(zip(copies[:3], cj.tracks), 1):
    x = cj._One(cj, k, p, t)
    x.result = CheckResult(man, SIZE, t.states)
    x.result.path, x.result.stamp = p, C.file_stamp(p)
    if C.BAD not in t.states:
        x.result.blake3, x.result.md5 = man.blake3, man.md5
    cj.items.append(x)
FOUND = join([tr("check.finished"), tr("check.n_intact", count=1), tr("check.n_damaged", count=2)])
run_fake(P["check"], cj, SIZE - 1)
shot("08_check_found_damage")
end_fake(P["check"], cj, FOUND, "bad")
shot("09_check_result")
cj.items[1].result.states = bytearray(cj.items[1].result.states)
cj.items[1].result.states[0], cj.items[1].result.states[-1] = C.UNREADABLE, C.BAD
cj.items[2].result.states = bytearray(cj.items[2].result.states)
cj.items[2].result.states[0], cj.items[2].result.states[-1] = C.BAD, C.BAD
end_fake(P["check"], cj, FOUND, "bad")
shot("09b_check_maybe_other_version")
for x in cj.items:
    x.result.states = x.track.states
end_fake(P["check"], cj, FOUND, "bad")
settle()
m = P["check"].files.rows[1].map
P["check"].scroll.ensureWidgetVisible(m, 0, 60)
pump()
x = m.width() * 98765 / N
ev = QMouseEvent(QMouseEvent.MouseMove, QPointF(x, 12), m.mapToGlobal(QPointF(x, 12)), Qt.NoButton, Qt.NoButton, Qt.NoModifier)
m.mouseMoveEvent(ev)
assert tr("block.one", block="098765") in m._tip.text() and tr("map.bad") in m._tip.text(), m._tip.text()
pump()
SES.shot(w, "10_check_hover", ignore=[m._tip])
m.leaveEvent(None)

# 3. repair
w.go_repair(cj.items[2].result, copies[:2])
settle()
shot("11_repair_ready")
dialog("11b_repair_confirm", lambda: P["repair"].make())
w.go_repair(cj.items[2].result, [copies[3]])
dialog("11c_repair_confirm_long_path", lambda: UP.PathsDialog(
    w, tr("repair.start"), join([tr("repair.confirm.effect"), tr("repair.confirm.maybe_changed")], "para"),
    [("Write", tr("box.repair_write"), [copies[3]]), ("Read", tr("box.good_source_read"), [copies[0], copies[3]])],
    tr("repair.start")).exec())
w.go_repair(cj.items[2].result, copies[:2])
version = tr("repair.ask.version", version=man.version, created=man.created_text())
dialog("12_repair_other_version", lambda: w.answer(
    "danger", tr("repair.ask.other_title"), join([tr("doubt.other"), version], "para")))
dialog("12b_repair_unsure_version", lambda: w.answer(
    "danger", tr("repair.ask.unsure_title"), join([tr("doubt.unsure"), version], "para")))
LEFT = tr("repair.incomplete", count=1)
rj = Fake("repair", [track(tr("name.repair_target"), copies[2], "write", N,
                           [(5, C.FIXED), (6, C.FIXED), (7, C.FIXED), (120000, C.BAD)], text=LEFT, level="warn")])
rj.phase, rj.target, rj.remaining, rj.result = "repairing", copies[2], [120000], cj.items[2].result
piece = tr("name.piece", piece="003")
rj.say(tr("repair.using_last_check"))
rj.say(tr("fill.recovery_try", piece=piece))
rj.say(tr("repair.download", pieces=ranges(198)))
run_fake(P["repair"], rj, int(SIZE * 0.75))
shot("13_repair_running")
end_fake(P["repair"], rj, LEFT, "warn")
shot("14_repair_pieces_needed")

# 4. split
w.go("split")
s = P["split"]
real_tools = w.tools
w.tools = R.RarTools(search=False)
shot("15_split_first_start_no_winrar")
fake_tools = R.RarTools(search=False)                           # looks as if WinRAR were installed, on every computer
fake_tools.rar = fake_tools.unrar = "Rar.exe"
fake_tools.note = tr("rar.found", version="7.23")
w.tools = fake_tools
s.copy.set_path(copies[0])
s.out.set_path(D)
s.name.setText("my_backup")
s.range.setText("1-50, 60, 100-120")
s.fmt.set_value("rar", True)
other = [p for p in store.manifests() if p != mpath][0]
s.compare_with(other)
shot("16_split_rar_compared")
s.pw.fields[0].setText("abc123")
s.pw.fields[1].setText("abc124")
s.pw.take()
s.scroll.ensureWidgetVisible(s.pw)
shot("17_split_password_mismatch")
s.fmt.set_value("raw", True)
s.range.setText("1-3")
with open(os.path.join(D, "my_backup.002"), "wb") as h:
    h.write(b"x")
shot("17b_split_raw_some_done")
assert w.bar.text.full_text() == tr("split.ready.some_done"), w.bar.text.full_text()
os.remove(os.path.join(D, "my_backup.002"))
s.range.setText("1-50, 60, 100-120")
settle()
s._compare_menu()
pump(200)
SES.shot(w, "18_split_manifest_menu")
close_all_overlays(w)
pump(200)
dialog("18b_split_unknown_partial", lambda: w.answer("danger", tr("split.ask.partial_title"), join(
    [tr("split.ask.partial", piece="002"), tr("split.ask.partial_effect"), tr("split.ask.partial_yours")], "para")))

# 4b. the user guide: at the top, at a table, at the pictures and at the code
g = w.show_guide()
g.resize(min(900, w.width()), w.height())
pump()
here = list(g.view.headings)
for k, at in enumerate((0, 1, 7, 19)):
    g.view.go_to(here[at]) if at else g.view.verticalScrollBar().setValue(0)
    pump()
    SES.shot(g, "18c_guide_%d" % (k + 1))
assert g.problems() == [], g.problems()
g.close()

# 5. restore, recovery kit, settings
w.go("restore")
P["restore"].src.set_paths([D])
P["restore"].out.set_path(os.path.join(D, "restored.img"))
shot("19_restore")
from engine.restore import SpotCheckJob, partial_path            # noqa: E402
rp, new = P["restore"], os.path.join(D, "restored.img")
with open(partial_path(new), "wb") as h:
    h.write(b"my file")
shot("19b_restore_unknown_partial")
for name, why in (("19c_restore_ask_take_over", "restore.partial_no_progress"), ("19c2_restore_ask_after_sampling", "restore.partial_all_wrong")):
    dialog(name, lambda: w.answer("danger", tr("restore.ask.partial_title"), join(
        [join([tr("restore.ask.partial", bytes=C.commas(SIZE), modified="2026-01-02 12:00"), tr(why)]),
         tr("restore.ask.partial_effect", bytes=C.commas(SIZE)), tr("restore.ask.partial_yours")], "para")))
os.remove(partial_path(new))
bj = Fake("restore", [track(tr("name.restored"), new, "new", 60 * 608, [(i, C.FIXED) for i in range(40 * 608, 60 * 608)])])
bj.phase = "confirming_batch"
run_fake(rp, bj, int(SIZE * 0.6))
shot("19d_restore_confirming")
bj.tracks[0].states[40 * 608:60 * 608] = bytes([C.OK]) * (20 * 608)
bj.tracks[0].states[41 * 608 + 5] = C.BAD
bj.tracks[0].say(tr("restore.track.progress", done="36,479", total="178,814"), "bad")
rp.tick(bj)
bj.brief = tr("restore.brief_bad")
end_fake(rp, bj, join([
    tr("restore.written_wrong", pieces=ranges(42)),
    tr("restore.batch", done="36,479", total="178,814", pieces=ranges(42, *range(61, 296))),
    tr("restore.several_files", pieces=ranges(50)),
    join([tr("restore.deletable", pieces=ranges(*range(1, 42), *range(43, 50), *range(51, 61))), tr("restore.keep_others")])],
    "line"), "bad")
shot("19e_restore_batch_result")
# "keep everything" must be readable here at any size, in any language
assert w.bar.text.full_text() == bj.brief and not w.bar.text.is_elided(), (bj.brief, w.bar.text.text())
rp.mode.set_value("spot", True)
shot("20_restore_spot_check")
sj = SpotCheckJob(man, [D], w.book, w.tools)
sj.rows = [(tr("name.piece", piece="001"), tr("spot.intact_rar"), "ok"),
           (tr("name.piece", piece="002"), tr("spot.wrong_length", want="20,401,094,656", now="20,401,094,655"), "bad"),
           (tr("name.piece", piece="003"), tr("spot.unreadable"), "bad"),
           (tr("name.piece", piece="004"), tr("spot.wrong_password"), "warn")]
run_fake(rp, sj, 0)
end_fake(rp, sj, join([tr("spot.some_bad", count=3), tr("spot.others", count=2)]), "bad")
shot("20b_restore_spot_check_result")
end_fake(rp, sj, tr("rar.two_ways", count=2, version="7.23"), "bad")
shot("20c_restore_no_winrar")
w.go("rescue")
w.note_copies(copies)
shot("21_recovery_kit")
w.go("gear")
shot("22_settings")
P["gear"].scroll.verticalScrollBar().setValue(99999)
shot("22b_settings_end")
w.tools = real_tools
UP.TextDialog(w, "x", "y").deleteLater()


def licence():
    UP.TextDialog(w, tr("settings.show_licence"), P["gear"]._file("LICENSE")).exec()


dialog("22c_licence", licence)
w.runner.job = None
w.language_menu(w.lang if w.lang.isVisible() else w.lang_top)
pump(200)
SES.shot(w, "22d_language_menu")
close_all_overlays(w)
pump(200)
dialog("22e_close_while_running", lambda: UP.ConfirmDialog(
    w, tr("close.title"), join([tr("close.ask"), tr("close.safe")], "para"), tr("close.stop"), tr("close.keep"), True).exec())

# 6. long log
w.go("check")
P["check"].result.log.write("\n".join(
    tr("check.line.differs", blocks=tr("block.one", block="%06d" % i), offset=C.commas(i * C.BLOCK), piece="%03d" % (i // 608 + 1))
    for i in range(0, 60000, 200)))
pump(300)
shot("23_check_long_log")
shutil.rmtree(D, ignore_errors=True)
SES.finish()
