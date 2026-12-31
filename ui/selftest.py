# SPDX-License-Identifier: GPL-3.0-or-later
"""Self-test: run all five functions through the real UI on small fake files. The window never appears on screen.

Purpose: check that the packaged exe works, and that it works on another computer (e.g. one without WinRAR).
Files are created only inside the given folder, which must be empty or not exist. The report is always in English; the
interface runs in the chosen language. Results are judged by codes and content, never by the words on screen.
"""
import os
import random
import secrets
import sys
import time
import traceback
import zipfile

from PySide6.QtCore import Qt, QUrl

import i18n
from engine import common as C
from engine import paths, rescue
from engine import split as S

from . import guide, look, pages

MB = C.MiB
LIMIT = 300                                 # maximum seconds to wait for each job
SKIPPED = "SKIPPED"
RESULT = "selftest_result.txt"
PIECES = "test"                             # name of the pieces that are made: a file name, not a text


def run(folder, language=i18n.BASE):
    folder = os.path.abspath(folder)
    os.makedirs(folder, exist_ok=True)
    if os.listdir(folder) or language not in i18n.CODES:
        return 2                            # not empty: do nothing, so nobody's files get messed up
    lines, bad, skipped = [], 0, 0
    i18n.use(language)
    app = look.create_app()
    pages.GiB = 64 * MB                     # tiny fake files: a "1 GiB" piece becomes 64 MiB, to get several pieces
    T = _Tester(app, folder)
    lines.append("%s %s self-test (%s)" % (C.NAME, C.VERSION, "packaged exe" if paths.FROZEN else "source code"))
    lines.append("Interface language: %s" % language)
    lines.append("Folder of the program is writable: %s" % ("yes" if paths.Store().base else "no"))
    lines.append("WinRAR: %s" % i18n.tr_in(i18n.BASE, T.w.tools.note.key, **T.w.tools.note.params))
    for name, fn in T.steps():
        t = time.time()
        try:
            text = fn() or "passed"
            skipped += text.startswith(SKIPPED)
        except Exception as e:                              # noqa: BLE001
            bad += 1
            text = "FAILED: %s\n%s" % (e, traceback.format_exc())
        lines.append("%s: %s (%.1f s)" % (name, text, time.time() - t))
    result = "all passed" if not bad else "%d FAILED" % bad
    lines.append("Result: %s%s" % (result, ", %d skipped (not tested)" % skipped if skipped else ""))
    T.w.close()
    with open(os.path.join(folder, RESULT), "w", encoding="utf-8-sig") as f:
        f.write("\n".join(lines) + "\n")
    return 1 if bad else 0


class _Tester:
    def __init__(self, app, folder):
        from .window import create_window
        self.app, self.d = app, folder
        self.w = create_window(paths.Store(self._dir("program_data")))
        self.w.setAttribute(Qt.WA_DontShowOnScreen, True)
        self.w.confirm_paths = lambda *a, **k: True         # auto-accept; fake files need no human to confirm
        self.w.runner.ask = lambda *a: True
        self.w.resize(1180, 760)
        self.w.show()
        self.pw = secrets.token_hex(12)
        self.data = random.Random(5).randbytes(150 * MB + 777)

    def _dir(self, *n):
        p = os.path.join(self.d, *n)
        os.makedirs(p, exist_ok=True)
        return p

    def p(self, *n):
        return os.path.join(self.d, *n)

    def write(self, name, data):
        with open(self.p(name), "wb") as f:
            f.write(data)
        return self.p(name)

    def same(self, name):
        with open(self.p(name), "rb") as f:
            assert f.read() == self.data, "wrong content"

    def go(self, want_ok=True):
        """Press Start and wait until it is done."""
        w, got = self.w, []
        w.runner.ended.connect(got.append)
        try:
            page = w.page()
            page.update_info()
            ok, why = page.ready()
            assert ok, "cannot start: " + why
            w.start()
            assert w.runner.busy or got, "did not start"
            end = time.time() + LIMIT
            while not got:
                self.app.processEvents()
                time.sleep(0.005)
                assert time.time() < end, "took too long"
        finally:
            w.runner.ended.disconnect(got.append)
        for _ in range(5):
            self.app.processEvents()
        job = got[0]
        assert job.ok() == want_ok, job.report()
        return job

    def steps(self):
        rar = bool(self.w.tools.rar)
        yield "Sync, compare only", self.dry
        yield "Sync", self.sync
        yield "Check, then repair from another copy", self.check_repair
        if rar:
            yield "Split into encrypted RAR", lambda: self.split(S.RAR, "cloud_rar")
        else:
            yield "Everything with RAR", lambda: SKIPPED + ", there is no usable WinRAR on this computer"
        yield "Direct split", lambda: self.split(S.RAW, "cloud_raw")
        for d in (["cloud_rar"] if rar else []) + ["cloud_raw"]:
            yield "Verify pieces (%s)" % d, lambda d=d: self.restore(d, True)
            yield "Restore (%s)" % d, lambda d=d: self.restore(d, False)
        yield "Restore in batches", self.in_batches
        yield "Repair from pieces", self.repair_from_parts
        yield "Recovery kit", self.rescue
        yield "User guide", self.guide
        yield "No password or file name in any record", self.no_leak

    def dry(self):
        self.write("source.bin", self.data)
        d = bytearray(self.data)
        d[70 * MB] ^= 1
        d[-1] ^= 1
        self.old = bytes(d)
        self.write("second_copy.bin", self.old)
        self.w.go("sync")
        p = self.w.pages["sync"]
        p._drop(None, [self.p("source.bin"), self.p("second_copy.bin")])
        p.part.setValue(1)
        assert p.dry.isChecked(), "compare only must be on at every start"
        j = self.go()
        assert j.dry_run and j.conclusion.key == "sync.compare_different", j.conclusion
        with open(self.p("second_copy.bin"), "rb") as f:
            assert f.read() == self.old, "compare only changed the file"

    def sync(self):
        self.w.pages["sync"].dry.setChecked(False)
        self.go()
        self.same("second_copy.bin")
        assert self.w.model.man.nparts == 3 and os.path.isfile(self.w.model.path)

    def _hurt(self):
        with open(self.p("second_copy.bin"), "r+b") as f:
            f.seek(100 * MB)
            f.write(b"\0" * 100)

    def check_repair(self):
        self._hurt()
        self.w.go("check")
        page = self.w.pages["check"]
        page.files.set_paths([self.p("source.bin"), self.p("second_copy.bin")])
        j = self.go()
        assert [len(r.damaged) for r in j.results()] == [0, 1]
        b = page.result.actions.flow.itemAt(0).widget()
        b.click()                                           # "Repair file 2..."
        assert self.w.page() is self.w.pages["repair"] and self.w.pages["repair"].src.paths() == [self.p("source.bin")]
        self.go()
        self.same("second_copy.bin")

    def _password(self, card):
        for e in card.fields:
            e.setText(self.pw)

    def split(self, fmt, folder):
        self.w.go("split")
        p = self.w.pages["split"]
        p.copy.set_path(self.p("second_copy.bin"))
        p.out.set_path(self._dir(folder))
        p.name.setText(PIECES)
        p.fmt.set_value(fmt, True)
        if fmt == S.RAR:
            self._password(p.pw)
        j = self.go()
        assert j.made == [1, 2, 3] and j.fmt == fmt, j.made
        assert len(S.read_md5(self.p(folder, "test.md5"))) >= 3

    def restore(self, folder, spot):
        self.w.go("restore")
        p = self.w.pages["restore"]
        p.mode.set_value("spot" if spot else "full", True)
        p.src.set_paths([self.p(folder)])
        if not spot:
            p.out.set_path(self.p("restored_%s.bin" % folder))
        self.go()
        if not spot:
            self.same("restored_%s.bin" % folder)

    def in_batches(self):
        """Two pieces first; take them away once they are reported as deletable, then add the last one."""
        d, some = self.p("cloud_raw"), self._dir("batch")
        move = lambda n, a, b: os.rename(os.path.join(a, "test.%03d" % n), os.path.join(b, "test.%03d" % n))
        move(1, d, some)
        move(2, d, some)
        p = self.w.pages["restore"]
        p.mode.set_value("full", True)
        p.src.set_paths([some])
        p.out.set_path(self.p("restored_batch.bin"))
        j = self.go(False)
        said = j.conclusion.find("restore.deletable")
        assert j.deletable == [1, 2] and said and said.params["pieces"].nums == (1, 2), j.conclusion
        move(1, some, d)
        move(2, some, d)
        move(3, d, some)
        self.go()
        self.same("restored_batch.bin")
        move(3, some, d)

    def repair_from_parts(self):
        self._hurt()
        self.w.go("repair")
        p = self.w.pages["repair"]
        folder = "cloud_rar" if self.w.tools.rar else "cloud_raw"
        p.known = None
        p.dst.set_path(self.p("second_copy.bin"))
        p.src.set_paths([self.p(folder)])
        self.go()
        self.same("second_copy.bin")

    def rescue(self):
        self.w.go("rescue")
        p = self.w.pages["rescue"]
        assert p.chosen(), "the folders of the copies are not listed"
        self.go()
        names = os.listdir(self.p(rescue.FOLDER))
        want = [rescue.GUIDE, rescue.SCRIPT, rescue.SOURCE_ZIP, "test.md5"] + ([rescue.PROGRAM_ZIP] if paths.FROZEN else [])
        assert not [n for n in want if n not in names] and any(n.startswith(paths.MANIFEST_PREFIX) for n in names), names
        if paths.FROZEN:
            self.same_program(self.p(rescue.FOLDER, rescue.PROGRAM_ZIP))

    def guide(self):
        """Both guides are there with their pictures, every link in them leads somewhere, and the window can show them."""
        self.w.help.click()
        g = self.w.guide
        assert g.isVisible() and g.name == guide.file_for(i18n.language()), g.name
        for name in guide.FILES:
            g.follow(QUrl(name))
            for _ in range(5):
                self.app.processEvents()
            assert g.name == name and not g.problems(), "%s: %s" % (name, g.problems())
            assert len(g.view.headings) > 10 and len(g.view.images) == len(guide.pictures()), name
        g.close()

    @staticmethod
    def same_program(path):
        """The zip in the kit holds exactly the program that is running: the exe, all of _internal and nothing else."""
        here = os.path.dirname(os.path.abspath(sys.executable))
        want = {"%s/%s" % (rescue.PROGRAM, rescue.EXE_NAME): sys.executable}
        for base, _, names in os.walk(os.path.join(here, rescue.INTERNAL)):
            for n in names:
                p = os.path.join(base, n)
                want[rescue.PROGRAM + "/" + os.path.relpath(p, here).replace(os.sep, "/")] = p
        assert len(want) > 1, "there is no _internal folder next to the exe"
        with zipfile.ZipFile(path) as z:
            assert sorted(z.namelist()) == sorted(want), "the zip in the kit does not hold the right files"
            for name, p in want.items():
                with open(p, "rb") as f:
                    assert z.read(name) == f.read(), "different in the zip of the kit: " + name

    def no_leak(self):
        pw, word = self.pw.encode(), b"second_copy.bin"
        for base, _, names in os.walk(self.d):
            for n in names:
                if n.endswith((".bin", ".rar", ".001", ".002", ".003")):
                    continue
                with open(os.path.join(base, n), "rb") as f:
                    d = f.read()
                assert pw not in d, "the password is in a file: " + n
                assert word not in d or os.path.basename(base) != paths.LOGS, "a file name is in a record: " + n
