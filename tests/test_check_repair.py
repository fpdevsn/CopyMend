# SPDX-License-Identifier: GPL-3.0-or-later
"""Check and repair."""
import os
import unittest

from helpers import *                                       # noqa: F401,F403
from helpers import (C, FAULT, MB, Case, Stuck, bad_sector, book, broken, flip, gone, manifest_of, read, rnd, run_tests, said, stamp,
                     throw, tools, winfile, write)
from engine.check import CheckJob
from engine.repair import RepairJob

SIZE = 200 * MB + 512                                       # 7 blocks; 4 parts when the part size is 64 MiB
DATA = rnd(SIZE, 11)
MAN = manifest_of(DATA, 64 * MB)



def yes(*_):
    return True


class Base(Case):
    def copy(self, name, *bad):
        p = write(self.p(name), DATA)
        flip(p, *bad)
        return p

    def repair(self, target, sources, ok=True, result=None, confirm=None, bk=None, tl=None):
        return self.done(RepairJob(MAN, target, sources, bk or book(), tl or tools(), result, confirm), ok)


class Check(Base):
    NAME = "check"

    def test_intact_and_damaged(self):
        a, b, c = self.copy("a"), self.copy("b", 40 * MB), self.copy("c", 5, 40 * MB, 199 * MB)
        before = [stamp(x) for x in (a, b, c)]
        j = self.done(CheckJob(MAN, [a, b, c]))
        r = j.results()
        self.assertEqual([x.intact for x in r], [True, False, False])
        self.assertEqual([x.damaged for x in r], [[], [1], [0, 1, 6]])
        self.assertEqual(r[0].summary().key, "check.sum.intact")
        self.says(r[1].summary(), "check.sum.damaged", count=1)
        self.says(r[1].detail_lines()[0], "check.line.differs", offset="33,554,432", piece="001")
        self.says(r[2].detail_lines()[-1], "check.line.differs", piece="004")
        self.assertEqual(j.good_elsewhere(), [(0, [3], [1, 2]), (1, [2, 3], [1]), (6, [3], [1, 2])])
        self.assertEqual([stamp(x) for x in (a, b, c)], before)     # invariant: checking never modifies the files
        self.assertNotIn(self.d, j.report())

    def test_read_errors(self):
        """Real bad sector behavior: one 64 KiB range is unreadable; another fails once, then reads after narrowing."""
        a = self.copy("a")
        once = []

        def f(op, off, _):
            if 70 * MB <= off < 70 * MB + 65536 or off == 64 * MB and not once:
                once.append(1)
                raise bad_sector()
            if off == 128 * MB and len(once) < 99:
                once.extend([1] * 99)
                raise bad_sector()
        FAULT[a] = f
        j = self.done(CheckJob(MAN, [a]))
        r = j.results()[0]
        self.assertEqual((r.unreadable, r.damaged), ([2], [2]))
        self.assertIsNone(r.blake3)
        self.assertFalse(r.intact)
        self.says(r.summary(), "check.sum.unreadable", count=1)
        self.silent(j, "check.sum.damaged", "check.maybe_changed")     # nothing differs; one block just cannot be read
        self.says(j, "hash.none_unreadable")

    def test_differences_are_not_called_damage(self):
        """The middle differs and both ends match, as after mounting a container: say that it may be new content."""
        a, b, c = self.copy("a", 40 * MB), self.copy("b"), self.copy("c", 40 * MB)
        FAULT[c] = lambda op, off, _: throw(bad_sector()) if 70 * MB <= off < 70 * MB + 65536 or off == 64 * MB else None
        j = self.done(CheckJob(MAN, [a, b]))
        self.assertTrue(j.items[0].result.maybe_changed)
        self.says(j, "check.maybe_changed")
        self.says(j, "check.elsewhere")
        self.silent(j, "check.sum.unreadable", "check.elsewhere_unreadable")
        j = self.done(CheckJob(MAN, [b, c]))
        self.says(j.items[1].result.summary(), "check.sum.damaged", count=1)
        self.says(j.items[1].result.summary(), "check.sum.unreadable", count=1)
        self.says(j, "check.elsewhere")
        self.says(j, "check.elsewhere_unreadable")
        j = self.done(CheckJob(MAN, [self.copy("d", 100, SIZE - 100)]))        # both ends differ: doubt.other says more
        self.silent(j, "check.maybe_changed")

    def test_device_gone(self):
        a, b = self.copy("a"), self.copy("b")

        def f(op, off, _):
            if off >= 64 * MB:
                raise gone()
        FAULT[a] = f
        j = self.done(CheckJob(MAN, [a, b]), False)
        self.says(j.items[0].error, "winerr.not_connected")
        self.assertTrue(j.items[1].result.intact)

    def test_hang_skips_one(self):
        a, b = self.copy("a"), self.copy("b")
        stuck = Stuck(a, lambda op, off: off == 32 * MB)
        j = self.done(CheckJob(MAN, [a, b]), False)
        self.given_up(stuck)
        self.says(j.items[0].error, "job.drive_skipped")
        self.assertIsNone(j.items[0].result)
        self.assertTrue(j.items[1].result.intact)

    def test_lengths(self):
        a = write(self.p("a"), DATA[:100 * MB])
        b = write(self.p("b"), DATA + b"more")
        j = self.done(CheckJob(MAN, [a, b]))
        r1, r2 = j.results()
        self.assertEqual(r1.missing, [3, 4, 5, 6])
        self.says(r1.summary(), "check.sum.shorter")
        self.assertEqual(r2.damaged, [])
        self.assertFalse(r2.intact)
        self.says(r2.summary(), "check.sum.longer", bytes="4")

    def test_other_version(self):
        r = self.done(CheckJob(MAN, [self.copy("a", 100, SIZE - 100)])).results()[0]
        self.assertTrue(r.other_version)
        self.says(self.done(CheckJob(MAN, [self.copy("a", 100, SIZE - 100)])), "doubt.other")
        self.assertFalse(self.done(CheckJob(MAN, [self.copy("a", 100)])).results()[0].other_version)

    def test_cancel(self):
        a = self.copy("a")
        j = CheckJob(MAN, [a])
        FAULT[a] = lambda op, off, _: j.cancel() if off == 64 * MB else None
        self.done(j, False)
        self.assertEqual((j.conclusion.key, j.results()), ("job.cancelled", []))


class Repair(Base):
    NAME = "repair"

    def test_two_damaged_copies_complete_each_other(self):
        a, b = self.copy("a", 3, 100 * MB), self.copy("b", 40 * MB, SIZE - 1)
        sb = stamp(b)
        j = self.repair(a, [b])
        self.assertEqual(j.conclusion.key, "repair.done")
        self.assertTrue(read(a) == DATA)
        self.assertEqual(stamp(b), sb)
        self.repair(b, [a])
        self.assertTrue(read(b) == DATA)

    def test_next_source_when_same_block_bad(self):
        a, b, c = self.copy("a", 40 * MB), self.copy("b", 41 * MB), self.copy("c")
        j = self.repair(a, [b, c])
        self.assertTrue(read(a) == DATA)
        self.says(j, "fill.copy_also_bad", count=1)

    def test_never_writes_bad_source_data(self):
        """The good source has the same block damaged: do not write it, and say which piece file is missing."""
        a, b = self.copy("a", 40 * MB, 150 * MB), self.copy("b", 41 * MB)
        before = read(a)
        j = self.repair(a, [b], False)
        self.assertEqual((j.remaining, j.missing_parts), ([1], [1]))
        now = read(a)
        self.assertTrue(now[32 * MB:64 * MB] == before[32 * MB:64 * MB])
        self.assertTrue(now[64 * MB:] == DATA[64 * MB:])    # what could be filled has been filled
        self.assertEqual(self.says(j, "repair.download")["pieces"].nums, (1,))
        j2 = self.repair(a, [write(self.p("x.001"), DATA[:64 * MB])], result=j.result)   # add it, then continue
        self.assertTrue(read(a) == DATA)
        self.says(j2, "repair.using_last_check")

    def test_raw_part_only(self):
        a = self.copy("a", 130 * MB)
        self.repair(a, [write(self.p("雲端.003"), DATA[128 * MB:192 * MB])])
        self.assertTrue(read(a) == DATA)

    def test_uses_given_result_only_if_unchanged(self):
        a, b = self.copy("a", 40 * MB), self.copy("b")
        r = self.done(CheckJob(MAN, [a])).results()[0]
        flip(a, 100 * MB)                                   # changed again after the check
        j = self.repair(a, [b], result=r)
        self.silent(j, "repair.using_last_check")
        self.assertTrue(read(a) == DATA)

    def test_other_version_needs_consent(self):
        a, b = self.copy("a", 100, SIZE - 100), self.copy("b")
        before, asked = stamp(a), []
        self.repair(a, [b], False)                          # no interface means no consent
        self.repair(a, [b], False, confirm=lambda k, t, x: asked.append((k, t)) or False)
        self.assertEqual(stamp(a), before)
        self.assertEqual(asked[0][0], "danger")
        self.repair(a, [b], confirm=yes)
        self.assertTrue(read(a) == DATA)

    def test_many_blocks_needs_consent(self):
        n, starts = 34, rnd(34 * MB, 5)                     # each block: 1 MiB of data, then a hole that reads as zeros
        cuts = [starts[i * MB:(i + 1) * MB] for i in range(n)]
        man = manifest_of(b"".join(x + bytes(C.BLOCK - MB) for x in cuts), 512 * MB)
        good, bad = self.p("good"), self.p("bad")
        for p in (good, bad):
            f = winfile.create_new(p)
            self.assertTrue(winfile.set_sparse(f))
            f.set_size(n * C.BLOCK)
            f.close()
            with open(p, "r+b") as f:
                for i, x in enumerate(cuts):
                    f.seek(i * C.BLOCK)
                    f.write(x)
        flip(bad, *[i * C.BLOCK + 9 for i in range(33)])
        before, asked = stamp(bad), []
        j = RepairJob(man, bad, [good], book(), tools(), None, lambda k, t, x: asked.append(t) or False)
        self.done(j, False)
        self.assertEqual([t.key for t in asked], ["repair.ask.many_title"])
        self.assertEqual(stamp(bad), before)

    def test_length(self):
        for cut in (DATA[:100 * MB], DATA + b"x" * 9000):
            a, b, asked = write(self.p("a"), cut), self.copy("b"), []
            before = stamp(a)
            self.repair(a, [b], False, confirm=lambda k, t, x: asked.append(t) and False)
            self.assertEqual([t.key for t in asked], ["repair.ask.length_title"])
            self.assertEqual(stamp(a), before)
            self.repair(a, [b], confirm=yes)
            self.assertTrue(read(a) == DATA)

    def test_only_too_long_needs_no_source(self):
        a = write(self.p("a"), DATA + b"x" * 9000)
        r = self.done(CheckJob(MAN, [a])).results()[0]
        for result in (None, r):
            write(a, DATA + b"x" * 9000)
            self.assertEqual(self.repair(a, [], confirm=yes, result=result).conclusion.key, "repair.done")
            self.assertTrue(read(a) == DATA)
        write(a, DATA + b"x" * 9000)
        flip(a, 40 * MB)
        self.assertEqual(self.repair(a, [], False, confirm=yes).fatal.key, "repair.no_sources")
        self.assertEqual(os.path.getsize(a), SIZE + 9000)

    def test_bad_write_detected(self):
        from helpers import FaultFile, poke
        a, b = self.copy("a", 40 * MB), self.copy("b")
        orig = FaultFile.pwrite

        def bad(f, addr, n, off):
            orig(f, addr, n, off)
            poke(f, off + 7)
        FaultFile.pwrite = bad
        try:
            j = self.repair(a, [b], False)
        finally:
            FaultFile.pwrite = orig
        self.assertEqual(j.fatal.key, "verify.block_differs")
        self.silent(j, "repair.done")

    def test_full_check_decides(self):
        """Refill and verify passed, but another place went bad meanwhile: must not report the repair as complete."""
        from helpers import poke
        a, b, did = self.copy("a", 40 * MB), self.copy("b"), []

        def f(op, off, file):
            if j.phase == "full_check" and not did:
                did.append(1)
                poke(file, 150 * MB)
        j = RepairJob(MAN, a, [b], book(), tools())
        FAULT[a] = f
        self.done(j, False)
        self.assertTrue(did)
        self.silent(j, "repair.done")
        self.assertEqual(j.remaining, [4])

    def test_interrupted_then_rerun(self):
        a, b = self.copy("a", 3, 40 * MB, 100 * MB, 150 * MB), self.copy("b")
        j = RepairJob(MAN, a, [b], book(), tools(), None, yes)
        FAULT[a] = lambda op, off, _: j.cancel() if op == "w" and off == 32 * MB else None
        self.done(j, False)
        FAULT.clear()
        self.assertFalse(read(a) == DATA)
        self.repair(a, [b], confirm=yes)
        self.assertTrue(read(a) == DATA)

    def test_tail_interrupted_then_rerun(self):
        """Interrupted after writing the last block, before truncating back to length: a rerun fixes it."""
        a, b = self.copy("a", SIZE - 3), self.copy("b")

        def f(op, off, _):
            if op == "size":
                raise broken()
        FAULT[a] = f
        self.repair(a, [b], False)
        FAULT.clear()
        self.assertGreater(os.path.getsize(a), SIZE)
        self.repair(a, [b], confirm=yes)
        self.assertTrue(read(a) == DATA)

    def test_source_disconnects(self):
        a, b, c = self.copy("a", 3, 100 * MB), self.copy("b"), self.copy("c")

        def f(op, off, _):
            if off == 96 * MB:
                raise gone()
        FAULT[b] = f
        j = self.repair(a, [b, c])
        self.says(j, "fill.copy_interrupted")
        self.assertTrue(read(a) == DATA)

    def test_intact_and_self_source(self):
        a = self.copy("a")
        before = stamp(a)
        self.assertEqual(self.repair(a, []).conclusion.key, "repair.not_needed")
        self.assertEqual(stamp(a), before)
        self.assertEqual(self.repair(a, [a], False).fatal.key, "repair.target_is_source")


assert unittest and said
if __name__ == "__main__":
    run_tests()
