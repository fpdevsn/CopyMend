# SPDX-License-Identifier: GPL-3.0-or-later
"""Repair guards: Padding (zero padding must not change content), KnownResult (no stale check results), PoolReturn
(blocks are always returned), AfterWatchdog. Blocks are shrunk to 1 MiB."""
import os
import threading
import time
import unittest

import small                                                # noqa: F401  must come first
from helpers import *                                       # noqa: F401,F403
from helpers import (C, FAULT, Case, FaultFile, Stuck, bad_sector, book, broken, flip, gone, manifest_of, patient, read, rnd, run_tests, said,
                     stamp, throw, tools, write)
from small import B
from engine import check as K
from engine import repair as RP
from engine import split as S
from engine.check import CheckJob
from engine.repair import RepairJob

yes = lambda *_: True


def keep_time(path, change):
    """Run change(), then set the modification time back (this is what VeraCrypt does by default)."""
    s = os.stat(path)
    change()
    os.utime(path, ns=(s.st_atime_ns, s.st_mtime_ns))


class Base(Case):
    BLOCKS, PART = 6, 2
    TAIL = 0                                                # extra bytes after the last block

    def setUp(self):
        super().setUp()
        self.data = rnd(self.BLOCKS * B + self.TAIL, 71 + self.BLOCKS)
        self.man = manifest_of(self.data, self.PART * B)

    def copy(self, name, *bad_blocks, at=100):
        p = write(self.p(name), self.data)
        flip(p, *[i * B + at for i in bad_blocks])
        return p

    def job(self, target, sources, result=None, confirm=None, tl=None):
        return RepairJob(self.man, target, sources, book(), tl or tools(), result, confirm)

    def bounded(self, job, ok=True, seconds=150):
        """Run the job; if it gets stuck, cancel and fail, so the whole test run does not stall there."""
        t = threading.Thread(target=job.run, daemon=True)
        t.start()
        t.join(patient(seconds))
        if t.is_alive():
            job.cancel()
            t.join(patient(20))
            self.fail("the job is stuck")
        self.assertEqual(job.ok(), ok, job.report())
        return job

    def block(self, path, i):
        return read(path)[i * B:(i + 1) * B]

    def writes(self, path, fault=None):
        """Record every write and resize on this file."""
        ops = []

        def f(op, off, file):
            if op in ("w", "size"):
                ops.append((op, off))
            if fault:
                fault(op, off, file)
        FAULT[path] = f
        return ops


class Padding(Base):
    """Read back before zero padding; write zeros only if the whole block was already all zeros."""
    NAME = "padding"

    def test_bad_tail_block_is_not_zeroed(self):
        a, b = self.copy("a", 4, 5), self.copy("b", 4, at=200)
        before = self.block(a, 4)
        j = self.bounded(self.job(a, [b]), False)
        self.assertEqual((j.remaining, j.missing_parts), ([4], [3]))
        self.assertTrue(self.block(a, 4) == before, "a block without any source was changed")
        self.assertTrue(self.block(a, 5) == self.data[5 * B:])

    def test_unreadable_tail_block_is_not_written(self):
        a, b = self.copy("a", 5), self.copy("b", 4)
        before = self.block(a, 4)

        def bad(op, off, _):
            if op == "r" and 4 * B <= off < 5 * B:
                raise bad_sector()
        ops = self.writes(a, bad)
        j = self.bounded(self.job(a, [b]), False)
        self.assertEqual(j.remaining, [4])
        self.assertEqual([x for x in ops if 4 * B <= x[1] < 5 * B], [], "an unreadable block must not be written")
        FAULT.clear()
        self.assertTrue(self.block(a, 4) == before)
        self.assertTrue(self.block(a, 5) == self.data[5 * B:])

    def test_truncated_file(self):
        cut = 3 * B + 5000                                  # only a short head of block 3 remains
        a = write(self.p("a"), self.data[:cut])
        self.bounded(self.job(a, [self.copy("b")], confirm=yes))
        self.assertTrue(read(a) == self.data)
        a = write(self.p("a2"), self.data[:cut])            # source lacks block 3: keep the remaining head
        j = self.bounded(self.job(a, [self.copy("c", 3)], confirm=yes), False)
        self.assertEqual(j.remaining, [3])
        self.assertTrue(self.block(a, 3) == self.data[3 * B:cut] + bytes(B - 5000), "what was left after the cut was wiped")
        self.assertTrue(read(a)[4 * B:] == self.data[4 * B:])

    def test_extended_then_interrupted(self):
        a, b = write(self.p("a"), self.data[:2 * B]), self.copy("b", 2, 3, 4)
        j = self.job(a, [b], confirm=yes)
        FAULT[a] = lambda op, off, _: j.cancel() if op == "size" else None
        self.bounded(j, False)
        self.assertEqual(os.path.getsize(a), len(self.data))        # extended, but nothing written yet
        ops = self.writes(a)
        j = self.bounded(self.job(a, [b], confirm=yes), False)
        self.assertEqual(j.remaining, [2, 3, 4])
        for i in (2, 3, 4):                                 # still zero: pad in order ourselves, not by the OS at once
            self.assertIn(("w", i * B), ops)
        self.assertTrue(read(a) == self.data[:2 * B] + bytes(3 * B) + self.data[5 * B:])
        self.bounded(self.job(a, [self.copy("c")], result=j.result, confirm=yes))
        self.assertTrue(read(a) == self.data)

    def test_second_source_completes_it(self):
        a, b, c = self.copy("a", 4, 5), self.copy("b", 4, at=200), self.copy("c", 0)
        self.bounded(self.job(a, [b, c]))
        self.assertTrue(read(a) == self.data)

    def test_cancel_and_hang_while_padding(self):
        """The read-back before padding is also watched by the watchdog and can be stopped midway."""
        a, b = self.copy("a", 2, 3, 4, 5), self.copy("b", 2, 3, 4)
        before = read(a)
        stuck = Stuck(a, lambda op, off: j.phase == "repairing" and op == "r" and off >= 2 * B, real=True)
        j = self.job(a, [b], confirm=yes)
        self.bounded(j, False)
        self.assertEqual(j.fatal.key, "job.drive_silent")
        self.given_up(stuck)
        FAULT.clear()
        self.assertTrue(read(a) == before)


class KnownResult(Base):
    """Confirm again before using an existing check result."""
    NAME = "known"

    def checked(self, a):
        return self.done(CheckJob(self.man, [a])).results()[0]

    def test_new_version_with_same_time_asks(self):
        a, b = self.copy("a", 3), self.copy("b")
        r = self.checked(a)
        keep_time(a, lambda: flip(a, 50, 2 * B + 9, 6 * B - 50))
        self.assertEqual(r.stamp, C.file_stamp(a))
        before, asked = stamp(a), []
        j = self.bounded(self.job(a, [b], r, lambda k, t, x: asked.append((k, t)) or False), False)
        self.assertEqual([x[0] for x in asked], ["danger"])
        self.assertEqual(asked[0][1].key, "repair.ask.other_title")
        self.says(j, "repair.checking_again")
        self.assertEqual(stamp(a), before)

    def test_changed_damage_is_checked_again(self):
        """The damaged block's content changed, or someone already fixed it: check again either way."""
        a, b = self.copy("a", 3), self.copy("b")
        r = self.checked(a)
        keep_time(a, lambda: flip(a, 3 * B + 7))
        j = self.bounded(self.job(a, [b], r))
        self.silent(j, "repair.using_last_check")
        self.assertTrue(read(a) == self.data)

    def _swap_before_open(self, same_time):
        a, b = self.copy("a", 3), self.copy("b")
        r = self.checked(a)
        orig = RP.Sources
        new = lambda: flip(a, 50, 2 * B, 6 * B - 50)

        def swap(*k, **kw):
            keep_time(a, new) if same_time else (time.sleep(0.05), new())
            return orig(*k, **kw)
        RP.Sources = swap
        try:
            j = self.bounded(self.job(a, [b], r), False)
        finally:
            RP.Sources = orig
        self.assertIsNone(j.result, "no check result may remain after a refusal")
        before, asked = stamp(a), []
        j2 = self.bounded(self.job(a, [b], j.result or r, lambda k, t, x: asked.append(t) or False), False)
        self.silent(j2, "repair.using_last_check")
        self.assertEqual(asked[0].key, "repair.ask.other_title")
        self.assertEqual(stamp(a), before)
        self.assertTrue(self.block(a, 3) == self.block(self.copy("ref", 3), 3), "the first run must not have written")

    def test_swapped_before_open(self):
        self._swap_before_open(False)

    def test_swapped_before_open_same_time(self):
        self._swap_before_open(True)

    def test_intact_result_is_not_trusted(self):
        a, b = self.copy("a", 3), self.copy("b")
        j = self.bounded(self.job(a, [b]))
        keep_time(a, lambda: flip(a, 2 * B))
        j2 = self.bounded(self.job(a, [b], j.result))
        self.silent(j2, "repair.not_needed")
        self.assertTrue(read(a) == self.data)

    def test_failed_or_cancelled_leaves_no_result(self):
        a, b = self.copy("a", 3), self.copy("b")
        r = self.checked(a)
        old = r.stamp
        FAULT[a] = lambda op, off, _: throw(broken()) if op == "w" else None
        j = self.bounded(self.job(a, [b], r), False)
        self.assertIsNone(j.result)
        self.assertEqual(r.stamp, old, "a check result from somebody else must not be changed")
        FAULT.clear()
        self.assertIsNone(self.bounded(self.job(a, [], r), False).result)

    def test_incomplete_result_can_continue(self):
        """An unfinished repair result can be reused, including the part that was too short and later extended."""
        a = write(self.p("a"), self.data[:2 * B + 777])
        flip(a, 5)
        j = self.bounded(self.job(a, [self.copy("b", 0, 2, 4)], confirm=yes), False)
        self.assertEqual(j.remaining, [0, 2, 4])
        j2 = self.bounded(self.job(a, [self.copy("c")], j.result, yes))
        self.says(j2, "repair.using_last_check")
        self.assertTrue(read(a) == self.data)

    def test_zero_blocks_after_extension(self):
        """A block that is all zeros in the manifest is already correct once extended; do not list it as missing."""
        self.data = self.data[:4 * B] + bytes(B) + self.data[5 * B:]
        self.man = manifest_of(self.data, 2 * B)
        a = write(self.p("a"), self.data[:3 * B])
        j = self.bounded(self.job(a, [self.copy("b", 3, 4)], confirm=yes), False)
        self.assertEqual(j.remaining, [3])
        self.bounded(self.job(a, [self.copy("c", 4)], j.result, yes))
        self.assertTrue(read(a) == self.data)

    def test_final_check_explains_outside_damage(self):
        a, b = self.copy("a", 3), self.copy("b")
        r = self.checked(a)
        keep_time(a, lambda: flip(a, 1 * B + 5))            # changed outside the reread range
        j = self.bounded(self.job(a, [b], r), False)
        self.assertEqual(j.remaining, [1])
        self.assertEqual(self.says(j.conclusion, "repair.outside")["blocks"].nums, (1,))


class PoolReturn(Base):
    """Blocks taken from the pool must be returned on every code path."""
    NAME = "pool"
    BLOCKS, PART = 24, 2

    def test_many_unreadable_blocks_in_a_copy(self):
        bad = list(range(3, 15))
        a, b, c = self.copy("a", *bad), self.copy("b"), self.copy("c")

        def f(op, off, _):
            if 3 * B <= off < 14 * B:
                raise bad_sector()
        FAULT[b] = f
        j = self.bounded(self.job(a, [b, c]))
        self.assertTrue(read(a) == self.data)
        self.assertEqual(j.pool.in_use(), 0)

    def test_many_interrupted_part_files(self):
        a, src = self.copy("a", *range(24)), self.folder("parts")
        for k in range(12):
            p = write(os.path.join(src, "x.%03d" % (k + 1)), self.data[2 * k * B:2 * (k + 1) * B])

            def f(op, off, _):
                if off >= B:
                    raise gone()
            FAULT[p] = f
        j = self.bounded(self.job(a, [src, self.copy("c")], confirm=yes))
        self.assertTrue(read(a) == self.data)
        self.assertEqual(j.pool.in_use(), 0)

    def test_pool_is_empty_after_every_ending(self):
        def cancel_on(op_want):
            def f(op, off, _):
                if op == op_want and j.phase == "repairing":
                    j.cancel()
            return f

        def fail_write(op, off, _):
            if op == "w":
                raise broken()

        def unplugged(op, off, _):
            if off >= 5 * B:
                raise gone()
        for name, on_a, on_b in (("good", None, None), ("write fails", fail_write, None), ("cancel (write)", "w", None),
                                 ("cancel (read)", None, "r"), ("source unplugged", None, unplugged)):
            a, b = self.copy("a", *range(2, 14)), self.copy("b")
            j = self.job(a, [b], confirm=yes)
            FAULT.clear()
            if on_a:
                FAULT[a] = cancel_on(on_a) if isinstance(on_a, str) else on_a
            if on_b:
                FAULT[b] = cancel_on(on_b) if isinstance(on_b, str) else on_b
            self.bounded(j, name == "good")
            self.assertEqual(j.pool.in_use(), 0, name)

    def test_checker_and_splitter_return_blocks(self):
        made, orig = [], K.Pool

        class Spy(orig):
            def __init__(self, n):
                super().__init__(n)
                made.append(self)
        K.Pool = Spy
        try:
            a = self.copy("a")
            FAULT[a] = lambda op, off, _: throw(gone()) if off == 9 * B else None
            self.bounded(CheckJob(self.man, [a]), False)
            j = CheckJob(self.man, [a])
            FAULT[a] = lambda op, off, _: j.cancel() if off == 9 * B else None
            self.bounded(j, False)
        finally:
            K.Pool = orig
        self.assertEqual([p.in_use() for p in made], [0, 0])
        for what in ("unplug", "cancel"):
            j = S.SplitJob(self.man, a, self.folder("out" + what), "x", S.RAW, [1, 2, 3], book(), tools(), None)

            def f(op, off, _):
                if off == 3 * B and j.phase == "splitting":
                    if what == "cancel":
                        j.cancel()
                    raise gone()
            FAULT[a] = f
            self.bounded(j, False)
            self.assertEqual(j.pool.in_use(), 0, what)


class AfterWatchdog(Base):
    """After the watchdog has stopped the job, a stuck thread that resumes must not change files anymore."""
    NAME = "watchdog"
    TAIL = 700

    def test_check_cancel_sees_fatal(self):
        j = C.Job()
        j.fatal = "stopped"
        with self.assertRaises(C.CopyError):
            j.check_cancel()

    def test_no_resize_after_watchdog(self):
        a, b = self.copy("a", 5), self.copy("b")
        flip(a, 6 * B + 5)                                  # last block is not a multiple of 4096: truncate after writing
        stuck = Stuck(a, lambda op, off: op == "w" and off == 6 * B)
        j = self.bounded(self.job(a, [b]), False)
        self.assertEqual(j.fatal.key, "job.drive_silent")
        self.assertEqual([x for x in self.given_up(stuck) if x[0] in ("w", "size")], [])

    def test_sync_target_no_resize_after_abandon(self):
        from engine.sync import SyncJob
        src, a = self.copy("src"), self.copy("a", 2)
        flip(a, 6 * B + 5)
        stuck = Stuck(a, lambda op, off: op == "w" and off == 6 * B)
        j = self.bounded(SyncJob(src, [a], self.p("清單"), part_size=2 * B), False)
        self.assertEqual(j.outs[0].error.key, "job.drive_skipped")
        self.assertEqual([x for x in self.given_up(stuck) if x[0] in ("w", "size")], [])


N = 6
VDATA = rnd(N * B, 171)
VMAN = manifest_of(VDATA, 2 * B)
OK, BAD, DEAD, SHORT = "matches", "differs", "unreadable", "missing"
UNSURE, CHANGED = "doubt.unsure", "doubt.other"


class VersionDoubt(Case):
    NAME = "doubt"

    def make(self, head, tail):
        """Make the file to repair in the given state. One middle block is always bad, so every combination has
        something to repair."""
        p = write(self.p("t"), VDATA)
        flip(p, 3 * B + 9)
        for state, i in ((head, 0), (tail, N - 1)):
            if state == BAD:
                flip(p, i * B + 50)
        if SHORT in (head, tail):                           # head missing means the file is empty, so the tail is too
            with open(p, "r+b") as f:
                f.truncate(0 if head == SHORT else (N - 1) * B + 70)
        self.dead = {i * B for state, i in ((head, 0), (tail, N - 1)) if state == DEAD}

        def fault(op, off, _):
            if op == "r" and off // B * B in self.dead:
                raise bad_sector()
            if op == "w":
                self.dead.discard(off // B * B)             # readable once rewritten
        FAULT[p] = fault
        return p

    def job(self, target, confirm=None, result=None, source=None):
        src = source or write(self.p("good"), VDATA)
        return RepairJob(VMAN, target, [src], book(), tools(), result, confirm)

    def pairs(self):
        return [(h, t) for h in (OK, BAD, DEAD, SHORT) for t in (OK, BAD, DEAD, SHORT) if h != SHORT or t == SHORT]

    def test_every_combination(self):
        for head, tail in self.pairs():
            with self.subTest(head=head, tail=tail):
                p = self.make(head, tail)
                before, asked = stamp(p), []

                def no(kind, title, text):
                    asked.append((kind, title, text))
                    return title.key == "repair.ask.length_title"       # accept only the resize; refuse everything else
                doubt = OK not in (head, tail)
                j = self.done(self.job(p, no), not doubt)
                about = [a for a in asked if a[1].key != "repair.ask.length_title"]
                self.assertEqual(len(about), int(doubt), asked)
                if not doubt:
                    FAULT.clear()
                    self.assertTrue(read(p) == VDATA)
                    continue
                kind, _, text = about[0]
                self.assertEqual(kind, "danger")
                self.says(text, CHANGED if (head, tail) == (BAD, BAD) else UNSURE)
                self.says(text, "repair.ask.version", version=VMAN.version)
                self.assertEqual(stamp(p), before, "changed without consent")
                self.assertIsNone(j.result)
                self.done(self.job(p, None), False)         # nobody to ask: refuse by default
                self.assertEqual(stamp(p), before)
                self.done(self.job(p, yes))                 # with consent, repair as usual
                FAULT.clear()
                self.assertTrue(read(p) == VDATA)

    def test_check_page_says_the_same(self):
        for head, tail in self.pairs():
            with self.subTest(head=head, tail=tail):
                p = self.make(head, tail)
                keys = [k for k, _ in said(self.done(CheckJob(VMAN, [p])))]
                doubt = OK not in (head, tail)
                both = (head, tail) == (BAD, BAD)
                self.assertEqual((CHANGED in keys, UNSURE in keys), (both, doubt and not both), keys)

    def test_known_result_asks_too(self):
        """Ask just the same when reusing a check result."""
        p = self.make(DEAD, BAD)
        r = self.done(CheckJob(VMAN, [p])).results()[0]
        before, asked = stamp(p), []
        self.done(self.job(p, lambda k, t, x: asked.append(x) or False, r), False)
        self.assertEqual(len(asked), 1)
        self.says(asked[0], UNSURE)
        self.assertEqual(stamp(p), before)

    def swap(self, p, change):
        """Run change() after the check and before opening for write, keeping the modification time."""
        orig = RP.Sources

        def f(*a, **k):
            keep_time(p, change)
            return orig(*a, **k)
        RP.Sources = f
        self.addCleanup(setattr, RP, "Sources", orig)

    def test_unreadable_block_becomes_readable(self):
        """Head unreadable and tail matching at the first check; a readable new version is swapped in before opening
        for write: must refuse."""
        p = self.make(DEAD, OK)
        new = bytearray(VDATA)
        new[50] ^= 1                                        # differs only in the unreadable block, not in reread ones
        new[3 * B + 9] ^= 1

        def change():
            write(p, bytes(new))
            self.dead.clear()
        self.swap(p, change)
        ops = []
        old = FAULT[p]

        def watch(op, off, f):
            if op in ("w", "size"):
                ops.append((op, off))
            old(op, off, f)
        FAULT[p] = watch
        j = self.done(self.job(p, yes), False)
        self.assertEqual(j.fatal.key, "repair.changed_since_check")
        self.assertEqual(ops, [])
        self.assertIsNone(j.result)
        self.assertTrue(read(p) == bytes(new))

    def test_still_unreadable_continues(self):
        """Still unreadable counts as unchanged. When confirming again, each block is read whole only once, without the
        long narrowing retries."""
        p, reads = self.make(DEAD, OK), []
        old = FAULT[p]

        def watch(op, off, f):
            if j.phase == "confirming_file" and op == "r" and off < B:
                reads.append(off)
            old(op, off, f)
        FAULT[p] = watch
        j = self.job(p, yes)
        self.done(j)
        self.assertEqual(reads, [0])
        FAULT.clear()
        self.assertTrue(read(p) == VDATA)

    def test_device_gone_while_confirming(self):
        p = self.make(DEAD, OK)
        before = stamp(p)

        def f(op, off, _):
            if op == "r" and off < B:
                raise gone() if j.phase == "confirming_file" else bad_sector()
        FAULT[p] = f
        j = self.job(p, yes)
        self.done(j, False)
        self.says(j.fatal, "winerr.not_connected")
        self.assertEqual(stamp(p), before)


assert unittest and FaultFile
if __name__ == "__main__":
    run_tests()
