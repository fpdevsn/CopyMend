# SPDX-License-Identifier: GPL-3.0-or-later
"""Beyond 4 GiB: make a 6 GiB fake file as a sparse file, put data past 4 GiB, and run all five functions.

The rest is holes (reads back as 0), so it is fast and takes almost no space; split only makes the two parts that
cover the data and the last part.
"""
import os
import unittest

from helpers import *                                       # noqa: F401,F403
from helpers import C, HAS_RAR, M, MB, Case, book, rnd, run_tests, tools, winfile
from engine import split as S
from engine.check import CheckJob
from engine.repair import RepairJob
from engine.restore import RestoreJob
from engine.sync import SyncJob

G = C.GiB
SIZE = 6 * G + 12345
SPOTS = {10 * MB: 1, 4 * G - 1000: 2, 4 * G + 700 * MB: 3, SIZE - 3000: 4}      # offset to seed; one span crosses 4 GiB


class Big(Case):
    NAME = "big"

    def sparse(self, name, spots=SPOTS):
        p = self.p(name)
        f = winfile.create_new(p)
        self.assertTrue(winfile.set_sparse(f))
        f.set_size(SIZE)
        f.close()
        with open(p, "r+b") as f:
            for off, seed in spots.items():
                f.seek(off)
                f.write(rnd(3000, seed))
        return p

    def check_spots(self, p):
        self.assertEqual(os.path.getsize(p), SIZE)
        with open(p, "rb") as f:
            for off, seed in SPOTS.items():
                f.seek(off)
                self.assertTrue(f.read(3000) == rnd(3000, seed), off)

    def test_all_five(self):
        src = self.sparse("src")
        dst = self.sparse("dst", {10 * MB: 1, 4 * G - 1000: 9, SIZE - 3000: 4})     # two differences, near or past 4 GiB
        j = self.done(SyncJob(src, [dst], self.p("清單"), part_size=G))
        self.assertGreater(j.outs[0].changed_bytes, 0)
        self.check_spots(dst)
        man = M.load(j.manifest_path)
        self.assertEqual((man.size, man.nparts, man.nblocks), (SIZE, 7, 193))

        bad = 4 * G + 700 * MB + 5
        with open(dst, "r+b") as f:
            f.seek(bad)
            f.write(b"\0\0\0\0")
        r = self.done(CheckJob(man, [src, dst])).results()
        self.assertTrue(r[0].intact)
        self.assertEqual(r[1].damaged, [bad // C.BLOCK])
        self.assertEqual(man.part_of(bad // C.BLOCK), 4)

        out = self.folder("雲端")
        fmt = S.RAR if HAS_RAR else S.RAW
        self.done(S.SplitJob(man, src, out, "x", fmt, [5], book(), tools(), None))
        self.done(S.SplitJob(man, src, out, "x", S.RAW, [4, 7], book(), tools(), None))
        self.done(RepairJob(man, dst, [os.path.join(out, S.file_name("x", 5, fmt))], book(), tools(), r[1]))
        self.check_spots(dst)

        new = self.p("new")
        k = self.done(RestoreJob(man, [out], new, book(), tools()), False)      # only parts 4, 5, 7: write later ones first
        self.assertEqual(k.missing_parts, [1, 2, 3, 6])
        self.done(RestoreJob(man, [out, src], new, book(), tools()))
        self.check_spots(new)


assert unittest
if __name__ == "__main__":
    run_tests(600)
