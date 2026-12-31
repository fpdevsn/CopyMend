# SPDX-License-Identifier: GPL-3.0-or-later
"""Sync, on real Windows unbuffered reads and writes."""
import glob
import hashlib
import os
import stat
import unittest

from helpers import *                                       # noqa: F401,F403
from helpers import C, FAULT, FaultFile, M, MB, Case, Stuck, bad_sector, blake3, broken, flip, manifest_of, poke, read, rnd, run_tests, \
    throw, write
from engine.sync import SyncJob

EDITS = ((0, 65536), (77 * MB + 123, 5000), (31 * MB + MB - 10, 40), (200 * MB + 500, 12))
_base = {}


def base(size):
    if size not in _base:
        _base[size] = rnd(size, size)
    return _base[size]


class Base(Case):
    NAME = "sync"

    def make(self, size=200 * MB + 512, n=3, edits=EDITS):
        self.old = base(size)
        t = [write(self.p("t%d" % i), self.old) for i in range(n)]
        new = bytearray(self.old)
        for off, ln in edits:
            new[off:off + ln] = os.urandom(ln)
        self.new = bytes(new)
        write(self.p("src"), self.new)
        return t

    def same(self, p):
        return read(p) == self.new

    def job(self, t, **k):
        k.setdefault("buffer_bytes", 256 * MB)
        k.setdefault("part_size", 64 * MB)
        return SyncJob(self.p("src"), t, self.p("清單"), **k)


class Sync(Base):
    """What a sync writes, and how it behaves when something goes wrong."""

    def test_01_delta(self):
        t = self.make()
        j = self.done(self.job(t))
        for x in t:
            self.assertTrue(self.same(x))
        w = j.outs[0]
        self.assertLessEqual(w.changed_bytes, 5 * MB)
        self.assertEqual(w.changed_bytes, w.verified_bytes)
        self.assertEqual(j.man.blake3, blake3(self.new).hexdigest())
        self.assertEqual(j.man.md5, hashlib.md5(self.new).hexdigest())
        self.assertNotIn(self.d, j.report())
        self.assertNotIn("src", j.report())
        self.assertEqual(j.pool.in_use(), 0)
        for w in j.outs:
            self.assertTrue(w.result.intact)
            self.assertEqual(w.state, "done")
        j = self.done(self.job(t, full_hash=False))         # a rerun should find no difference
        self.assertIsNone(j.outs[0].result)
        self.assertEqual(j.outs[0].changed_bytes, 0)
        self.assertEqual(j.conclusion.key, "sync.done_changes_only")
        self.assertTrue(self.same(self.p("src")))

    def test_02_sizes(self):
        for size in (1, 4095, 4096, 4097, 32 * MB, 32 * MB + 1, 64 * MB - 512, 65 * MB + 4096 + 512):
            t = self.make(size, 1, ((0, 1), (size - 1, 1)))
            self.done(self.job(t))
            self.assertTrue(self.same(t[0]), size)

    def test_03_dry(self):
        t = self.make()
        j = self.done(self.job(t, dry_run=True))
        self.assertGreater(j.outs[0].changed_bytes, 0)
        self.assertEqual(j.conclusion.key, "sync.compare_different")
        self.assertTrue(read(t[0]) == self.old)

    def test_04_wrong_file_refused(self):
        t = self.make(n=2)
        o = rnd(len(self.old), 999)
        write(t[1], o)
        j = self.done(self.job(t), False)
        self.assertEqual(j.fatal.key, "sync.not_a_copy")
        self.assertTrue(read(t[0]) == self.old and read(t[1]) == o)

    def test_05_size_mismatch(self):
        t = self.make(n=1)
        with open(t[0], "ab") as f:
            f.write(b"x")
        self.assertEqual(self.done(self.job(t), False).fatal.key, "sync.target_size")

    def test_06_same_path(self):
        self.make()
        self.assertEqual(self.done(self.job([self.p("src")]), False).fatal.key, "sync.duplicates")

    def test_07_max_change(self):
        t = self.make()
        self.assertEqual(self.done(self.job(t, max_change=MB, dry_run=True), False).outs[0].error.key, "sync.over_limit_compare")
        self.assertEqual(self.done(self.job(t, max_change=MB), False).outs[0].error.key, "sync.over_limit")

    def test_08_one_target_dies(self):
        t = self.make()

        def f(op, off, _):
            if off >= 64 * MB and off % C.BLOCK == 0 and op in "rw":
                raise broken()
        FAULT[t[1]] = f
        j = self.done(self.job(t), False)
        self.assertIsNone(j.fatal)
        self.assertTrue(self.same(t[0]) and self.same(t[2]))
        self.assertEqual(j.outs[1].error.key, "file.other_error")
        self.assertEqual(j.pool.in_use(), 0)
        self.assertTrue(j.man)
        FAULT.clear()
        self.done(self.job([t[1]]))                         # redo it alone
        self.assertTrue(self.same(t[1]))

    def test_09_target_hangs(self):
        t = self.make(edits=((5, 5),))
        stuck = Stuck(t[0], lambda op, off: off == 32 * MB)
        j = self.job(t)
        j.pool.max = 4                                      # fewer than the file has: the others need the blocks that are taken back
        self.done(j, False)
        self.assertIsNone(j.fatal)
        self.assertEqual([w.error and w.error.key for w in j.outs], ["job.drive_skipped", None, None])
        self.assertEqual(j.pool.in_use(), 1)                # the stuck block is not reclaimed; all others are
        self.assertEqual([x for x in self.given_up(stuck) if x[0] != "r"], [])
        self.assertTrue(self.same(t[1]) and self.same(t[2]))

    def test_10_source_error(self):
        t = self.make()

        def f(op, off, _):
            if off == 96 * MB:
                raise bad_sector()
        FAULT[self.p("src")] = f
        j = self.done(self.job(t), False)
        self.assertEqual(j.fatal.key, "sync.source_error")
        self.says(j.fatal, "winerr.crc")
        self.assertIsNone(j.man)
        self.assertEqual(glob.glob(self.p("清單", "*")), [])

    def test_11_bad_write_detected(self):
        t = self.make()
        orig = FaultFile.pwrite

        def bad(f, addr, n, off):
            orig(f, addr, n, off)
            if f.path == t[2] and off == 0:
                poke(f, 100)
        FaultFile.pwrite = bad
        try:
            j = self.done(self.job(t), False)
        finally:
            FaultFile.pwrite = orig
        self.assertEqual(j.outs[2].error.key, "verify.read_back_differs")
        self.assertIsNone(j.outs[0].error)

    def test_12_cancel(self):
        """Every thread stops after what it has in hand; nothing goes on until the end of the file."""
        t = self.make()
        j, later = self.job(t), []
        j.pool.max = 4                                      # so the source cannot have been read to its end already

        def f(op, off, file):
            if j.cancelled:
                later.append((file.path, op, off))
            elif file.path == t[0] and off == 64 * MB:
                j.cancel()
        for x in (self.p("src"), *t):
            FAULT[x] = f
        self.done(j, False)
        self.assertEqual(j.conclusion.key, "job.cancelled")
        self.assertLess(j.read_bytes, j.size)
        for x in (self.p("src"), *t):
            self.assertLessEqual(len([y for y in later if y[0] == x]), 2, later)

    def test_13_locked(self):
        t = self.make()
        f = FaultFile(t[1], True)
        j = self.done(self.job(t), False)
        self.assertEqual(j.fatal.key, "sync.target_error")
        self.says(j.fatal, "name.target_on", number=2)
        self.says(j.fatal, "winerr.in_use")
        f.close()

    def test_14_cancel_in_verify(self):
        """Cancelled during verification: must not show as done."""
        t = self.make()
        j = self.job(t)
        for x in t:
            FAULT[x] = lambda op, off, _: j.cancel() if op == "flush" else None
        self.done(j, False)
        self.assertTrue(all(w.state == "cancelled" for w in j.outs), [w.state for w in j.outs])

    def test_15_cancel_in_full_check(self):
        t = self.make()
        j = self.job(t)

        def f(op, off, _):
            if j.outs and j.outs[0].state == "verifying" and off >= 64 * MB:
                j.cancel()
        FAULT[t[0]] = f
        self.done(j, False)
        self.assertNotEqual(j.outs[0].state, "done")
        self.assertIsNone(j.outs[0].result)

    def test_16_full_check_catches_corruption(self):
        """A bit in an unchanged area goes bad after comparing and before the full verify: it must be caught, and the
        block named."""
        t = self.make()
        done = []

        def f(op, off, file):
            if not done and off == 0 and op == "r" and j.outs and j.outs[1].state == "verifying":
                done.append(1)
                poke(file, 150 * MB)
        FAULT[t[1]] = f
        j = self.job(t)
        self.done(j, False)
        self.says(j.outs[1].error, "sync.full_check_failed")
        self.assertEqual(self.says(j.outs[1].error, "sync.bad_blocks")["blocks"].nums, (4,))
        self.assertIsNone(j.outs[0].error)
        self.says(j, "hash.differs", name="BLAKE3")

    def test_17_tail_interrupted_then_rerun(self):
        """Interrupted after writing the tail, before truncating back: a rerun must fix it automatically."""
        t = self.make()

        def f(op, off, _):
            if op == "size":
                raise broken()
        for x in t:
            FAULT[x] = f
        self.done(self.job(t), False)
        FAULT.clear()
        self.assertGreater(os.path.getsize(t[0]), len(self.new))
        self.done(self.job(t))
        self.assertTrue(self.same(t[0]))

    def test_18_source_untouched(self):
        t = self.make()
        os.chmod(self.p("src"), stat.S_IREAD)
        a = os.stat(self.p("src"))
        self.done(self.job(t))
        b = os.stat(self.p("src"))
        os.chmod(self.p("src"), stat.S_IWRITE)
        self.assertEqual((a.st_mtime_ns, a.st_size), (b.st_mtime_ns, b.st_size))
        self.assertTrue(self.same(self.p("src")))


class Manifests(Base):
    """The manifest a sync makes, the wording of results, and refusals before anything is written."""
    NAME = "sync2"

    def test_manifest_saved_and_correct(self):
        t = self.make()
        j = self.done(self.job(t))
        m, want = M.load(j.manifest_path), manifest_of(self.new, 64 * MB)
        self.assertTrue(m.same_content(want))
        name = os.path.basename(j.manifest_path)
        self.assertRegex(name, r"^CopyMend_manifest_%s_\d{8}\.txt$" % want.version)
        j2 = self.done(self.job([]))                        # same content: reused, not saved again
        self.assertEqual(j2.manifest_path, j.manifest_path)
        self.assertEqual(len(os.listdir(self.p("清單"))), 1)
        j3 = self.done(self.job([], part_size=96 * MB))     # different content: new name, no overwrite
        self.assertNotEqual(j3.manifest_path, j.manifest_path)
        self.assertTrue(M.load(j.manifest_path).same_content(want))

    def test_no_targets_builds_manifest(self):
        self.make(n=0)
        j = self.done(self.job([]))
        self.assertEqual((j.KIND, j.conclusion.key), ("manifest", "sync.manifest_made"))

    def test_dry_words(self):
        t = self.make(edits=())
        self.assertEqual(self.done(self.job(t, dry_run=True)).conclusion.key, "sync.compare_same")
        FAULT[t[0]] = lambda op, off, _: throw(broken()) if off == 64 * MB else None
        self.assertIn(self.done(self.job(t, dry_run=True), False).conclusion.key,
                      ("sync.compare_failed", "sync.compare_failed_because"))

    def test_tail_not_zero_refused(self):
        """If any extra byte is not 0, we did not leave it there: refuse and leave the file alone."""
        t = self.make(n=1)
        with open(t[0], "ab") as f:
            f.write(b"\0" * 3000 + b"\1" + b"\0" * 583)
        self.assertEqual(os.path.getsize(t[0]) % 4096, 0)
        before = read(t[0])
        self.assertEqual(self.done(self.job(t), False).fatal.key, "sync.target_size")
        self.assertTrue(read(t[0]) == before)

    def test_cancel_during_preflight_changes_nothing(self):
        t = self.make(n=1)
        with open(t[0], "ab") as f:
            f.write(b"\0" * 3584)
        before = read(t[0])
        j = self.job(t)
        FAULT[self.p("src")] = lambda op, off, _: j.cancel()
        self.done(j, False)
        self.assertTrue(read(t[0]) == before)

    def test_manifest_save_failure_is_reported(self):
        t = self.make(n=1)
        write(self.p("清單"), b"")                          # a file of the same name blocks the folder
        j = self.done(self.job(t), False)
        self.says(j.conclusion, "sync.manifest_not_saved")
        self.assertTrue(self.same(t[0]))

    def test_too_many_parts(self):
        with self.assertRaises(C.CopyError) as e:
            M.check_part_size(6 * 10 ** 12, C.GiB)
        self.assertEqual((e.exception.key, e.exception.params["need"]), ("manifest.too_many_pieces", 6))
        M.check_part_size(6 * 10 ** 12, 6 * C.GiB)

    def test_pool_limit(self):
        self.assertLessEqual(SyncJob("a", ["b"], "c", buffer_bytes=99 * C.GiB).pool.max * C.BLOCK, 2 * C.GiB)


class SmallTail(Base):
    """A target with a few zero bytes too many, below the size from which every target is sampled."""
    NAME = "tail"
    SIZES = (1, 100, 5000, 4096 * 5 + 7, 300_000, 9 * MB + 700)

    def longer(self, size, data=None):
        t = self.make(size, 1, ())
        return write(t[0], (self.old if data is None else data) + bytes(4096 - size % 4096))

    def test_the_same_file_is_cut(self):
        for size in self.SIZES:
            t = self.longer(size)
            self.done(self.job([t]))
            self.assertTrue(self.same(t), size)

    def test_a_few_changes_are_still_the_same_file(self):
        t = self.longer(9 * MB + 700)
        flip(t, 0, 3 * MB, 9 * MB + 600)
        self.done(self.job([t]))
        self.assertTrue(self.same(t))

    def test_another_file_is_not_cut(self):
        for size in self.SIZES[1:]:
            t = self.longer(size, rnd(size, 4321))
            before = read(t)
            for dry in (True, False):
                self.assertEqual(self.done(self.job([t], dry_run=dry), False).fatal.key, "sync.not_a_copy", size)
                self.assertTrue(read(t) == before, size)

    def test_small_files_of_the_same_length_are_not_sampled(self):
        t = self.make(300_000, 1, ())
        write(t[0], rnd(300_000, 4321))
        self.done(self.job(t))
        self.assertTrue(self.same(t[0]))

    def test_comparing_mentions_the_extra_bytes(self):
        for size, edits in ((9 * MB + 700, ()), (9 * MB + 700, ((5 * MB, 10),)), (65 * MB + 100, ())):
            t = self.longer(size)
            for off, _ in edits:
                flip(t, off)
            before, extra = read(t), 4096 - size % 4096
            j = self.done(self.job([t], dry_run=True))
            self.assertTrue(read(t) == before)
            self.assertEqual((j.conclusion.key, j.outs[0].extra, bool(j.outs[0].changed_bytes)),
                             ("sync.compare_different", extra, bool(edits)))
            self.says(j, "sync.tail_extra", bytes=C.commas(extra))
            self.silent(j, "sync.compare_same")

    def test_comparing_refuses_other_extra_bytes(self):
        t = self.longer(9 * MB + 700)
        flip(t, 9 * MB + 900)
        self.assertEqual(self.done(self.job([t], dry_run=True), False).fatal.key, "sync.target_size")


assert flip and unittest
if __name__ == "__main__":
    run_tests()
