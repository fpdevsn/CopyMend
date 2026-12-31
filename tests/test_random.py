# SPDX-License-Identifier: GPL-3.0-or-later
"""Random tests: repair (200 rounds) and restore in batches. Blocks are shrunk to 1 MiB.

On failure the seed is printed; set the environment variable COPYMEND_SEED to that seed to rerun only that round.
"""
import json
import os
import random
import shutil
import sys
import time
import unittest

import small                                                # noqa: F401  must come first
from helpers import *                                       # noqa: F401,F403
from helpers import (FAULT, HAS_RAR, M, PASSWORD, PY, Case, FaultFile, bad_sector, book, gone as unplugged, manifest_of, poke,
                     read, rnd, run_child, run_tests, said_deletable, stamp, tools, workdir, write)
from small import B
from engine import repair as RP
from engine import restore as RS
from engine.repair import RepairJob
from engine.restore import RestoreJob, partial_path

yes = lambda *_: True
ONLY = os.environ.get("COPYMEND_SEED")
START = int(time.time()) % 10 ** 7                          # different on every run
DOUBT = ("repair.ask.other_title", "repair.ask.unsure_title")


class Disk:
    """Fake faults for one file: unreadable blocks (fine once rewritten), and pressing cancel at the n-th access."""
    count = 0
    stop_at = None
    job = None

    def __init__(self, path, dead=(), gone_at=None):
        self.dead, self.gone_at = set(dead), gone_at
        FAULT[path] = self

    def __call__(self, op, off, _):
        Disk.count += 1
        if Disk.stop_at and Disk.count >= Disk.stop_at and Disk.job:
            Disk.job.cancel()
        if op == "r":
            if self.gone_at is not None and off >= self.gone_at * B:
                raise unplugged()
            if off // B in self.dead:
                raise bad_sector()
        elif op == "w":
            self.dead.discard(off // B)


def damage(r, data, n, p):
    """Damage some blocks at random: head, tail, a run, scattered. Returns (new content, damaged blocks)."""
    d, bad = bytearray(data), set()
    kind = r.random()
    if kind < 0.2:
        bad |= set(range(r.randint(1, n)))
    elif kind < 0.5:
        bad |= set(range(n - r.randint(1, n), n))
    elif kind < 0.65:
        a = r.randrange(n)
        bad |= set(range(a, min(n, a + r.randint(1, 5))))
    bad |= {i for i in range(n) if r.random() < p}
    for i in bad:
        a, b = i * B, min(len(d), (i + 1) * B)
        how = r.random()
        if how < 0.6:
            d[r.randrange(a, b)] ^= 1 << r.randrange(8)
        elif how < 0.8:
            d[a:b] = bytes(b - a)
        else:
            d[a:b] = r.randbytes(b - a)
    return bytes(d), bad


class Repair(Case):
    NAME = "random_repair"
    ROUNDS = 50

    def one(self, seed):
        r = random.Random(seed)
        FAULT.clear()
        Disk.job = Disk.stop_at = None
        shutil.rmtree(self.d)
        os.makedirs(self.d)
        n = r.randint(2, 12)
        size = (n - 1) * B + r.choice((B, 1, 700, 4096, 5000, B - 1))
        data = bytearray(rnd(size, seed))
        if r.random() < 0.15:                               # the file itself has a whole block of zeros
            z = r.randrange(n)
            data[z * B:(z + 1) * B] = bytes(min(B, size - z * B))
        data = bytes(data)
        man = manifest_of(data, r.randint(1, 4) * B)
        want = [data[i * B:(i + 1) * B] for i in range(n)]
        cut = lambda d: [d[i * B:(i + 1) * B] for i in range(n)]

        # the file to repair
        body, _ = damage(r, data, n, 0.1)
        x = r.random()
        if x < 0.3:
            body = body[:r.randrange(size)]
        elif x < 0.38:
            body += r.randbytes(r.randint(1, 3 * B))
        t = write(self.p("t"), body)
        dead = {i for i in range(n) if r.random() < 0.08 and i * B < len(body)}     # no bad sectors where nothing exists yet
        if r.random() < 0.3:                                # head, tail, or both unreadable
            dead |= {i for i in r.choice(((0,), (n - 1,), (0, n - 1))) if i * B < len(body)}
        disk = Disk(t, dead)

        # sources: copies or sets of raw piece files, each with its own damage
        sources, good = [], set()
        for k in range(r.randint(1, 3)):
            sb, _ = damage(r, data, n, 0.25)
            sdead = {i for i in range(n) if r.random() < 0.15}
            if r.random() < 0.6:
                if r.random() < 0.2:
                    sb = sb[:r.randrange(1, size)]
                gone = r.randrange(n) if r.random() < 0.1 else None
                p = write(self.p("s%d" % k), sb)
                Disk(p, sdead, gone)
                sources.append(p)
                have = {i for i in range(n) if cut(sb)[i] == want[i] and i not in sdead and (gone is None or i < gone)}
            else:
                d, have = self.folder("parts%d" % k), set()
                sources.append(d)
                for q, (off, ln, _, _) in enumerate(man.parts):
                    if r.random() < 0.25:
                        continue
                    p, bs = write(os.path.join(d, "x.%03d" % (q + 1)), sb[off:off + ln]), man.part_blocks(q)
                    Disk(p, {i - bs[0] for i in bs if i in sdead})
                    have |= {i for i in bs if cut(sb)[i] == want[i] and i not in sdead}
            good |= have
        files = [os.path.join(b, f) for b, _, fs in os.walk(self.d) for f in fs if os.path.join(b, f) != t]
        stamps = {f: stamp(f) for f in files}
        full = (body + bytes(max(0, size - len(body))))[:size]      # expected after resizing, before writing
        before = cut(full)
        fine = {i for i in range(n) if before[i] == want[i] and i not in dead}

        def look(done):
            now = read(t)
            if done:
                self.assertEqual(len(now), size)
            for i in range(n):
                a = now[i * B:min(size, (i + 1) * B)]
                b = before[i][:len(a)]                      # after a cancel the file may not be extended yet
                if i in fine and (i + 1) * B <= len(body):
                    self.assertTrue(a == want[i], "good block %d changed" % i)
                elif i not in good:
                    self.assertTrue(a == b, "block %d changed although no source has it" % i)
                elif done and i not in fine:
                    self.assertTrue(a == want[i], "block %d was not repaired although a good source exists" % i)
                else:
                    self.assertTrue(a == b or a == want[i], "block %d is neither as before nor correct" % i)
            for f, s in stamps.items():
                self.assertEqual(stamp(f), s, "a source was changed")

        def run(src, result=None, confirm=yes):
            j = RepairJob(man, t, src, book(), tools(), result, confirm)
            Disk.job, Disk.count = j, 0
            j.run()
            self.assertEqual(j.pool.in_use(), 0, "not all blocks were returned")
            return j

        # neither head nor tail matches: must ask first; if refused (or nobody to ask), not one byte changes
        whole = lambda i: i in fine and min(size, (i + 1) * B) <= len(body)
        doubt, asked = not whole(0) and not whole(n - 1), []
        if doubt or r.random() < 0.2:
            old = stamp(t)
            j = run(sources, confirm=lambda k, title, x: title.key not in DOUBT or asked.append(title) or False)
            self.assertEqual(len(asked), int(doubt), "ask only when both ends do not match, and only once")
            if doubt:
                self.doubts += 1
                self.assertFalse(j.ok())
                self.assertIsNone(j.result)
                self.assertEqual(stamp(t), old, "the file was changed without consent")
                run(sources, confirm=None)
                self.assertEqual(stamp(t), old, "the file was changed although nobody could be asked")
            else:                                           # it did not ask and ran normally: restore the original and go on
                write(t, body)
                disk.dead = set(dead)

        # after the check, before opening for write, swap in a new version with the same mtime: even with every
        # question accepted, it must refuse and write nothing at all
        if len(body) >= B and r.random() < 0.4:
            new = bytearray(body)
            for i in {0, r.randrange(len(body)), len(body) - 1}:
                new[i] ^= 1 + r.randrange(255)
            sources_of, did = RP.Sources, []

            def swap(*a, **k):
                s = os.stat(t)
                write(t, new)
                os.utime(t, ns=(s.st_atime_ns, s.st_mtime_ns))
                disk.dead = set()                           # rewritten, so unreadable spots are readable again
                did.append(stamp(t))
                return sources_of(*a, **k)
            RP.Sources = swap
            try:
                j = run(sources)
            finally:
                RP.Sources = sources_of
            if did:                                         # not reached when the file was already intact
                self.swaps += 1
                self.assertEqual(j.fatal.key, "repair.changed_since_check", j.report())
                self.assertIsNone(j.result)
                self.assertEqual(stamp(t), did[0], "written although the file had been replaced")
            write(t, body)
            disk.dead = set(dead)

        if r.random() < 0.35:
            Disk.stop_at = r.randint(1, 8 * n)
            j = run(sources)
            Disk.stop_at = None
            if j.cancelled:
                self.cancels += 1
                self.assertFalse(j.ok())
                self.assertEqual(j.conclusion.key, "job.cancelled")
                self.assertIsNone(j.result)
                look(False)
        j = run(sources)
        look(True)
        now = cut(read(t))
        left = [i for i in range(n) if now[i] != want[i] or i in disk.dead]
        self.assertEqual(j.remaining, left, j.report())
        self.assertEqual(j.missing_parts, sorted({man.part_of(i) + 1 for i in left}))
        self.assertEqual(j.ok(), not left, j.report())
        self.assertEqual(j.conclusion.key in ("repair.done", "repair.not_needed"), not left, j.conclusion)
        if left:                                            # add a good source, then continue
            self.says(j.conclusion, "repair.incomplete", count=len(left))
            self.partial += 1
            j2 = run([write(self.p("full"), data)], j.result)
            self.says(j2, "repair.using_last_check")
            self.assertTrue(j2.ok(), j2.report())
            self.assertTrue(read(t) == data)

    def rounds(self, k):
        self.cancels = self.partial = self.doubts = self.swaps = 0
        for s in [int(ONLY)] if ONLY else range(START * 4 + k * 10 ** 9, START * 4 + k * 10 ** 9 + self.ROUNDS):
            try:
                self.one(s)
            except BaseException:
                print("\nseed %d" % s, flush=True)
                raise
        print("(%d rounds: %d cancelled midway, %d completed later, %d with doubtful ends, %d replaced after the check)" % (
            self.ROUNDS, self.cancels, self.partial, self.doubts, self.swaps), end=" ")
        if not ONLY:
            self.assertGreater(self.doubts, 0)
            self.assertGreater(self.swaps, 0)

    def test_repair_1(self):
        self.rounds(1)

    def test_repair_2(self):
        self.rounds(2)

    def test_repair_3(self):
        self.rounds(3)

    def test_repair_4(self):
        self.rounds(4)


# ───────────────────────── Restore in batches ─────────────────────────

SIZE = 15 * B + 700
PARTS = 8
FORMATS = ("", ".rar") if HAS_RAR else ("",)


class Restore(Case):
    NAME = "random_restore"
    ROUNDS = 12
    stock = None

    def setUp(self):
        super().setUp()
        self.data = rnd(SIZE, 77)
        self.man = manifest_of(self.data, 2 * B)
        if Restore.stock is None:                           # make one set in each format, then just copy
            d = os.path.join(workdir(self.NAME), "共用")
            os.makedirs(d, exist_ok=True)
            for n in range(1, PARTS + 1):
                off, size = self.man.parts[n - 1][:2]
                write(os.path.join(d, "x.%03d" % n), self.data[off:off + size])
                if not HAS_RAR:
                    continue
                c = tools().create(os.path.join(d, "x.%03d.rar" % n), n, 5, PASSWORD)
                c.write(memoryview(self.data)[off:off + size])
                c.finish()
            Restore.stock = d

    def put(self, r, n, hurt):
        ext = r.choice(FORMATS)
        d = bytearray(read(os.path.join(Restore.stock, "x.%03d%s" % (n, ext))))
        if hurt:
            how = r.random()
            if how < 0.6:
                d[r.randrange(len(d))] ^= 1 << r.randrange(8)
            elif how < 0.8:
                d = d[:r.randrange(1, len(d))]
            else:
                d += b"extra"
        write(os.path.join(self.p("雲端"), "x.%03d%s" % (n, ext)), d)

    def extra(self, r, n):
        """Add a file with the same number but wrong content; it sorts before the right one sometimes, after it others."""
        off, size = self.man.parts[n - 1][:2]
        d = bytearray(self.data[off:off + size])
        d[r.randrange(size)] ^= 1
        write(os.path.join(self.p("雲端"), "%s.%03d" % (r.choice("az"), n)), d)

    def one(self, seed):
        r = random.Random(seed)
        shutil.rmtree(self.d)
        self.folder("還原")
        write(self.p("m.txt"), self.man.to_bytes())
        out, alive = self.p("還原", "新檔"), set(range(1, PARTS + 1))

        def batch(nums, hurt, wild):
            shutil.rmtree(self.p("雲端"), ignore_errors=True)
            self.folder("雲端")
            double = set()
            for n in nums:
                self.put(r, n, r.random() < hurt)
                if wild and r.random() < 0.2:
                    self.extra(r, n)
                    double.add(n)
            self.doubles += len(double)
            how = r.random() if wild else 1
            FAULT.clear()
            if how < 0.4:                                   # the whole process vanishes at the k-th access
                p = run_child([PY, os.path.abspath(__file__), "--child", self.d, str(r.randint(1, 45))], 100)
                text = p.stdout.decode("utf-8", "replace")
                self.assertIn(p.returncode, (0, 77), text + p.stderr.decode("utf-8", "replace"))
                self.kills += p.returncode == 77
                said, deletable = json.loads(text.splitlines()[-1]) if p.returncode == 0 else ("", [])
            else:
                j = RestoreJob(self.man, [self.p("雲端")], out, book(), tools(), yes)
                stop, lie, seen = r.randint(1, 45), r.randint(1, 6), [0, 0]

                def f(op, off, file):
                    seen[0] += 1
                    if how < 0.55 and seen[0] == stop:
                        j.cancel()
                    if how >= 0.55 and how < 0.75 and op == "w":
                        seen[1] += 1
                        if seen[1] == lie:                  # what reaches the disk will differ
                            lies.append(off)
                    if op != "w" and lies and wild:
                        poke(file, lies.pop() + 5)
                lies = []
                FAULT[partial_path(out)] = f
                j.run()
                FAULT.clear()
                self.assertEqual(j.pool.in_use(), 0)
                said, deletable = j.report(), said_deletable(j)
                self.assertEqual(j.ok(), os.path.exists(out), said)
            gone = set(deletable)
            self.assertLessEqual(gone, set(nums), "a piece called deletable is not in this batch")
            self.assertFalse(gone & double, "two files with the same number, but called deletable")
            self.said += len(gone)
            if gone:                                        # if it says delete, those parts in .partial must be exact
                now = read(partial_path(out))
                for n in gone:
                    off, size = self.man.parts[n - 1][:2]
                    self.assertTrue(now[off:off + size] == self.data[off:off + size], "piece %03d was called deletable, but its content is wrong" % n)
            keep = {n for n in gone if r.random() < 0.3}    # most are really deleted and gone; some are kept and come back
            self.kept += len(keep)
            alive.difference_update(gone - keep)
            return said

        def rot():
            """Between batches, finished blocks in .partial go bad. Deleted piece files must be downloaded again."""
            prog = RS._Progress(RS.progress_path(out), self.man)
            if not os.path.exists(partial_path(out)) or prog.load() != "ok" or not prog.done:
                return
            p, done = partial_path(out), sorted(prog.done)
            s = os.stat(p)
            with open(p, "r+b") as f:
                for i in r.sample(done, r.randint(1, min(3, len(done)))):
                    at = i * B + r.randrange(self.man.block_len(i))
                    f.seek(at)
                    c = f.read(1)
                    f.seek(at)
                    f.write(bytes([c[0] ^ 1]))
                    alive.add(self.man.part_of(i) + 1)
                    self.rots += 1
            if r.random() < 0.5:
                os.utime(p, ns=(s.st_atime_ns, s.st_mtime_ns))

        for _ in range(r.randint(3, 9)):
            if os.path.exists(out) or not alive:
                break
            batch(r.sample(sorted(alive), r.randint(1, min(4, len(alive)))), 0.3, True)
            if r.random() < 0.4:
                rot()
        for _ in range(3):
            if os.path.exists(out):
                break
            text = batch(sorted(alive), 0, False)
        self.assertTrue(os.path.exists(out), "the remaining pieces are not enough to restore:\n" + str(text if not os.path.exists(out) else ""))
        self.assertTrue(read(out) == self.data)

    def rounds(self, k):
        self.kills = self.said = self.doubles = self.kept = self.rots = 0
        for s in [int(ONLY)] if ONLY else range(START * 4 + k * 10 ** 9, START * 4 + k * 10 ** 9 + self.ROUNDS):
            try:
                self.one(s)
            except BaseException:
                print("\nseed %d" % s, flush=True)
                raise
        print("(%d rounds: killed %d times, %d pieces called deletable, %d of them kept, %d spots went bad, %d double numbers)" % (
            self.ROUNDS, self.kills, self.said, self.kept, self.rots, self.doubles), end=" ")
        if not ONLY:
            self.assertGreater(self.kills, 0)
            self.assertGreater(self.said, self.ROUNDS)
            self.assertGreater(min(self.doubles, self.kept, self.rots), 0)

    def test_restore_1(self):
        self.rounds(5)

    def test_restore_2(self):
        self.rounds(6)

    def test_restore_3(self):
        self.rounds(7)

    def test_restore_4(self):
        self.rounds(8)


def child(d, k):
    """Restore one batch; the whole process vanishes at the k-th access (read, write, save progress, rename)."""
    left = [k]

    def tick(*_):
        left[0] -= 1
        if left[0] == 0:
            os._exit(77)
    j = RestoreJob(M.load(os.path.join(d, "m.txt")), [os.path.join(d, "雲端")], os.path.join(d, "還原", "新檔"), book(),
                   tools(), yes)
    FAULT[partial_path(j.out)] = tick
    save, rename = RS.atomic.write_json, os.rename

    def write_json(*a, **kw):
        tick()
        save(*a, **kw)
        tick()

    def ren(*a):
        tick()
        rename(*a)
        tick()
    RS.atomic.write_json, os.rename = write_json, ren
    j.run()
    print(json.dumps([j.report(), said_deletable(j)]))


assert unittest and FaultFile
if __name__ == "__main__":
    if sys.argv[1:2] == ["--child"]:
        child(sys.argv[2], int(sys.argv[3]))
        sys.exit(0)
    run_tests(600)
