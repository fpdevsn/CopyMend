# SPDX-License-Identifier: GPL-3.0-or-later
"""Restore guards: SpotCheck (an unfinished spot check never says all is intact), BatchConfirm (confirm each batch by
rereading), UnknownPartial (never take over a .partial of unknown origin without asking). Blocks are shrunk to 1 MiB."""
import functools
import json
import os
import shutil
import sys
import unittest

import small                                                # noqa: F401  must come first
from helpers import *                                       # noqa: F401,F403
from helpers import (C, FAULT, HAS_RAR, PASSWORD, PY, ROOT, UNRAR, Case, FaultFile, Stuck, bad_sector, book, broken, flip, manifest_of,
                     needs_rar, poke, read, rnd, run_child, run_tests, said_deletable, stamp, throw, tools, write)
from small import B
from engine import rar as R
from engine import restore as RS
from engine.repair import RepairJob
from engine.restore import RestoreJob, SpotCheckJob, partial_path, progress_path

SIZE = 11 * B + 700                                         # 2 blocks per part: 6 parts in all, the last one is 1 MiB + 700
DATA = rnd(SIZE, 91)
MAN = manifest_of(DATA, 2 * B)
yes = lambda *_: True


def part(n):
    off, size = MAN.parts[n - 1][:2]
    return DATA[off:off + size]


def make_rar(path, n, data=None):
    c = tools().create(path, n, 5, PASSWORD)
    c.write(memoryview(part(n) if data is None else data))
    c.finish()
    return path


def may_delete(job):
    """Part numbers the conclusion says may be deleted; nothing else may say so."""
    t = job.conclusion.find("restore.deletable")
    found = list(t.params["pieces"].nums) if t else []
    assert found == said_deletable(job) == sorted(job.deletable), (found, said_deletable(job), job.deletable)
    return found


class Base(Case):
    def setUp(self):
        super().setUp()
        self.src = self.folder("雲端")
        self.out = os.path.join(self.folder("還原"), "新檔")
        self.part, self.prog = partial_path(self.out), progress_path(self.out)

    def raw(self, n, data=None, folder="雲端", name="x"):
        return write(os.path.join(self.folder(folder), "%s.%03d" % (name, n)), part(n) if data is None else data)

    def spot(self, paths=None, ok=True, tl=None, bk=None):
        return self.done(SpotCheckJob(MAN, paths or [self.src], bk or book(), tl or tools()), ok)

    def job(self, sources=None, confirm=yes, out=None):
        return RestoreJob(MAN, sources or [self.src], out or self.out, book(), tools(), confirm)

    def restore(self, ok=True, **k):
        return self.done(self.job(**k), ok)


class SpotCheck(Base):
    NAME = "spot"

    def problems(self, j):
        return [(a, t) for a, t, lv in j.rows if lv != "ok"]

    def not_all_good(self, j, *keys):
        self.silent(j, "spot.all_intact")
        self.assertEqual(j.conclusion_level, "bad")
        self.assertTrue(any(t.has(k) for _, t in self.problems(j) for k in keys), (keys, self.problems(j)))

    def test_wrong_lengths(self):
        for n, change in ((6, lambda d: d + b"\0" * 9), (1, lambda d: d + b"x"), (2, lambda d: d[:-1]), (3, lambda d: d[:5]),
                          (6, lambda d: d[:-700])):
            shutil.rmtree(self.src)
            self.raw(4)
            self.raw(n, change(part(n)))
            j = self.spot(ok=False)
            self.assertEqual(len(self.problems(j)), 1, (n, j.rows))
            self.not_all_good(j, "spot.wrong_length", "spot.too_long")
            self.says(self.problems(j)[0][0], "name.piece", piece="%03d" % n)

    @needs_rar
    def test_rar_with_extra_data(self):
        make_rar(os.path.join(self.src, "x.001.rar"), 1)
        self.says(self.spot().conclusion, "spot.all_intact", count=1)
        make_rar(os.path.join(self.src, "x.006.rar"), 6, part(6) + b"more")
        self.not_all_good(self.spot(ok=False), "spot.too_long")

    def test_locked_file_is_listed(self):
        self.raw(1)
        f = FaultFile(self.raw(2), True)                    # opened exclusively: others cannot read it
        try:
            j = self.spot(ok=False)
        finally:
            f.close()
        self.not_all_good(j, "spot.unreadable")

    def test_unknown_file_chosen_by_user(self):
        good, odd = self.raw(1), write(self.p("雲端", "照片.jpg"), b"x" * 5000)
        j = self.spot([good, odd], ok=False)
        self.not_all_good(j, "spot.not_a_piece")
        self.assertNotIn("照片", j.report())                 # no file names in the report

    def test_unrelated_files_are_mentioned(self):
        self.raw(1)
        write(self.p("雲端", "照片.jpg"), b"x" * 5000)
        write(self.p("雲端", "說明.txt"), b"x")
        write(self.p("雲端", "x.md5"), b"")
        j = self.spot()
        self.says(j.conclusion, "spot.all_intact", count=1)
        self.says(j.conclusion, "spot.others", count=2)

    def test_read_error_in_the_middle(self):
        self.raw(1)
        FAULT[self.raw(2)] = lambda op, off, _: throw(bad_sector()) if off >= B else None
        self.not_all_good(self.spot(ok=False), "spot.dead_blocks", "spot.interrupted")

    def test_repair_and_restore_mention_unreadable_sources(self):
        for n in range(1, 7):
            self.raw(n)
        f = FaultFile(self.p("雲端", "x.002"), True)
        try:
            j = self.restore(False)
            self.says(j, "sources.unreadable", count=1)
            bad = write(self.p("bad"), DATA)
            flip(bad, 5)
            j = self.done(RepairJob(MAN, bad, [self.src], book(), tools()))
            self.says(j, "sources.unreadable", count=1)
        finally:
            f.close()

    @needs_rar
    def test_password_text(self):
        """When the password does not open it, say that the content was not checked, and nothing about its state."""
        p = make_rar(os.path.join(self.src, "x.001.rar"), 1)
        a = self.spot(ok=False, bk=book("wrong"))
        self.assertEqual([t.key for _, t in self.problems(a)], ["spot.wrong_password"])
        b = self.done(RestoreJob(MAN, [p], self.out, book("wrong"), tools(), yes), False)
        self.says(b, "fill.wrong_password")
        self.silent(b, "fill.download_again", "verdict_tip.damaged")


class BatchConfirm(Base):
    NAME = "batch"

    def test_says_what_can_be_deleted(self):
        for n in (1, 2, 3):
            self.raw(n)
        j = self.restore(False)
        self.assertEqual(may_delete(j), [1, 2, 3])
        for n in (1, 2, 3):
            os.remove(self.raw(n))
        for n in (4, 5, 6):
            self.raw(n)
        j = self.restore()
        self.assertEqual(j.conclusion.key, "restore.done")
        self.assertTrue(read(self.out) == DATA)

    def test_incomplete_part_is_not_deletable(self):
        self.raw(1)
        d = bytearray(part(2))
        d[7] ^= 1
        self.raw(2, bytes(d))                               # half of part 2 is bad
        j = self.restore(False)
        self.assertEqual(may_delete(j), [1], j.conclusion)
        self.assertEqual(j.missing_parts, [2, 3, 4, 5, 6])

    def test_lying_write_is_caught_in_the_same_batch(self):
        for n in (1, 2, 3):
            self.raw(n)
        orig = FaultFile.pwrite

        def lie(f, addr, n, off):                           # reports success but writes something else
            orig(f, addr, n, off)
            if off == 3 * B:
                poke(f, off + 99)
        FaultFile.pwrite = lie
        try:
            j = self.restore(False)
        finally:
            FaultFile.pwrite = orig
        self.assertEqual(may_delete(j), [1, 3], j.conclusion)
        self.assertEqual(j.conclusion_level, "bad")
        self.assertEqual(self.says(j.conclusion, "restore.written_wrong")["pieces"].nums, (2,))
        self.assertGreater(len(j.conclusion.parts), 1)
        self.assertEqual(j.conclusion, "\n".join(j.conclusion.parts))
        for line in j.conclusion.parts:                     # the bad part and "may delete" must not share a line
            self.assertFalse(line.has("restore.written_wrong") and line.has("restore.deletable"), line)
        self.assertEqual(j.brief.key, "restore.brief_bad")  # the bottom line cannot fit the full explanation
        j = self.restore(False)                             # piece files are still there: just run again
        self.assertEqual(may_delete(j), [1, 2, 3])
        self.assertEqual(j.new_blocks, [3])
        self.assertTrue(read(self.part)[:6 * B] == DATA[:6 * B])

    def test_cancel_before_confirmed(self):
        for n in (1, 2, 3):
            self.raw(n)
        for where in ("write", "reread", "full"):
            if where == "full":
                for n in range(1, 7):
                    self.raw(n)
            j = self.job()

            def f(op, off, _):
                if where == "write" and op == "w" and off == 2 * B or where == "reread" and op == "r" and off == 2 * B or \
                        where == "full" and j.phase == "full_reread" and off == 5 * B:
                    j.cancel()
            FAULT[self.part] = f
            self.done(j, False)
            self.assertTrue(j.cancelled, where)
            self.says(j.conclusion, "restore.keep_pieces")
            self.silent(j, "restore.deletable")
        FAULT.clear()
        self.restore()
        self.assertTrue(read(self.out) == DATA)

    def test_error_before_confirmed(self):
        self.raw(1)
        FAULT[self.part] = lambda op, off, _: throw(broken()) if op == "w" else None
        j = self.restore(False)
        self.says(j.conclusion, "restore.keep_pieces")

    def test_copy_source_does_not_mention_deleting(self):
        half = write(self.p("half"), DATA[:5 * B])
        self.raw(4)
        for src in ([half], [half, self.src]):
            j = self.restore(False, sources=src)
            self.silent(j, "restore.deletable")

    def test_complete_batch_goes_straight_to_the_full_read(self):
        for n in range(1, 7):
            self.raw(n)
        j = self.job()
        seen, orig = [], j.begin
        j.begin = lambda phase, total: (seen.append(phase), orig(phase, total))
        self.done(j)
        self.assertEqual(seen, ["identifying", "restoring", "full_reread"])

    def test_progress_without_confirmed_list(self):
        """A progress file that does not say which blocks were confirmed can be resumed; they count as not confirmed."""
        self.raw(4)
        write(self.part, DATA[:4 * B] + bytes(SIZE - 4 * B))
        flip(self.part, B + 5)                              # recorded as done, but actually bad on disk
        write(self.prog, json.dumps({"blake3": MAN.blake3, "blocks": MAN.nblocks, "done": "0f00"}).encode())
        j = self.restore(False, confirm=None)
        self.assertEqual(j.recovered, 3)                    # pre-resume spot check clears the done mark
        self.assertEqual(may_delete(j), [4])
        self.assertEqual(self.says(j, "restore.sample_bad")["pieces"].nums, (1,))
        self.assertIn(1, j.remaining)
        self.assertEqual(j.missing_parts, [1, 3, 5, 6])

    @needs_rar
    def test_wrong_number_in_name_is_not_deletable(self):
        """If the number in the outer file name does not match the content, the user would delete the wrong file:
        never say it may be deleted."""
        self.raw(1)
        make_rar(os.path.join(self.src, "x.002.rar"), 3)    # named 002, but holds part 3
        j = self.restore(False)
        self.assertEqual(may_delete(j), [1], j.conclusion)
        self.says(j, "restore.odd_names", count=1)

    def test_killed_while_confirming(self):
        """Killed during the reread: a rerun resumes and rereads the unconfirmed ones together."""
        for n in (1, 2, 3):
            self.raw(n)
        write(self.p("m.txt"), MAN.to_bytes())
        r = run_child([PY, os.path.abspath(__file__), "--die", self.d], 60)
        self.assertEqual(r.returncode, 77, r.stdout.decode("utf-8", "replace") + r.stderr.decode("utf-8", "replace"))
        j = self.restore(False, confirm=None)
        self.assertEqual((j.recovered, j.new_blocks), (6, []))
        self.assertEqual(may_delete(j), [1, 2, 3])
        for n in (4, 5, 6):
            self.raw(n)
        self.restore(confirm=None)
        self.assertTrue(read(self.out) == DATA)


def die(d):
    """Child process: the whole process vanishes when the confirming reread reaches block 3."""
    from engine import manifest as M
    j = RestoreJob(M.load(os.path.join(d, "m.txt")), [os.path.join(d, "雲端")], os.path.join(d, "還原", "新檔"), book(),
                   tools(), None)
    wrote = []

    def f(op, off, _):
        if op == "w":
            wrote.append(off)
        elif op == "r" and len(wrote) == 6 and off == 3 * B:
            os._exit(77)
    FAULT[partial_path(j.out)] = f
    j.run()
    print(j.report())


class UnknownPartial(Base):
    NAME = "unknown"

    def test_unknown_partial_is_not_touched(self):
        self.raw(1)
        for body in (b"my own file" * 1000, DATA, DATA + b"tail", bytes(SIZE)):
            write(self.part, body)
            before, attr, asked = stamp(self.part), os.stat(self.part).st_file_attributes, []
            for confirm in (None, lambda k, t, x: asked.append((k, x)) or False):
                j = self.restore(False, confirm=confirm)
                self.assertEqual(stamp(self.part), before)
                self.assertEqual(os.stat(self.part).st_file_attributes, attr)       # not turned into a sparse file
                self.assertFalse(os.path.exists(self.prog))
                self.assertFalse(os.path.exists(self.out))
            self.assertEqual(asked[0][0], "danger")
            self.says(asked[0][1], "restore.ask.partial", bytes=C.commas(len(body)))
            self.says(asked[0][1], "restore.ask.partial_effect", bytes=C.commas(SIZE))
            self.says(asked[0][1], "restore.ask.partial_yours")

    def test_length_differs_from_progress(self):
        self.raw(1)
        self.restore(False)
        with open(self.part, "ab") as f:
            f.write(b"x" * 5000)
        before = stamp(self.part)
        self.restore(False, confirm=None)
        self.assertEqual(stamp(self.part), before)

    def test_take_over_after_consent(self):
        for n in range(3, 7):
            self.raw(n)
        write(self.part, DATA[:4 * B] + b"garbage" * 999)
        j = self.restore(confirm=yes)
        self.assertEqual(j.recovered, 4)
        self.assertTrue(read(self.out) == DATA)

    def test_usable_progress_continues_without_asking(self):
        self.raw(1)
        self.restore(False)
        asked = []
        for n in range(2, 7):
            self.raw(n)
        self.restore(confirm=lambda *a: asked.append(a) or False)
        self.assertEqual(asked, [])
        self.assertTrue(read(self.out) == DATA)

    def test_leftover_progress_without_partial(self):
        """Only a progress file left and no .partial (even if it is for another version): just start over."""
        write(self.prog, json.dumps({"blake3": "0" * 64, "blocks": 3, "done": "07"}).encode())
        for n in range(1, 7):
            self.raw(n)
        self.restore(confirm=None)
        self.assertTrue(read(self.out) == DATA)
        self.assertEqual(os.listdir(self.p("還原")), ["新檔"])

    def test_padding_keeps_what_was_there(self):
        """The zero padding rule applies to restore too: without sparse file support, padding must not clear the content
        that was taken over."""
        body = bytearray(DATA)
        for i in (2, 3):
            body[i * B + 9] ^= 1                            # one bit off, and no source can fill it
        body[6 * B:] = bytes(SIZE - 6 * B)
        write(self.part, body)
        self.raw(5)
        orig = RS.winfile.set_sparse
        RS.winfile.set_sparse = lambda *a: False
        try:
            body2 = bytes(body[:2 * B]) + bytes(body[2 * B:4 * B]) + bytes(SIZE - 4 * B)
            write(self.part, body2)
            j = self.restore(False)
        finally:
            RS.winfile.set_sparse = orig
        self.assertTrue(read(self.part)[2 * B:4 * B] == body2[2 * B:4 * B], "a block without any source was set to zeros")
        self.assertIn(8, j.new_blocks)


class RecoverScript(Base):
    """Recovery script: says "may delete" only after rereading what it wrote; never takes over a .partial of unknown
    origin without asking; truncates only after verification matches."""
    NAME = "recover"

    def run_script(self, answers="", folder=None, patch=""):
        m = write(self.p("清單.txt"), MAN.to_bytes())
        d = self.folder("腳本")
        with open(os.path.join(ROOT, "recover.py"), encoding="utf-8") as f:
            code = f.read()
        s = os.path.join(d, "recover.py")
        with open(s, "w", encoding="utf-8") as f:
            f.write(code.replace('if __name__ == "__main__":', patch + '\nif __name__ == "__main__":'))
        if HAS_RAR:
            shutil.copy(UNRAR, d)
        r = run_child([PY, "-I", "-S", "-X", "utf8", s, m, folder or self.src, self.out], 60, input=answers.encode())
        return r.returncode, r.stdout.decode("utf-8", "replace") + r.stderr.decode("utf-8", "replace")

    def test_confirms_each_part(self):
        self.raw(1)
        self.raw(2)
        rc, out = self.run_script()
        self.assertEqual(rc, 1, out)
        for n in (1, 2):
            self.assertRegex(out, r"Piece %03d:.*can be deleted: x\.%03d" % (n, n))       # names the files directly
        self.assertNotRegex(out, r"Piece 003:.*can be deleted")

    def test_lying_write_is_caught(self):
        self.raw(1)
        self.raw(2)
        patch = ("_old = copy_part\n"
                 "def copy_part(kind, path, out, off, *a, **k):\n"
                 "    ok = _old(kind, path, out, off, *a, **k)\n"
                 "    if off == 0:\n        out.seek(5); c = out.read(1); out.seek(5); out.write(bytes([c[0] ^ 1]))\n"
                 "    return ok\n")
        rc, out = self.run_script(patch=patch)
        self.assertEqual(rc, 1, out)
        self.assertNotRegex(out, r"can be deleted: x\.001")
        self.assertRegex(out, r"Piece 002:.*can be deleted: x\.002")
        self.assertRegex(out, r"Piece 001:.*wrong. Keep the piece file")

    def test_unknown_partial(self):
        for n in range(1, 7):
            self.raw(n)
        write(self.part, b"my own file" * 1000)
        before = stamp(self.part)
        for answers in ("", "\n", "n\n"):
            rc, out = self.run_script(answers)
            self.assertNotEqual(rc, 0, out)
            self.assertEqual(stamp(self.part), before)
        rc, out = self.run_script("y\n")
        self.assertEqual(rc, 0, out)
        self.assertTrue(read(self.out) == DATA)

    def test_own_partial_continues(self):
        self.raw(1)
        self.assertEqual(self.run_script()[0], 1)
        for n in range(2, 7):
            self.raw(n)
        rc, out = self.run_script()
        self.assertEqual(rc, 0, out)
        self.assertTrue(read(self.out) == DATA)
        os.rename(self.out, self.part)                      # all correct, just longer: truncate only after verifying
        with open(self.part, "ab") as f:
            f.write(b"extra")
        self.assertEqual(self.run_script()[0], 0)
        self.assertTrue(read(self.out) == DATA)

    def test_empty_partial_continues(self):
        for n in range(1, 7):
            self.raw(n)
        write(self.part, b"")
        self.assertEqual(self.run_script()[0], 0)

    def test_truncate_only_after_md5_matches(self):
        """When the whole-file MD5 does not match, the file must not be truncated first."""
        body = DATA + b"keep me"
        write(self.part, body)
        patch = "_rm = read_manifest\ndef read_manifest(p):\n    a, b, c = _rm(p)\n    return a, '0' * 32, c\n"
        rc, out = self.run_script(patch=patch)
        self.assertEqual(rc, 2, out)
        self.assertTrue(read(self.part) == body)

    def test_bad_part_does_not_overwrite_existing_content(self):
        """Where .partial already has content, a piece file overwrites it only after being proven correct."""
        self.raw(1)
        self.assertEqual(self.run_script()[0], 1)
        with open(self.part, "r+b") as f:                   # half of part 2 is good (e.g. left by the main program midway)
            f.seek(2 * B)
            f.write(DATA[2 * B:3 * B])
        d = bytearray(part(2))
        d[3] ^= 1
        self.raw(2, bytes(d))
        self.assertEqual(self.run_script()[0], 1)
        self.assertTrue(read(self.part)[2 * B:3 * B] == DATA[2 * B:3 * B])


SEVERAL = "restore.several_files"


def attributes(path):
    return os.stat(path).st_file_attributes


class RereadBeforeDelete(Base):
    NAME = "reread"

    def setUp(self):
        super().setUp()
        old = getattr(RS, "SAMPLES", None)                  # sample only the ends, not the bad middle block
        RS.SAMPLES = 2
        self.addCleanup(setattr, RS, "SAMPLES", old)

    def hurt(self, i):
        """A finished block in .partial goes bad later, with the modification time unchanged."""
        s = os.stat(self.part)
        flip(self.part, i * B + 9)
        os.utime(self.part, ns=(s.st_atime_ns, s.st_mtime_ns))

    def saved(self):
        p = RS._Progress(self.prog, MAN)
        self.assertEqual(p.load(), "ok")
        return p

    def test_damaged_after_it_was_confirmed(self):
        for n in (1, 2, 3):
            self.raw(n)
        self.assertEqual(may_delete(self.restore(False)), [1, 2, 3])
        self.hurt(1)                                        # second half of part 001
        j = self.restore(False)
        self.assertEqual(may_delete(j), [2, 3], j.conclusion)
        self.assertEqual(j.conclusion_level, "bad")
        self.assertEqual(self.says(j.conclusion, "restore.written_wrong")["pieces"].nums, (1,))
        p = self.saved()
        self.assertNotIn(1, p.done)
        self.assertNotIn(1, p.checked)
        j = self.restore(False)                             # piece files are still there, just run again
        self.assertEqual((j.new_blocks, may_delete(j)), ([1], [1, 2, 3]))
        self.assertTrue(read(self.part)[:6 * B] == DATA[:6 * B])

    def reads_while_confirming(self, j):
        seen = []

        def f(op, off, _):
            if op == "r" and j.phase in ("sampling_partial", "confirming_batch"):
                seen.append(off // B)
        FAULT[self.part] = f
        return seen

    def test_only_parts_given_this_time_are_read_again(self):
        for n in (1, 2, 3):
            self.raw(n)
        self.restore(False)
        for n in (1, 3):
            os.remove(self.p("雲端", "x.%03d" % n))
        self.raw(4)
        j = self.job()
        seen = self.reads_while_confirming(j)
        self.done(j, False)
        # besides the sampled ends (0 and 5), only parts 002 and 004, whose piece files are here this time
        self.assertEqual(sorted(set(seen)), [0, 2, 3, 5, 6, 7])
        self.assertEqual(may_delete(j), [2, 4])

    def test_incomplete_part_is_not_read_again(self):
        """An incomplete part is never listed as deletable, so its previously confirmed portion needs no reread."""
        d = bytearray(part(2))
        d[B + 7] ^= 1
        self.raw(1)
        self.raw(2, bytes(d))
        self.restore(False)
        j = self.job()
        seen = self.reads_while_confirming(j)
        self.done(j, False)
        self.assertEqual((sorted(set(seen)), may_delete(j)), ([0, 1, 2], [1]))      # 0 and 2 are the sampled ends
        self.assertEqual(seen.count(2), 1)

    def test_cancel_in_the_middle(self):
        for n in (1, 2, 3):
            self.raw(n)
        self.restore(False)
        j = self.job()

        def f(op, off, _):
            if j.phase == "confirming_batch" and off == 3 * B:
                j.cancel()
        FAULT[self.part] = f
        self.done(j, False)
        self.assertTrue(j.cancelled, "blocks confirmed earlier were not read again")
        self.assertEqual(j.deletable, [])
        self.silent(j, "restore.deletable")
        self.says(j.conclusion, "restore.keep_pieces")

    def test_bad_block_is_remembered_when_cancelled(self):
        """Cancelled right after a mismatch is found: the done mark must still be cleared."""
        for n in (1, 2, 3):
            self.raw(n)
        self.restore(False)
        self.hurt(1)
        j = self.job()
        FAULT[self.part] = lambda op, off, _: j.cancel() if j.phase == "confirming_batch" and off == 3 * B else None
        self.done(j, False)
        self.assertTrue(j.cancelled)
        self.assertNotIn(1, self.saved().done)

    def test_copy_source_is_not_read_again(self):
        """With a copy as the source it never says "may delete", so earlier confirmed blocks need no reread."""
        half = write(self.p("half"), DATA[:5 * B])
        self.restore(False, sources=[half])
        j = self.job(sources=[half, self.raw(4)])
        seen = self.reads_while_confirming(j)
        self.done(j, False)
        self.assertEqual(sorted(set(seen)), [0, 4, 6, 7])   # 0 and 4 are the sampled ends


class SameNumber(Base):
    NAME = "several"

    def wrong(self, n):
        d = bytearray(part(n))
        d[5] ^= 1
        return bytes(d)

    def check(self, dup, good, others=()):
        j = self.restore(False)
        self.assertEqual(may_delete(j), good, j.conclusion)
        self.assertEqual(self.says(j.conclusion, SEVERAL)["pieces"].nums, tuple(dup))
        for line in j.conclusion.parts:                     # one finding per line
            self.assertFalse(line.has(SEVERAL) and line.has("restore.deletable"), line)
        return j

    def test_one_of_them_is_wrong(self):
        self.raw(1, name="a")
        self.raw(1, self.wrong(1), name="b")
        self.raw(2)
        self.check([1], [2])

    def test_both_are_right(self):
        for name in "ab":
            self.raw(1, name=name)
        self.raw(2)
        self.check([1], [2])
        self.check([1], [2])                                # run again after all is written: same wording

    def test_one_is_unreadable(self):
        self.raw(1, name="a")
        self.raw(2)
        f = FaultFile(self.raw(1, name="b"), True)          # opened exclusively: others cannot read it
        try:
            self.check([1], [2])
        finally:
            f.close()

    @needs_rar
    def test_rar_and_raw_and_wrong_password(self):
        self.raw(1)
        make_rar(os.path.join(self.src, "x.001.rar"), 1)
        self.raw(2)
        make_rar(os.path.join(self.src, "x.003.rar"), 3)
        self.check([1], [2, 3])
        j = self.done(RestoreJob(MAN, [self.src], self.p("還原", "另一個"), book("wrong"), tools(), yes), False)
        self.assertEqual(may_delete(j), [2], j.conclusion)
        self.assertEqual(self.says(j.conclusion, SEVERAL)["pieces"].nums, (1,))

    def test_wrong_length_counts_too(self):
        """Longer than a part, so not recognized as a piece file; but its name says 001, and the user would delete it
        along with the others by number."""
        self.raw(1, name="a")
        self.raw(1, part(1) + b"x" * 5000, name="b")
        self.raw(2)
        self.check([1], [2])

    def test_same_number_in_two_folders(self):
        self.raw(1)
        self.raw(2)
        self.raw(1, folder="另一處", name="y")
        j = self.restore(False, sources=[self.src, self.p("另一處")])
        self.assertEqual(may_delete(j), [2], j.conclusion)

    def test_same_file_given_twice_is_one_file(self):
        p = self.raw(1)
        j = self.restore(False, sources=[self.src, p])
        self.assertEqual(may_delete(j), [1], j.conclusion)
        self.silent(j, SEVERAL)


def both_kinds(fn):
    """Run a test with raw piece files and, if WinRAR is installed, with RAR files."""
    @functools.wraps(fn)
    def run(self):
        for kind in ("raw", "rar") if HAS_RAR else ("raw",):
            with self.subTest(kind):
                self.start_over()
                fn(self, kind)
    return run


class OnlyWhatWasRead(Base):
    """A number may be listed as deletable only if the one file with that number was itself read from start to end in this
    run and matches. Every case is run with raw piece files and with RAR files."""
    NAME = "proven"

    def put(self, kind, name, n, data=None):
        """A piece file called name (".rar" is added for a RAR) that says it is part n inside."""
        p = os.path.join(self.src, name + (".rar" if kind == "rar" else ""))
        return make_rar(p, n, data) if kind == "rar" else write(p, part(n) if data is None else data)

    def start_over(self):
        for x in (self.src, os.path.dirname(self.out)):
            shutil.rmtree(x, ignore_errors=True)
            os.makedirs(x)
        FAULT.clear()

    def other(self, n):
        """The same part of another version: only one byte is different, near the end."""
        d = bytearray(part(n))
        d[-9] ^= 1
        return bytes(d)

    def first_batch(self, kind, *nums):
        """These parts are restored and confirmed, and their piece files are gone."""
        for p in [self.put(kind, "x.%03d" % n, n) for n in nums]:
            pass
        self.assertEqual(may_delete(self.restore(False)), list(nums))
        for x in os.listdir(self.src):
            os.remove(os.path.join(self.src, x))

    def phases(self, j, on):
        """Run on(phase) whenever the job enters a phase."""
        orig = j.begin

        def begin(phase, total):
            orig(phase, total)
            on(phase)
        j.begin = begin
        return j

    @both_kinds
    def test_part_already_there_and_a_file_of_another_version(self, kind):
        self.first_batch(kind, 1)
        self.put(kind, "backup.001", 1, self.other(1))
        self.put(kind, "x.002", 2)
        j = self.restore(False)
        self.assertEqual(may_delete(j), [2], j.conclusion)
        self.says(j, "restore.piece_differs")
        self.says(j.conclusion, "restore.keep_others")
        self.silent(j, SEVERAL)

    @both_kinds
    def test_right_file_without_a_number_and_a_wrong_one_with_it(self, kind):
        for first, second in (("a", "b.001"), ("b", "a.001")):          # whichever of them is used first
            self.put(kind, first, 1)
            self.put(kind, second, 1, self.other(1))
            self.put(kind, "x.002", 2)
            for _ in range(2):                          # and again when everything is already there
                j = self.restore(False)
                self.assertEqual(may_delete(j), [2], j.conclusion)
                self.assertNotIn(1, j.missing_parts)
                self.says(j.conclusion, "restore.keep_others")
            for x in [self.part, self.prog] + [os.path.join(self.src, x) for x in os.listdir(self.src)]:
                os.remove(x)

    @both_kinds
    def test_unrelated_small_file(self, kind):
        self.first_batch(kind, 1)
        self.put(kind, "holiday.001", 1, b"nothing to do with it")
        self.put(kind, "x.002", 2)
        j = self.restore(False)
        self.assertEqual(may_delete(j), [2], j.conclusion)
        self.says(j.conclusion, "restore.keep_others")

    def test_unrelated_file_that_is_not_even_a_piece(self):
        """Too long to be a piece file, so it is not among the parts; still not a file to delete."""
        self.first_batch("raw", 1)
        self.put("raw", "x.001", 1, part(1) + b"x" * 9000)
        self.put("raw", "x.002", 2)
        j = self.restore(False)
        self.assertEqual(may_delete(j), [2])
        self.says(j.conclusion, "restore.keep_others")

    @both_kinds
    def test_same_files_again_after_an_interruption(self, kind):
        for n in (1, 2, 3):
            self.put(kind, "x.%03d" % n, n)
        j = self.job()
        self.phases(j, lambda phase: phase == "confirming_batch" and j.cancel())
        self.done(j, False)
        self.assertTrue(j.cancelled)
        j = self.restore(False)
        self.assertEqual((j.new_blocks, may_delete(j)), ([], [1, 2, 3]), j.conclusion)

    @both_kinds
    def test_files_read_while_filling_are_not_read_twice(self, kind):
        for n in (1, 2, 3):
            self.put(kind, "x.%03d" % n, n)
        seen, j = [], self.job()
        self.done(self.phases(j, seen.append), False)
        self.assertNotIn("reading_pieces", seen)
        self.assertEqual(may_delete(j), [1, 2, 3])

    @both_kinds
    def test_partly_needed_file_is_read_in_full(self, kind):
        """Only its second half was needed; the first half of this file is wrong, and nobody would have noticed."""
        d = bytearray(part(1))
        d[B + 5] ^= 1
        self.put(kind, "x.001", 1, bytes(d))
        self.assertEqual(may_delete(self.restore(False)), [])
        d = bytearray(part(1))
        d[5] ^= 1
        self.put(kind, "y.001", 1, bytes(d))
        for x in os.listdir(self.src):
            if x.startswith("x."):
                os.remove(os.path.join(self.src, x))
        j = self.restore(False)
        self.assertNotIn(1, j.missing_parts)
        self.assertEqual(may_delete(j), [], j.conclusion)

    @needs_rar
    def test_rar_with_extra_data(self):
        self.put("rar", "x.001", 1, part(1) + b"more")
        self.put("rar", "x.002", 2)
        for _ in range(2):
            self.assertEqual(may_delete(self.restore(False)), [2])

    def reading(self, kind, act):
        """Parts 1 to 3 are there, the same files are given again, and act(job, number of the read) runs at every read of a
        piece file while they are being read in full."""
        files = [self.put(kind, "x.%03d" % n, n) for n in (1, 2, 3)]
        self.restore(False)
        j, count = self.job(), [0]

        def read_now():
            if j.phase == "reading_pieces":
                count[0] += 1
                act(j, count[0])
        if kind == "raw":
            for p in files:
                FAULT[p] = lambda op, off, _: read_now()
            return self.done(j, False)
        orig = R.Extractor.read_into

        def read_into(x, view):
            read_now()
            return orig(x, view)
        R.Extractor.read_into = read_into
        try:
            return self.done(j, False)
        finally:
            R.Extractor.read_into = orig

    @both_kinds
    def test_cancel_while_reading(self, kind):
        j = self.reading(kind, lambda j, n: n == 2 and j.cancel())
        self.assertTrue(j.cancelled)
        self.assertEqual(j.deletable, [])
        self.silent(j, "restore.deletable")
        self.says(j.conclusion, "restore.keep_pieces")
        FAULT.clear()
        self.assertEqual(may_delete(self.restore(False)), [1, 2, 3])

    @both_kinds
    def test_unreadable_while_reading(self, kind):
        def fail(j, n):
            if n == 2:
                raise bad_sector()
        if kind == "raw":                               # a bad sector: also unreadable in smaller ranges
            j = self.reading(kind, lambda j, n: throw(bad_sector()) if 2 <= n <= 5 else None)
        else:
            j = self.reading(kind, fail)
        self.assertEqual(may_delete(j), [2, 3], j.conclusion)
        self.says(j.conclusion, "restore.keep_others")

    @both_kinds
    def test_locked_or_gone_before_reading(self, kind):
        files = [self.put(kind, "x.%03d" % n, n) for n in (1, 2, 3)]
        self.restore(False)
        j, held = self.job(), []

        def on(phase):
            if phase == "reading_pieces":
                held.append(FaultFile(files[0], True))
                os.remove(files[1])
        self.phases(j, on)
        try:
            self.done(j, False)
        finally:
            for f in held:
                f.close()
        self.assertTrue(held)
        self.assertEqual(may_delete(j), [3], j.conclusion)
        self.says(j.conclusion, "restore.keep_others")

    def test_drive_does_not_answer(self):
        stuck = Stuck(None, lambda op, off: True)
        j = self.reading("raw", lambda j, n: n == 2 and stuck("r", 0))
        self.assertEqual(j.fatal.key, "job.drive_silent")
        self.silent(j, "restore.deletable")
        self.given_up(stuck)
        self.silent(j, "restore.deletable")

    @both_kinds
    def test_replaced_after_it_was_read(self, kind):
        """Read and right while filling, then replaced by another version before the conclusion."""
        self.put(kind, "x.001", 1)
        self.put(kind, "x.002", 2)
        j = self.job()
        self.phases(j, lambda phase: phase == "confirming_batch" and self.put(kind, "new", 1, self.other(1)) and os.replace(
            self.p("雲端", "new" + (".rar" if kind == "rar" else "")), self.p("雲端", "x.001" + (".rar" if kind == "rar" else ""))))
        self.done(j, False)
        self.assertEqual(may_delete(j), [2], j.conclusion)

    @both_kinds
    def test_number_in_an_unusual_name(self, kind):
        """The second file is not recognized by its name, but a person would delete it along with the first."""
        self.put(kind, "x.001", 1)
        self.put(kind, "x.002", 2)
        write(os.path.join(self.src, "x.001.rar (1)"), self.other(1))
        j = self.restore(False)
        self.assertEqual(may_delete(j), [2], j.conclusion)
        self.assertEqual(self.says(j.conclusion, SEVERAL)["pieces"].nums, (1,))


class ResumeSampling(Base):
    NAME = "resume"

    def half(self):
        """Restore halfway: parts 001 to 003 (blocks 0 to 5) are done and confirmed."""
        for n in (1, 2, 3):
            self.raw(n)
        self.restore(False)
        self.assertTrue(os.path.exists(self.prog))

    def test_replaced_by_another_file(self):
        self.half()
        mine = rnd(SIZE, 4)
        write(self.part, mine)
        before, attr, prog, asked = stamp(self.part), attributes(self.part), read(self.prog), []
        for confirm in (None, lambda k, t, x: asked.append((k, t, x)) or False):
            j = self.restore(False, confirm=confirm)
            self.assertEqual(stamp(self.part), before, "touched without consent")
            self.assertEqual(attributes(self.part), attr)   # not turned into a sparse file either
            self.assertEqual(read(self.prog), prog)
            self.says(j.conclusion, "restore.partial_refused")
        self.assertEqual([(k, t.key) for k, t, _ in asked], [("danger", "restore.ask.partial_title")])
        self.says(asked[0][2], "restore.partial_all_wrong")
        self.says(asked[0][2], "restore.ask.partial_effect")
        for n in (4, 5, 6):
            self.raw(n)
        self.restore(confirm=yes)                           # consent to take over: it still completes
        self.assertTrue(read(self.out) == DATA)

    def test_partly_damaged_continues(self):
        self.half()
        flip(self.part, 2 * B + 5, 5 * B + 5)               # 2 of 6 blocks bad, including the last
        for n in (4, 5, 6):
            self.raw(n)
        asked = []
        j = self.restore(confirm=lambda *a: asked.append(a) or False)
        self.assertEqual(asked, [], "something matches, so it is the same file: no need to ask")
        self.assertEqual(j.recovered, 4)
        self.assertEqual(self.says(j, "restore.sample_bad", count=2)["pieces"].nums, (2, 3))
        self.assertEqual(j.new_blocks[:2], [2, 5])          # the bad ones are refilled
        self.assertTrue(read(self.out) == DATA)

    def test_damaged_but_no_part_file(self):
        """Found bad, but there is no piece file for it this time: clear the done mark and list it as missing."""
        self.half()
        flip(self.part, 2 * B + 5)
        for n in (1, 2, 3):
            os.remove(self.p("雲端", "x.%03d" % n))
        self.raw(4)
        j = self.restore(False)
        self.assertEqual((j.missing_parts, may_delete(j)), ([2, 5, 6], [4]))
        p = RS._Progress(self.prog, MAN)
        p.load()
        self.assertEqual((2 in p.done, 2 in p.checked), (False, False))

    def test_at_most_eight_and_both_ends(self):
        data = rnd(30 * B, 8)
        man = manifest_of(data, 2 * B)
        write(self.part, data)
        prog = RS._Progress(self.prog, man)
        prog.done = prog.checked = set(range(3, 28))
        prog.save()
        reads, wrote = [], []

        def f(op, off, _):
            if op in ("w", "size"):
                wrote.append(off)
            elif op == "r" and not wrote and j.phase != "full_reread" and j.phase != "restoring":
                reads.append(off // B)
        FAULT[self.part] = f
        j = RestoreJob(man, [write(self.p("copy"), data)], self.out, book(), tools(), None)
        self.done(j)
        self.assertEqual(len(set(reads)), 8, reads)
        self.assertEqual((min(reads), max(reads)), (3, 27))

    def test_zero_blocks_prove_nothing(self):
        """Blocks that are all zeros in the manifest are not sampled, since a new empty file would match too.
        With nothing to sample, resume as before."""
        data = bytes(3 * B) + DATA[3 * B:]
        man = manifest_of(data, 2 * B)
        job = lambda: RestoreJob(man, [write(self.p("copy"), data)], self.out, book(), tools(), None)

        def state(done):
            write(self.part, bytes(SIZE))                   # swap in an all-zero file
            p = RS._Progress(self.prog, man)
            p.done = p.checked = set(done)
            p.save()
        state(range(5))
        before = stamp(self.part)
        self.done(job(), False)
        self.assertEqual(stamp(self.part), before)
        state(range(3))
        self.done(job())
        self.assertTrue(read(self.out) == data)

    def test_cancel_while_sampling(self):
        self.half()
        before = stamp(self.part)
        j = self.job()
        FAULT[self.part] = lambda op, off, _: j.cancel() if op == "r" and off == 5 * B else None
        self.done(j, False)
        self.assertEqual(stamp(self.part), before)
        self.says(j.conclusion, "restore.keep_pieces")
        FAULT.clear()
        self.assertEqual(self.restore(False).recovered, 6)

    def test_hard_link_of_partial_in_source_folder(self):
        self.half()
        os.link(self.part, self.p("雲端", "x.004"))
        before = stamp(self.part)
        j = self.restore(False)
        self.assertEqual(j.fatal.key, "job.source_is_output")
        self.assertEqual(stamp(self.part), before)

    def test_hard_link_of_repair_target_in_source_folder(self):
        bad = write(self.p("bad"), DATA)
        flip(bad, 3 * B)
        d = self.folder("來源")
        write(os.path.join(d, "good"), DATA)
        os.link(bad, os.path.join(d, "another"))
        before = stamp(bad)
        j = self.done(RepairJob(MAN, bad, [d], book(), tools(), None, yes), False)
        self.assertEqual(j.fatal.key, "job.source_is_output")
        self.assertEqual(stamp(bad), before)

    def test_target_inside_source_folder_is_still_skipped(self):
        """The file being repaired happens to be in the source folder: skip it as usual; not an error."""
        d = self.folder("來源")
        bad = write(os.path.join(d, "bad"), DATA)
        flip(bad, 3 * B)
        write(os.path.join(d, "good"), DATA)
        self.done(RepairJob(MAN, bad, [d], book(), tools(), None, yes))
        self.assertTrue(read(bad) == DATA)


class RecoverNames(Base):
    """What the recovery script says may be deleted are the file names actually used and confirmed this time."""
    NAME = "recnames"
    run_script = RecoverScript.run_script

    def deletable(self, text):
        return [x.split("can be deleted: ", 1)[1].strip() for x in text.splitlines() if "can be deleted: " in x]

    def test_names_the_file(self):
        write(self.p("雲端", "a.001"), self.damaged(1))      # same number, wrong content
        write(self.p("雲端", "大檔備份.001"), part(1))
        write(self.p("雲端", "大檔備份.002"), part(2))
        rc, out = self.run_script()
        self.assertEqual(rc, 1, out)
        self.assertEqual(self.deletable(out), ["大檔備份.001", "大檔備份.002"], out)

    def damaged(self, n):
        d = bytearray(part(n))
        d[5] ^= 1
        return bytes(d)

    @needs_rar
    def test_name_differs_from_inner_number(self):
        make_rar(self.p("雲端", "大檔備份.005.rar"), 3)      # named 005, but holds part 3
        rc, out = self.run_script("Test-Pw_9!x#%&\n")
        self.assertEqual(rc, 1, out)
        self.assertEqual(self.deletable(out), ["大檔備份.005.rar"], out)
        self.assertIn("Piece 003:", out)

    def test_unreadable_file_is_skipped(self):
        write(self.p("雲端", "a.001"), part(1))
        write(self.p("雲端", "b.002"), part(2))
        f = FaultFile(self.p("雲端", "a.001"), True)         # opened exclusively: others cannot read it
        try:
            rc, out = self.run_script()
        finally:
            f.close()
        self.assertEqual((rc, self.deletable(out)), (1, ["b.002"]), out)
        self.assertRegex(out, r"Cannot be read, skipped: a\.001")

    def test_second_copy_is_not_mentioned(self):
        write(self.p("雲端", "a.001"), part(1))
        write(self.p("雲端", "b.001"), part(1))
        rc, out = self.run_script()
        self.assertEqual((rc, self.deletable(out)), (1, ["a.001"]), out)


assert unittest
if __name__ == "__main__":
    if sys.argv[1:2] == ["--die"]:
        die(sys.argv[2])
        sys.exit(0)
    run_tests()
