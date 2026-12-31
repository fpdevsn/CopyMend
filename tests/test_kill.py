# SPDX-License-Identifier: GPL-3.0-or-later
"""Forced kill: end the whole process at a random moment during sync, repair, split or restore; a rerun must still
get the correct result."""
import os
import random
import subprocess
import sys
import time
import unittest

from helpers import *                                       # noqa: F401,F403
from helpers import C, M, MB, PY, Case, book, flip, manifest_of, needs_rar, patient, read, rnd, run_tests, tools, write
from engine import split as S
from engine.repair import RepairJob
from engine.restore import RestoreJob, partial_path
from engine.sync import SyncJob

SIZE = 300 * MB + 777
TIMES = 5                                                   # how many times each function is killed


def child(kind, d):
    p = lambda *n: os.path.join(d, *n)
    man = M.load(p("m.txt")) if kind != "sync" else None
    yes = lambda *_: True
    job = {"sync": lambda: SyncJob(p("src"), [p("t0"), p("t1")], p("清單"), part_size=64 * MB),
           "repair": lambda: RepairJob(man, p("bad"), [p("src")], book(), tools(), None, yes),
           "rar": lambda: S.SplitJob(man, p("src"), p("out"), "x", S.RAR, [1, 2, 3, 4, 5], book(), tools(), p("清單"), confirm=yes),
           "raw": lambda: S.SplitJob(man, p("src"), p("out"), "x", S.RAW, [1, 2, 3, 4, 5], book(), tools(), p("清單"), confirm=yes),
           "restore": lambda: RestoreJob(man, [p("src")], p("new"), book(), tools(), yes)}[kind]()
    print("GO", flush=True)
    ok = job.run()
    print(job.report())
    return 0 if ok else 1


class Kill(Case):
    NAME = "kill"

    def setUp(self):
        super().setUp()
        self.data = rnd(SIZE, 41)
        self.man = manifest_of(self.data, 64 * MB)
        write(self.p("src"), self.data)
        write(self.p("m.txt"), self.man.to_bytes())
        self.folder("out")
        self.r = random.Random(self._testMethodName + str(time.time()))

    def start(self, kind):
        p = subprocess.Popen([PY, os.path.abspath(__file__), "--job", kind, self.d], stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT)
        self.assertEqual(p.stdout.readline().strip(), b"GO")
        return p

    def wait_until_released(self):
        """On a busy computer Windows, or a virus scanner, may hold a file for a moment after its process has ended."""
        end = time.time() + patient(15)
        for name in os.listdir(self.d):
            while os.path.isfile(self.p(name)):
                try:
                    with open(self.p(name), "r+b"):
                        break
                except PermissionError:
                    if time.time() > end:
                        raise
                    time.sleep(0.1)

    def attack(self, kind, after_kill=None):
        """Timing a full run first is too wasteful; just kill at random within 0 to 2.5 s, and let the last run finish."""
        hits = 0
        for k in range(TIMES):
            p = self.start(kind)
            try:
                p.wait(self.r.uniform(0.05, 2.5))
            except subprocess.TimeoutExpired:
                p.kill()
                hits += 1
            p.stdout.read()
            p.wait()
            self.wait_until_released()
            if after_kill:
                after_kill(k)
        print("(%d of %d runs were killed while working)" % (hits, TIMES), end=" ")
        p = self.start(kind)
        out = p.stdout.read().decode("utf-8", "replace")
        self.assertEqual(p.wait(), 0, out)
        self.assertTrue(read(self.p("src")) == self.data)   # the source never changed

    def test_sync(self):
        def fresh(_=None):
            """Make new differences (including the file tail) after each kill, so the next run has something to write."""
            for t in ("t0", "t1"):
                if not os.path.exists(self.p(t)):
                    write(self.p(t), self.data)
                size = os.path.getsize(self.p(t))
                self.assertTrue(size == SIZE or size == C.align_up(SIZE))
                flip(self.p(t), *[self.r.randrange(SIZE) for _ in range(6)], SIZE - 1)
        fresh()
        self.attack("sync", fresh)
        for t in ("t0", "t1"):
            self.assertTrue(read(self.p(t)) == self.data)

    def test_repair(self):
        def fresh(_=None):
            if not os.path.exists(self.p("bad")):
                write(self.p("bad"), self.data)
            flip(self.p("bad"), 100 * MB, 170 * MB, 210 * MB, SIZE - 5)
        fresh()
        self.attack("repair", fresh)
        self.assertTrue(read(self.p("bad")) == self.data)

    def _split(self, kind, fmt):
        self.attack(kind)
        names = [S.file_name("x", n, fmt) for n in range(1, 6)]
        self.assertEqual(sorted(n for n in os.listdir(self.p("out")) if n[-5:] != ".json"), sorted(names + ["x.md5"]))
        import hashlib
        self.assertEqual(S.read_md5(self.p("out", "x.md5")), {n: hashlib.md5(read(self.p("out", n))).hexdigest() for n in names})
        self.done(RestoreJob(self.man, [self.p("out")], self.p("check"), book(), tools()))
        self.assertTrue(read(self.p("check")) == self.data)

    @needs_rar
    def test_split_rar(self):
        self._split("rar", S.RAR)

    def test_split_raw(self):
        self._split("raw", S.RAW)

    def test_restore(self):
        def fresh(_):
            if os.path.exists(self.p("new")):               # it happened to finish: verify, delete, start over
                self.assertTrue(read(self.p("new")) == self.data)
                os.remove(self.p("new"))
        self.attack("restore", fresh)
        self.assertTrue(read(self.p("new")) == self.data)
        self.assertFalse(os.path.exists(partial_path(self.p("new"))))


assert unittest
if __name__ == "__main__":
    if sys.argv[1:2] == ["--job"]:
        sys.exit(child(sys.argv[2], sys.argv[3]))
    run_tests()
