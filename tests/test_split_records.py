# SPDX-License-Identifier: GPL-3.0-or-later
"""Split records and safety: the split ledger, .md5 lists and conclusions stay truthful; sources and files of unknown
origin are not overwritten or deleted without consent; leftovers are reported; and the RAR self-test catches a missing
recovery record. Blocks are shrunk to 1 MiB."""
import hashlib
import json
import os
import shutil
import unittest

import small                                                # noqa: F401  must come first
from helpers import *                                       # noqa: F401,F403
from helpers import (C, FAULT, R, Case, FaultFile, book, broken, flip, manifest_of, needs_rar, poke, read, rnd, run_tests, said,
                     stamp, tools, write)
from small import B
from engine import restore as RS
from engine import split as S
from engine.restore import RestoreJob, partial_path, progress_path

DATA = rnd(6 * B, 51)
MAN = manifest_of(DATA, 2 * B)
yes = lambda *_: True


class Base(Case):
    def setUp(self):
        super().setUp()
        self.src = write(self.p("src"), DATA)

    def split(self, nums=(1, 2, 3), ok=True, fmt=S.RAW, folder="out", lists="清單", confirm=yes, copy=None, name="x"):
        return self.done(S.SplitJob(MAN, copy or self.src, self.folder(folder), name, fmt, nums, book(), tools(fmt == S.RAR),
                                    self.folder(lists), confirm=confirm), ok)


class Split(Base):
    NAME = "records"

    def test_skipped_files_are_not_called_verified(self):
        self.says(self.split((1, 2)).conclusion, "split.done_verified")
        j = self.split((1, 2, 3))
        self.assertEqual((j.made, j.skipped), ([3], [1, 2]))
        self.silent(j, "split.done_verified")
        self.says(j.conclusion, "split.n_verified", count=1)
        self.says(j.conclusion, "split.n_trusted", count=2)
        self.says(j.conclusion, "split.not_read")
        j = self.split((1, 2, 3))
        self.says(j.conclusion, "split.not_read")
        self.silent(j, "split.done_verified", "split.n_verified", "split.done")
        text = S.Plan(MAN, self.p("out"), "x", S.RAW, (1, 2, 3)).text()
        self.says(text, "split.not_read")
        os.remove(self.p("out", "x.split.json"))          # no ledger: really read back and verify this time
        self.says(self.split((1, 2, 3)).conclusion, "split.done_verified")

    def test_md5_lists_do_not_mix(self):
        a = "a" * 32
        write(os.path.join(self.folder("out"), "x.md5"), ("%s *只在輸出資料夾\n" % a).encode())
        write(os.path.join(self.folder("清單"), "x.md5"), ("%s *只在清單\n" % a).encode())
        self.split((1,))
        want = hashlib.md5(DATA[:2 * B]).hexdigest()
        self.assertEqual(S.read_md5(self.p("out", "x.md5")), {"只在輸出資料夾": a, "x.001": want})
        self.assertEqual(S.read_md5(self.p("清單", "x.md5")), {"只在清單": a, "x.001": want})

    def test_skipping_updates_md5(self):
        self.split((1, 2))
        want = S.read_md5(self.p("out", "x.md5"))
        write(self.p("out", "x.md5"), b"0" * 32 + b" *x.001\n")      # stale content
        os.remove(self.p("清單", "x.md5"))
        j = self.split((1, 2))
        self.assertEqual(j.skipped, [1, 2])
        for d in ("out", "清單"):
            self.assertEqual(S.read_md5(self.p(d, "x.md5")), want, d)

    def test_old_ledger_is_verified_again(self):
        self.split((1, 2))
        p = self.p("out", "x.split.json")
        old = {k: {x: y for x, y in v.items() if x != "md5"} for k, v in json.loads(read(p)).items()}
        write(p, json.dumps(old, ensure_ascii=False).encode())
        f = self.p("out", "x.001")
        s = os.stat(f)
        flip(f, 5)                                          # content bad, but size and time match the old record
        os.utime(f, ns=(s.st_atime_ns, s.st_mtime_ns))
        j = self.split((1, 2))
        self.assertEqual((j.made, j.skipped), ([1], [2]))
        self.assertTrue(read(f) == DATA[:2 * B])
        self.assertTrue(all(len(v["md5"]) == 32 for v in json.loads(read(p)).values()))

    def test_source_is_never_an_output(self):
        out = self.folder("out")
        for name in ("x.001", "x.002.partial", "x.md5", "x.split.json"):
            src = write(os.path.join(out, name), DATA)
            before = stamp(src)
            j = self.split((1, 2, 3), False, copy=src)
            self.assertEqual(j.fatal.key, "job.source_is_output", name)
            self.assertEqual(stamp(src), before, name)
            os.remove(src)
        src = write(os.path.join(self.folder("清單"), "x.md5"), DATA)
        self.assertEqual(self.split((1,), False, copy=src).fatal.key, "job.source_is_output")
        self.assertTrue(read(src) == DATA)

    def test_restore(self):
        out = self.p("new")
        for p in (partial_path(out), progress_path(out)):
            write(p, DATA)
            j = self.done(RestoreJob(MAN, [self.src, p], out, book(), tools(), yes), False)
            self.assertEqual(j.fatal.key, "job.source_is_output")
            self.assertTrue(read(p) == DATA)
            os.remove(p)

    def test_file_is_closed_after_failure(self):
        out = self.p("new")
        for name in ("save", "sparse", "size"):
            orig = RS._Progress.save, RS.winfile.set_sparse

            def boom(*_):
                raise broken()
            if name == "save":
                RS._Progress.save = boom
            elif name == "sparse":
                RS.winfile.set_sparse = boom
            else:
                FAULT[partial_path(out)] = lambda op, off, _: boom() if op == "size" else None
            opened, init = [], FaultFile.__init__

            def spy(f, *a, **k):
                init(f, *a, **k)
                opened.append(f)
            FaultFile.__init__ = spy
            try:
                self.done(RestoreJob(MAN, [self.src], out, book(), tools(), yes), False)
            finally:
                RS._Progress.save, RS.winfile.set_sparse = orig
                FaultFile.__init__ = init
                FAULT.clear()
            self.assertTrue(opened)
            left = [f for f in opened if f._h is not None]
            for f in left:
                f.close()
            self.assertEqual(len(left), 0, name)

    def test_leftover_is_reported(self):
        orig_w, orig_r = FaultFile.pwrite, S.os.remove

        def bad(f, addr, n, off):
            orig_w(f, addr, n, off)
            if f.path.endswith("x.002.partial") and off == 0:
                poke(f, 9)

        def refuse(p):
            if p.endswith("x.002.partial"):
                raise PermissionError(13, "Permission denied", p, 5)
            orig_r(p)
        FaultFile.pwrite, S.os.remove = bad, refuse
        retry, C.retry_busy = C.retry_busy, lambda fn, seconds=0: fn()
        try:
            j = self.split((1, 2, 3), False)
        finally:
            FaultFile.pwrite, S.os.remove, C.retry_busy = orig_w, orig_r, retry
        self.assertEqual(j.made, [1, 3])
        self.assertEqual(self.says(j.conclusion, "split.leftover")["pieces"].nums, (2,))
        self.assertNotIn("x.002", j.report())


class SelfReview(Base):
    """Related problems of the same kind."""
    NAME = "review"

    def test_unknown_partial_is_not_deleted(self):
        """A .partial of unknown origin in the output folder: without consent not one byte changes; only with consent is
        it deleted and redone."""
        p = write(os.path.join(self.folder("out"), "x.002.partial"), b"something else")
        before, asked = stamp(p), []

        def no(kind, title, text):
            asked.append(title)
            return False
        j = self.split(ok=False, confirm=no)
        self.assertEqual(stamp(p), before)
        self.assertEqual((j.made, [n for n, _ in j.failed]), ([1, 3], [2]))
        self.assertEqual([t.key for t in asked], ["split.ask.partial_title"])
        self.split(ok=False, confirm=None)                  # nobody to ask: leave it alone by default
        self.assertEqual(stamp(p), before)
        self.split(confirm=yes)
        self.assertFalse(os.path.exists(p))
        self.assertEqual(read(self.p("out", "x.002")), DATA[2 * B:4 * B])

    def test_own_partial_is_redone_without_asking(self):
        """One this program was making when it was killed is redone directly, as before."""
        out = self.folder("out")
        real = S.SplitJob._make_raw

        def crash(job, f, n, tmp):
            real(job, f, n, tmp)
            job._discard = lambda *_: False                 # simulate a kill here: the unfinished file stays
            raise C.CopyError("job.failed")
        S.SplitJob._make_raw = crash
        try:
            self.split((2,), ok=False)
        finally:
            S.SplitJob._make_raw = real
        self.assertTrue(os.path.exists(os.path.join(out, "x.002.partial")))
        asked = []
        self.split((2,), confirm=lambda *a: asked.append(a) and False)
        self.assertEqual(asked, [])
        self.assertEqual(sorted(os.listdir(out)), ["x.002", "x.md5", "x.split.json"])
        # after cleanup the mark must go too: a .partial that appears later is not ours
        p = write(os.path.join(out, "x.002.partial"), b"mine")
        os.remove(os.path.join(out, "x.002"))
        self.split((2,), ok=False, confirm=lambda *_: False)
        self.assertEqual(read(p), b"mine")

    def test_md5_with_other_content_is_not_overwritten(self):
        for d in ("out", "清單"):
            text = ("; my own notes\n%s *another file\n" % hashlib.md5(b"a").hexdigest()).encode("utf-8")
            p = write(os.path.join(self.folder(d), "x.md5"), text)
            j = self.split(ok=False)
            self.assertEqual(read(p), text, d)
            self.says(j.conclusion, "split.md5_not_ours")
            self.assertEqual(j.made, [])
            os.remove(p)
        self.split()


@needs_rar
class RarSelfTest(Base):
    NAME = "rarst"

    def test_without_recovery_record(self):
        """The recovery record did not take effect when making the file: must be caught before splitting starts."""
        t = tools()
        orig = R.subprocess.Popen

        def popen(args, *a, **k):
            return orig([x for x in args if not str(x).startswith("-rr")], *a, **k)
        R.subprocess.Popen = popen
        try:
            with self.assertRaises(C.CopyError) as e:
                t.self_test(self.folder("out"), "abc123")
            self.assertEqual(e.exception.key, "rartest.recovery_useless")
        finally:
            R.subprocess.Popen = orig
        self.assertEqual(os.listdir(self.p("out")), [])

    def test_every_setting_passes(self):
        for n in (1, 5, 10):
            tools().self_test(self.folder("out"), "abc123", n)
        self.assertEqual(os.listdir(self.p("out")), [])

    def test_leftover_folder_is_removed(self):
        out = self.folder("out")
        old = self.folder(os.path.join("out", "_copymend_selftest_123"))
        write(os.path.join(old, "fixed.a.rar"), b"x")
        mine = self.folder(os.path.join("out", "_copymend_selftest_mine"))
        tools().self_test(out, "abc123")
        self.assertEqual(os.listdir(out), [os.path.basename(mine)])


assert unittest and shutil and said
if __name__ == "__main__":
    run_tests()
