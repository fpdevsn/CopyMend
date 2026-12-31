# SPDX-License-Identifier: GPL-3.0-or-later
"""Job conclusions: the final state and conclusion match what happened, also when cancelled late, and the report of
a job that hits an exception holds no file names or paths. Blocks are shrunk to 1 MiB."""
import os
import unittest

import small                                                # noqa: F401  must come first
from helpers import *                                       # noqa: F401,F403
from helpers import C, FAULT, Case, bad_sector, book, flip, manifest_of, read, rnd, run_tests, tools, write
from small import B
from engine import restore as RS
from engine import split as S
from engine.check import CheckJob
from engine.repair import RepairJob
from engine.restore import RestoreJob
from engine.sync import SyncJob

DATA = rnd(6 * B, 51)
MAN = manifest_of(DATA, 2 * B)
yes = lambda *_: True
WORDS = ("秘密檔名", "secret_name")


class Base(Case):
    def setUp(self):
        super().setUp()
        self.src = write(self.p("src"), DATA)

    def split(self, nums=(1, 2, 3), ok=True, fmt=S.RAW, folder="out", lists="清單", confirm=yes, copy=None, name="x"):
        return self.done(S.SplitJob(MAN, copy or self.src, self.folder(folder), name, fmt, nums, book(), tools(fmt == S.RAR),
                                    self.folder(lists), confirm=confirm), ok)


class Conclusions(Base):
    NAME = "concl"

    def test_worker_state(self):
        """Cancelled during the final wrap-up: the state must not be "done"."""
        job = C.Job()

        class W(C.Worker):
            def finish(self):
                job.cancel()
                return True
        w = W(job, "test")
        w.offer(None)
        w.run()
        self.assertEqual(w.state, "cancelled")

    def test_restore_cancelled_before_rename(self):
        out = self.p("new")
        j = RestoreJob(MAN, [self.src], out, book(), tools(False), yes)
        orig = RS.winfile.set_sparse

        def f(file, on=True):
            if not on:                                      # the last step after the full reread passes, before the rename
                j.cancel()
            return orig(file, on)
        RS.winfile.set_sparse = f
        try:
            self.done(j, False)
        finally:
            RS.winfile.set_sparse = orig
        self.silent(j, "restore.done")
        self.assertFalse(os.path.exists(out))
        self.done(RestoreJob(MAN, [self.src], out, book(), tools(False)))      # a rerun resumes
        self.assertTrue(read(out) == DATA)

    def test_cancel_after_everything_is_done(self):
        """Cancel pressed after the rename is already done: the conclusion and the result must agree."""
        out = self.p("new")
        j = RestoreJob(MAN, [self.src], out, book(), tools(False), yes)
        orig = os.rename

        def f(a, b):
            orig(a, b)
            j.cancel()
        RS.os.rename = f
        try:
            j.run()
        finally:
            RS.os.rename = orig
        self.assertTrue(os.path.exists(out))
        self.assertEqual((j.ok(), j.conclusion.key, j.phase), (True, "restore.done", "ended"))

    def test_no_conclusion(self):
        class J(C.Job):
            good = False

            def _work(self):
                self._success = self.good
        j = J()
        self.assertFalse(j.run())
        self.assertEqual(j.conclusion.key, "job.failed")
        self.assertEqual(j.conclusion_level, "bad")
        j = J()
        j.good = True
        self.assertTrue(j.run())
        self.assertEqual(j.conclusion.key, "job.done")

    def test_error_text(self):
        """Python exception messages contain paths: the report may only hold the error description and code."""
        path = os.path.join(self.d, WORDS[0], WORDS[1] + ".bin")

        def boom(e):
            class J(C.Job):
                def _work(self):
                    raise e
            j = J()
            j.run()
            self.assertFalse(any(w in j.report() for w in WORDS), j.report())
            return j.fatal
        self.says(boom(FileNotFoundError(2, "No such file", path)), "file.other_error", number=2)
        self.says(boom(PermissionError(13, "Permission denied", path, 5)), "file.windows_error", code=5)
        self.assertEqual((boom(ValueError("bad " + path)), boom(KeyError(path))), ("ValueError", "KeyError"))
        self.assertEqual(boom(C.CopyError("check.not_finished")).key, "check.not_finished")
        self.says(boom(bad_sector()), "file.failed", code=23)

    def test_in_every_job(self):
        """When real jobs hit one of Python's own exceptions, the report holds no file names or paths."""
        d = self.folder(WORDS[0])
        src = write(os.path.join(d, WORDS[1] + ".001"), DATA)
        bad = write(os.path.join(d, WORDS[1] + ".bad"), DATA)
        flip(bad, 3 * B)

        def f(op, off, _):
            if off >= 2 * B:
                raise PermissionError(13, "Permission denied", src, 5)
        copy = write(os.path.join(d, WORDS[1] + "2"), DATA)
        FAULT[copy] = f
        jobs = [CheckJob(MAN, [copy]), SyncJob(copy, [], self.p("清單"), part_size=2 * B), SyncJob(self.src, [copy], self.p("清單"), part_size=2 * B),
                RepairJob(MAN, bad, [copy], book(), tools(False), None, yes),
                RestoreJob(MAN, [copy], os.path.join(d, WORDS[1] + "3"), book(), tools(False), yes),
                S.SplitJob(MAN, copy, self.folder("out"), "x", S.RAW, [1, 2, 3], book(), tools(False), None)]
        for j in jobs:
            j.run()
            text = j.report()
            self.assertNotIn(j.conclusion_level, ("ok", "dim"), text)
            self.assertFalse(any(w in text for w in WORDS), text)


assert unittest
if __name__ == "__main__":
    run_tests()
