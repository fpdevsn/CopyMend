# SPDX-License-Identifier: GPL-3.0-or-later
"""Split and restore guards: AfterWatchdog, LeftoverNote, OnlyOwnFiles, SelfTestStops, UnrarCannotStart.
Blocks are shrunk to 1 MiB."""
import json
import os
import subprocess
import threading
import time
import unittest

import small                                                # noqa: F401  must come first
from helpers import *                                       # noqa: F401,F403
from helpers import (C, FAULT, PASSWORD, PY, R, Case, Stuck, book, broken, manifest_of, needs_rar, patient, read, rnd, run_tests, stamp,
                     tools, write)
from small import B
from engine import restore as RS
from engine import split as S
from engine.restore import RestoreJob, partial_path, progress_path

DATA = rnd(6 * B, 151)
MAN = manifest_of(DATA, 2 * B)
yes = lambda *_: True


def wait(until, seconds=60):
    end = time.time() + patient(seconds)
    while not until():
        time.sleep(0.02)
        assert time.time() < end, "waited too long"


class Base(Case):
    def setUp(self):
        super().setUp()
        self.src = write(self.p("src"), DATA)

    def split(self, nums=(1, 2, 3), fmt=S.RAW, confirm=None, tl=None):
        return S.SplitJob(MAN, self.src, self.folder("out"), "x", fmt, nums, book(), tl or tools(fmt == S.RAR),
                          self.folder("清單"), confirm=confirm)

    def out(self, *n):
        return self.p("out", *n)

    def ledger(self):
        p = self.out("x.split.json")
        return json.loads(read(p)) if os.path.exists(p) else {}


class AfterWatchdog(Base):
    """After the watchdog stops the job, a stuck thread that resumes no longer updates any record."""
    NAME = "splitwd"

    def test_restore_progress(self):
        out = self.p("new")
        stuck = Stuck(partial_path(out), lambda op, off: op == "flush")
        half = write(self.p("half"), DATA[:3 * B])
        j = self.done(RestoreJob(MAN, [half], out, book(), tools()), False)
        self.assertEqual(j.fatal.key, "job.drive_silent")
        before = read(progress_path(out))
        self.given_up(stuck)
        self.assertTrue(read(progress_path(out)) == before, "the progress file was updated after the stop")

    def test_save_checks_again_after_flush(self):
        """Stopped right after the flush to disk, before progress is saved."""
        out, half = self.p("new"), write(self.p("half"), DATA[:3 * B])
        j = RestoreJob(MAN, [half], out, book(), tools())
        saves, orig = [], RS._Progress.save

        def save(p):
            saves.append(j.fatal)
            orig(p)
        RS._Progress.save = save

        def f(op, off, _):
            if op == "flush":
                j.fatal = "simulated stop"
        FAULT[partial_path(out)] = f
        try:
            self.done(j, False)
        finally:
            RS._Progress.save = orig
        self.assertEqual([x for x in saves if x], [])

    def test_split_records(self):
        """Stopped while stuck writing .md5: after resuming, write no done entry to the split ledger, nor the other .md5."""
        j = self.split((1,))
        orig, wrote = S.atomic.write_text, []

        def slow(path, text):
            orig(path, text)
            wrote.append(path)
            j.fatal = "simulated stop"
        S.atomic.write_text = slow
        try:
            self.done(j, False)
        finally:
            S.atomic.write_text = orig
        self.assertEqual(len(wrote), 1, "the other .md5 was written after the stop")
        self.assertNotIn("x.001", self.ledger())
        self.assertEqual(self.done(self.split((1,))).skipped, [1])      # just verified again next time

    def test_nothing_changes_after_a_late_wakeup(self):
        """Stopped while stuck writing a piece file, resumed later: no record in the folder changes anymore."""
        self.done(self.split((1,)))
        stuck = Stuck(self.out("x.002.partial"), lambda op, off: op == "w")
        j = self.done(self.split((2,)), False)
        self.assertEqual(j.fatal.key, "job.drive_silent")
        names = ("x.split.json", "x.md5")
        before = [stamp(self.out(n)) for n in names]
        self.given_up(stuck)
        self.assertEqual([stamp(self.out(n)) for n in names], before)
        FAULT.clear()
        self.done(self.split((2,), confirm=None))           # mark still there: a rerun redoes it without asking
        self.assertTrue(read(self.out("x.002")) == DATA[2 * B:4 * B])


class LeftoverNote(Base):
    NAME = "leftover"
    NOTE = "split.maybe_leftover"

    def test_hang_while_making(self):
        stuck = Stuck(self.out("x.002.partial"), lambda op, off: op == "w")
        j = self.done(self.split(), False)
        self.says(j.conclusion, "job.drive_silent")
        self.says(j.conclusion, self.NOTE, piece="002")
        self.assertTrue(os.path.exists(self.out("x.002.partial")))
        self.given_up(stuck)

    def test_hang_while_verifying_the_new_file(self):
        stuck = Stuck(self.out("x.002.partial"), lambda op, off: op == "r")
        self.says(self.done(self.split(), False).conclusion, self.NOTE, piece="002")
        self.given_up(stuck)

    def test_hang_while_checking_an_existing_file(self):
        """Nothing was being made: must not say an unfinished file was left."""
        write(os.path.join(self.folder("out"), "x.002"), DATA[2 * B:4 * B])
        stuck = Stuck(self.out("x.002"), lambda op, off: op == "r")
        j = self.done(self.split(), False)
        self.given_up(stuck)
        self.says(j.conclusion, "job.drive_silent")
        self.silent(j, self.NOTE, "split.leftover")

    def test_plain_cancel_leaves_nothing(self):
        j = self.split()
        FAULT[self.out("x.002.partial")] = lambda op, off, _: j.cancel() if op == "w" else None
        self.done(j, False)
        self.assertEqual(j.conclusion.key, "job.cancelled")
        self.assertFalse(os.path.exists(self.out("x.002.partial")))


class OnlyOwnFiles(Base):
    NAME = "own"
    MINE = b"my own file" * 1000

    def race(self, name):
        """Another program puts a file with the same name after the start checks and before the temp file is made."""
        orig, p = S.shutil.disk_usage, os.path.join(self.folder("out"), name)

        def f(folder):
            if not os.path.exists(p):
                write(p, self.MINE)
            return orig(folder)
        S.shutil.disk_usage = f
        self.addCleanup(setattr, S.shutil, "disk_usage", orig)
        return p

    def not_deleted(self, fmt, name):
        p = self.race(name)
        j = self.done(self.split((2,), fmt), False)
        self.assertTrue(os.path.exists(p), "a file this job did not create was deleted")
        self.assertTrue(read(p) == self.MINE)
        self.assertNotIn(name, self.ledger(), "no in-progress mark for somebody else's file, or the next run would delete it")
        self.assertTrue(self.says(j, "split.piece_failed", piece="002")["error"].has("split.tmp_occupied"))
        j = self.done(self.split((2,), fmt, confirm=lambda *_: False), False)
        self.assertTrue(read(p) == self.MINE)

    def test_raw(self):
        self.not_deleted(S.RAW, "x.002.partial")

    @needs_rar
    def test_rar(self):
        self.not_deleted(S.RAR, "x.002.rar.partial")

    @needs_rar
    def test_rar_at_the_last_moment(self):
        """It appears after even the last check has passed, just before Rar.exe starts."""
        t = tools()
        orig, p = t.create, os.path.join(self.folder("out"), "x.002.rar.partial")

        def create(archive, *a):
            if archive == p:
                write(p, self.MINE)
            return orig(archive, *a)
        t.create = create
        self.done(self.split((2,), S.RAR, tl=t), False)
        self.assertTrue(os.path.exists(p) and read(p) == self.MINE)
        self.assertNotIn(os.path.basename(p), self.ledger())

    def test_own_partial_is_still_deleted(self):
        def boom(op, off, _):
            if op == "w":
                raise broken()
        FAULT[self.out("x.002.partial")] = boom
        j = self.done(self.split(), False)
        self.assertEqual(j.made, [1, 3])
        self.assertFalse(os.path.exists(self.out("x.002.partial")))
        self.assertNotIn("x.002.partial", self.ledger())

    def test_mark_is_cleared_before_other_records(self):
        """Rename succeeded, writing .md5 failed: the in-progress mark is already cleared, so a later .partial with the
        same name is not treated as ours."""
        orig = S.atomic.write_text

        def boom(path, text):
            raise broken()
        S.atomic.write_text = boom
        try:
            self.done(self.split((2,)), False)
        finally:
            S.atomic.write_text = orig
        self.assertTrue(read(self.out("x.002")) == DATA[2 * B:4 * B])
        self.assertNotIn("x.002.partial", self.ledger())


class Sleeper:
    """Child process standing in for Rar.exe or UnRAR.exe: never ends until killed."""

    def __init__(self):
        self.proc = subprocess.Popen([PY, "-c", "import time; time.sleep(3600)"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     bufsize=0)


@needs_rar
class SelfTestStops(Base):
    """Making, extracting and repairing in the self-test can all be cancelled, and have a watchdog."""
    NAME = "stops"

    def stuck_tools(self, where):
        t, made = tools(), []

        class Create(R.Creator):
            def __init__(self, archive):
                self.archive, self.proc = archive, Sleeper().proc
                made.append(self.proc)

        class Extract(R.Extractor):
            def __init__(self):
                self.proc = Sleeper().proc
                self.out = self.proc.stdout
                made.append(self.proc)
        if where == "make":
            t.create = lambda archive, *a: Create(archive)
        elif where == "extract":
            t.extract = lambda *a: Extract()
        else:
            orig = R.subprocess.Popen

            def popen(args, *a, **k):
                if len(args) > 1 and args[1] == "r":
                    made.append(Sleeper().proc)
                    return made[-1]
                return orig(args, *a, **k)
            R.subprocess.Popen = popen
            self.addCleanup(setattr, R.subprocess, "Popen", orig)
        return t, made

    def finish(self, t, made, act):
        j = self.split((1,), S.RAR, tl=t)
        th = threading.Thread(target=j.run, daemon=True)
        th.start()
        try:
            wait(lambda: made)
            act(j)
            th.join(patient(60))                            # the child process alone would go on for an hour
            self.assertFalse(th.is_alive(), "does not stop")
            self.assertIsNotNone(made[0].poll(), "the child process is still running")
        finally:
            for p in made:
                p.kill()
                p.wait()
            th.join(patient(20))
        self.assertEqual([n for n in os.listdir(self.out()) if "selftest" in n], [])
        return j

    def test_cancel(self):
        for where in ("make", "extract", "repair"):
            with self.subTest(where):
                j = self.finish(*self.stuck_tools(where), lambda j: (time.sleep(0.3), j.cancel()))
                self.assertEqual(j.conclusion.key, "job.cancelled")

    def test_watchdog(self):
        for where in ("make", "extract", "repair"):
            with self.subTest(where):
                j = self.finish(*self.stuck_tools(where), lambda j: setattr(j, "IO_TIMEOUT", 1.5))      # only now: starting RAR is slow
                self.assertIn(j.fatal.key, ("job.drive_silent", "rartest.no_answer"))

    def test_registered(self):
        """All three kinds of child process are registered, and all are removed in the end."""
        seen = []

        class Spy(set):
            def add(self, x):
                seen.append(x)
                super().add(x)
        j = self.split((1,), S.RAR)
        j.procs = Spy()
        tools().self_test(self.folder("out"), PASSWORD, 5, j)
        self.assertEqual(len(seen), 5)                      # make, open, open the damaged one, repair, open the repaired one
        self.assertEqual((set(j.procs), j.io_since), (set(), None))


@needs_rar
class UnrarCannotStart(Base):
    NAME = "unrar"

    def test_unrar_cannot_start(self):
        """UnRAR fails to start: the MD5 thread must stop and be waited for, so the file is no longer held open."""
        t = tools()
        orig, gate, threads = t.extract, threading.Event(), []
        self.addCleanup(gate.set)
        init = S._Md5OnDisk.__init__

        def spy(m, job, path):
            init(m, job, path)
            threads.append(m)
        S._Md5OnDisk.__init__ = spy
        self.addCleanup(setattr, S._Md5OnDisk, "__init__", init)

        def extract(path, pw):
            if "selftest" in path:
                return orig(path, pw)
            wait(lambda: threads and threads[0].io_since)   # make sure it has started reading
            threading.Timer(1, gate.set).start()
            raise C.CopyError("rar.cannot_run", program="UnRAR.exe")
        t.extract = extract
        j = self.split((1,), S.RAR, tl=t)
        FAULT[self.out("x.001.rar.partial")] = lambda op, off, _: gate.wait(patient(60)) if op == "r" else None
        alive = []
        real = j._discard

        def discard(*a):
            alive.append(threads[0].is_alive())
            return real(*a)
        j._discard = discard
        self.done(j, False)
        self.says(j, "rar.cannot_run", program="UnRAR.exe")
        self.assertEqual(alive, [False], "deleted the file before the thread had stopped")
        self.assertNotIn(threads[0], j.clocks)
        self.assertEqual([n for n in os.listdir(self.out()) if n.endswith((".rar", ".partial"))], [])


assert unittest
if __name__ == "__main__":
    run_tests()
