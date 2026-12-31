# SPDX-License-Identifier: GPL-3.0-or-later
"""Draw the pictures in docs/images: Sync, Check and Repair in English, with made-up files and drives.

Usage: python tools/make_screenshots.py [OUTPUT_FOLDER]
No window appears, and no drive is touched: every question about a file or drive is answered from the table below, so the
pictures cannot show anything from the computer they were made on.
"""
import hashlib
import os
import shutil
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tests")]
sys.dont_write_bytecode = True
from qt_testing import render                               # noqa: E402

OUT = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "docs", "images"))
TEMP = os.path.join(ROOT, "test_tmp", "screenshots")
WIDTH, HEIGHT, SCALE = 1180, 700, 1.5
render.prepare_scale(SCALE)

import i18n                                                 # noqa: E402
from engine import common as C                              # noqa: E402
from engine import manifest as M                            # noqa: E402
from engine import paths                                    # noqa: E402
from engine.check import CheckJob, CheckResult              # noqa: E402
from i18n import join, tr                                   # noqa: E402
from qtkit.overlay import top_dialog                        # noqa: E402
from ui import look, parts                                  # noqa: E402

SIZE = 2_000_000_000_000
N = (SIZE + C.BLOCK - 1) // C.BLOCK
DRIVES = {"W": "Main", "X": "Backup A", "Y": "Backup B", "Z": "Backup C"}
FILES = ["%s:\\Images\\disk_image.vhd" % d for d in DRIVES]


def drive_tag(path):
    return "%s: %s" % (path[0], DRIVES[path[0]])


def lookup(row):
    row.length, row.exists = (SIZE, True) if row.path() in FILES else (None, False)


C.drive_tag, C.file_stamp = drive_tag, lambda path: (SIZE, 0)
time.localtime = time.gmtime                                # otherwise the times would show the time zone of this computer
M.Manifest.created_text = lambda self: "2026-01-10 20:15"
parts.FileRow.lookup = lookup


def manifest():
    part = M.PART_DEFAULT
    n = (SIZE + part - 1) // part
    pieces = [(i * part, min(part, SIZE - i * part), (bytes([3, i % 251]) * 16).hex(), (bytes([i % 90]) * 16).hex()) for i in range(n)]
    return M.Manifest(SIZE, part, "357c1e93" + hashlib.sha256(b"a").hexdigest()[8:], hashlib.md5(b"b").hexdigest(), pieces, [bytes([3, i % 251]) * 16 for i in range(N)])


class Fake(C.Job):
    """A job that never runs; it only provides the fields the window reads."""

    def __init__(self, kind, tracks):
        super().__init__()
        self.KIND, self.man, self.tracks = kind, man, tracks
        self.locked_parts, self.remaining, self.result = [], [], None

    def _report_body(self):
        return []


def track(name, path, role, upto, special=(), text="", level="dim"):
    t = C.Track(name, path, role, N)
    t.states[:upto] = bytes([C.OK]) * upto
    for i, state in special:
        t.states[i] = state
    t.say(text, level)
    return t


def settle():
    render.pump()
    for p in w.pages.values():
        p._refresh_now()
    render.pump()


def shot(name):
    settle()
    render.grab(w, os.path.join(OUT, name + ".png"))


shutil.rmtree(TEMP, ignore_errors=True)
os.makedirs(TEMP)
i18n.use("en")
app = look.create_app()
look.set_language("en")
from ui.window import create_window                         # noqa: E402

man = manifest()
w = create_window(paths.Store(TEMP))
render.show_offscreen(w, WIDTH, HEIGHT)
src, copies = FILES[0], FILES[1:]

# Sync, half finished
sync = w.pages["sync"]
sync.src.set_path(src)
sync.dst.set_paths(copies)
sync.dry.setChecked(False)
settle()
half = int(N * 0.52)
job = Fake("sync", [track(tr("name.source"), src, "read", half + 40, text=tr("sync.track.read", size="1.04 TB"), level="ok")] + [
    track(tr("name.target_on", number=i, drive=drive_tag(p)), p, "write", half - 300 * i, [(j, C.FIXED) for j in range(6000, 6400)],
          join([tr("state.running"), tr("sync.track.different", size="48.2 MB", count=184)], "gap")) for i, p in enumerate(copies, 1)])
job.phase, job.slowest = "updating", ""
job.outs, job.source, job.targets, job.dry_run, job.manifest_path = [], src, copies, False, ""
w.runner.job, w.runner.page = job, sync
sync.begin(job)
job.done, job.total = int(SIZE * 0.52), SIZE
w.runner.stats = lambda: join(["204 MB/s", tr("bar.remaining", time=tr("time.hours", hours=1, minutes="18"))], "gap")
sync.tick(job)
w.bar.refresh()
w.bar.tick(job)
shot("sync")
w.runner.job = None
job.conclude(tr("sync.done_full", count=3), "ok")
sync.end(job, "")

# Check: one intact copy, one with a few blocks that differ
w.go("check")
check = w.pages["check"]
check.files.set_paths(copies[:2])
settle()
cj = CheckJob(man, copies[:2])
cj.items = []
for k, (p, t, bad) in enumerate(zip(copies, cj.tracks, ([], list(range(41000, 41180)))), 1):
    t.states[:] = bytes([C.OK]) * N
    for i in bad:
        t.states[i] = C.BAD
    t.say(tr("check.sum.damaged", count=len(bad)) if bad else tr("check.sum.intact"), "bad" if bad else "ok")
    x = cj._One(cj, k, p, t)
    x.result = CheckResult(man, SIZE, t.states)
    x.result.path, x.result.stamp = p, C.file_stamp(p)
    if not bad:
        x.result.blake3, x.result.md5 = man.blake3, man.md5
    cj.items.append(x)
w.runner.job, w.runner.page = cj, check
check.begin(cj)
cj.done = cj.total = SIZE
check.tick(cj)
cj.started, cj.ended = 1770717600, 1770730980               # 2026-02-10, 10:00 and 13:43 UTC
cj.conclude(join([tr("check.finished"), tr("check.n_intact", count=1), tr("check.n_damaged", count=1)]), "bad")
w.runner.job = None
check.end(cj, "")
shot("check")

# Repair, with the confirmation window
w.go_repair(cj.items[1].result, [copies[0]])
settle()
from PySide6.QtCore import QTimer                           # noqa: E402

from ui.pages import PathsDialog                            # noqa: E402


def photo():
    render.pump()
    render.grab(w, os.path.join(OUT, "repair.png"))
    top_dialog(w).reject()


QTimer.singleShot(350, photo)
times = join([tr("repair.confirm.manifest_time", created="2026-01-10 20:15", version=man.version),
              tr("repair.confirm.file_time", modified="2026-01-10 19:02")], "line")
PathsDialog(w, tr("repair.start"), join([tr("repair.confirm.effect"), times, tr("repair.confirm.maybe_changed")], "para"),
            [("Write", tr("box.repair_write"), [copies[1]]), ("Read", tr("box.good_source_read"), [copies[0]])], tr("repair.start")).exec()
shutil.rmtree(TEMP, ignore_errors=True)
print("Saved in " + OUT)
render.hard_exit(0)
