# SPDX-License-Identifier: GPL-3.0-or-later
"""Split and restore (both formats), batches, mixing, comparing with an old manifest, .md5 files for checking uploads,
the recovery script and the recovery kit."""
import glob
import hashlib
import os
import shutil
import subprocess
import unittest

from helpers import *                                       # noqa: F401,F403
from helpers import (C, FAULT, HAS_RAR, M, MB, PASSWORD, PY, ROOT, UNRAR, Case, book, flip, manifest_of, needs_rar, read, rnd,
                     run_child, run_tests, stamp, tools, write)
from engine import split as S
from engine.repair import RepairJob
from engine.restore import RestoreJob, SpotCheckJob, partial_path, progress_path

SIZE = 200 * MB + 512                                       # 64 MiB parts: 4 in all, the last is 8 MiB + 512
DATA = rnd(SIZE, 21)
MAN = manifest_of(DATA, 64 * MB)
yes = lambda *_: True


class Base(Case):
    def setUp(self):
        super().setUp()
        self.src = write(self.p("容器"), DATA)
        self.out = self.p("還原", "新檔")
        self.folder("還原")

    def split(self, fmt, nums=(1, 2, 3, 4), ok=True, man=MAN, src=None, folder="雲端", name="大檔備份", bk=None, confirm=None,
              tl=None):
        return self.done(S.SplitJob(man, src or self.src, self.folder(folder), name, fmt, nums, bk or book(), tl or tools(),
                                    self.folder("清單"), confirm=confirm), ok)

    def restore(self, src, ok=True, man=MAN, out=None, bk=None, tl=None, confirm=None):
        return self.done(RestoreJob(man, [src] if isinstance(src, str) else src, out or self.out, bk or book(),
                                    tl or tools(), confirm), ok)

    def cloud(self, n, fmt=S.RAR, folder="雲端"):
        return self.p(folder, S.file_name("大檔備份", n, fmt))


class Raw(Base):
    NAME = "raw"

    def test_split_copyb_restore(self):
        before = stamp(self.src)
        self.split(S.RAW)
        names = [os.path.basename(self.cloud(n, S.RAW)) for n in (1, 2, 3, 4)]
        self.assertEqual(sorted(os.listdir(self.p("雲端"))), sorted(names + ["大檔備份.md5", "大檔備份.split.json"]))
        subprocess.run("copy /b " + "+".join('"%s"' % n for n in names) + " ..\\joined >nul", shell=True, check=True,
                       cwd=self.p("雲端"))
        self.assertTrue(read(self.p("joined")) == DATA)
        parts = [stamp(self.cloud(n, S.RAW)) for n in (1, 2, 3, 4)]
        j = self.restore(self.p("雲端"))
        self.assertEqual(j.conclusion.key, "restore.done")
        self.assertEqual(j.tracks[0].verified, 1.0)         # the verify line on screen must be full
        self.assertTrue(read(self.out) == DATA)
        self.assertEqual(os.listdir(self.p("還原")), ["新檔"])
        self.assertEqual([stamp(self.cloud(n, S.RAW)) for n in (1, 2, 3, 4)], parts)
        self.assertEqual(stamp(self.src), before)

    def test_renamed_raw_recognised_by_content(self):
        self.split(S.RAW)
        for n in (1, 2, 3, 4):
            os.rename(self.cloud(n, S.RAW), self.p("雲端", "download%d" % (9 - n)))
        # extensions are gone: recognize by the hash of the first block
        self.restore(self.p("雲端"))
        self.assertTrue(read(self.out) == DATA)

    def test_from_copy(self):
        self.restore(self.src)
        self.assertTrue(read(self.out) == DATA)
        self.assertEqual(self.restore(self.src, False).fatal.key, "restore.exists")
        self.assertTrue(read(self.out) == DATA)

    def test_damaged_copy_restores_the_rest(self):
        flip(self.src, 40 * MB)
        j = self.restore(self.src, False)
        self.assertEqual((j.remaining, j.missing_parts), ([1], [1]))
        self.assertFalse(os.path.exists(self.out))
        self.assertTrue(os.path.exists(partial_path(self.out)))
        write(self.p("x.001"), DATA[:64 * MB])
        self.restore([self.src, self.p("x.001")])
        self.assertTrue(read(self.out) == DATA)

    def test_partial_other_version_refused(self):
        self.restore(write(self.p("half"), DATA[:100 * MB]), False)
        other = bytearray(DATA)
        other[9] ^= 1
        self.assertEqual(self.restore(self.src, False, man=manifest_of(bytes(other), 64 * MB)).fatal.key,
                         "restore.partial_other_version")

    def test_progress_file_lost_or_broken(self):
        for how in ("lost", "broken"):
            self.restore(write(self.p("half"), DATA[:100 * MB]), False)
            os.remove(progress_path(self.out)) if how == "lost" else write(progress_path(self.out), b"{")
            half2 = write(self.p("half2"), b"\0" * (96 * MB) + DATA[96 * MB:])
            before = stamp(partial_path(self.out))
            self.restore(half2, False)                      # never take over without consent
            self.assertEqual(stamp(partial_path(self.out)), before)
            j = self.done(RestoreJob(MAN, [half2], self.out, book(), tools(), yes))
            self.says(j, "restore.partial_taken_over")
            self.assertEqual(j.recovered, 3)
            self.assertTrue(read(self.out) == DATA)
            os.remove(self.out)

    def test_final_check_decides(self):
        """All writes succeed but the reread finds damage: must not report restore complete; a rerun redoes it."""
        from helpers import poke
        did = []

        def f(op, off, file):
            if j.phase == "full_reread" and not did:
                did.append(1)
                poke(file, 70 * MB)
        j = RestoreJob(MAN, [self.src], self.out, book(), tools())
        FAULT[partial_path(self.out)] = f
        self.done(j, False)
        self.silent(j, "restore.done")
        self.assertFalse(os.path.exists(self.out))
        FAULT.clear()
        j = self.restore(self.src)
        self.assertEqual(len(j.new_blocks), 1)
        self.assertTrue(read(self.out) == DATA)

    def test_out_of_order_without_sparse(self):
        """Without sparse file support (exFAT), writing out of order needs our own zero padding; result still correct."""
        orig = S.winfile.set_sparse
        S.winfile.set_sparse = lambda *a: False
        try:
            self.split(S.RAW)
            j = self.restore(self.cloud(3, S.RAW), False)
            self.assertEqual(j.missing_parts, [1, 2, 4])
            self.restore(self.p("雲端"))
        finally:
            S.winfile.set_sparse = orig
        self.assertTrue(read(self.out) == DATA)

    def test_bad_source_block_stops_part(self):
        flip(self.src, 70 * MB)
        j = self.split(S.RAW, ok=False)
        self.assertEqual([n for n, _ in j.failed], [2])
        self.says(j.failed[0][1], "split.copy_damaged", block="000002")
        self.assertEqual(j.made, [1, 3, 4])
        self.assertFalse(os.path.exists(self.cloud(2, S.RAW)))

    def test_space(self):
        orig = shutil.disk_usage
        S.shutil.disk_usage = lambda p: orig(p)._replace(free=S.Job_MARGIN + 70 * MB)
        try:
            plan = S.Plan(MAN, self.folder("雲端"), "x", S.RAW, [1, 2, 3, 4])
            self.assertEqual((plan.fits, len(plan.todo)), (1, 4))
            S.shutil.disk_usage = lambda p: orig(p)._replace(
                free=S.Job_MARGIN + 10 * MB if len(glob.glob(self.p("雲端", "*.00?"))) >= 2 else 10 ** 12)
            j = self.split(S.RAW, ok=False)
        finally:
            S.shutil.disk_usage = orig
        self.assertEqual(j.made, [1, 2])
        self.says(j.conclusion, "split.no_space", piece="003")

    def test_names(self):
        for bad in ("", " a", "a.", "a/b", "a:b", "CON", "nul.x", "x" * 200, "a\nb"):
            with self.assertRaises(C.CopyError, msg=repr(bad)):
                S.check_name(bad)
        S.check_name("大檔備份 2026")
        self.assertEqual(S.file_name("大檔備份", 7, S.RAR), "大檔備份.007.rar")


@needs_rar
class Rar(Base):
    NAME = "rarsplit"

    def test_split_unrar_copyb_restore(self):
        before = stamp(self.src)
        j = self.split(S.RAR)
        self.assertEqual(j.made, [1, 2, 3, 4])
        x = self.folder("解開")
        for n in (1, 2, 3, 4):
            subprocess.run([UNRAR, "e", "-inul", self.cloud(n), x + os.sep], input=(PASSWORD + "\n").encode(), check=True)
        self.assertEqual(sorted(os.listdir(x)), ["data.001", "data.002", "data.003", "data.004"])
        subprocess.run("copy /b data.001+data.002+data.003+data.004 ..\\joined >nul", shell=True, check=True, cwd=x)
        self.assertTrue(read(self.p("joined")) == DATA)
        self.restore(self.p("雲端"))
        self.assertTrue(read(self.out) == DATA)
        self.assertEqual(stamp(self.src), before)

    def test_md5_list_accumulates(self):
        self.split(S.RAR, (1, 2))
        first = S.read_md5(self.p("雲端", "大檔備份.md5"))
        for n in (1, 2):                                    # delete batch one after upload; make batch two in another folder
            os.remove(self.cloud(n))
        self.split(S.RAR, (3, 4), folder="第二批")
        both = S.read_md5(self.p("清單", "大檔備份.md5"))
        self.assertEqual(sorted(both), ["大檔備份.%03d.rar" % n for n in (1, 2, 3, 4)])
        self.assertEqual({k: both[k] for k in first}, first)
        for n in (3, 4):
            self.assertEqual(both["大檔備份.%03d.rar" % n], hashlib.md5(read(self.cloud(n, folder="第二批"))).hexdigest())
        second = S.read_md5(self.p("第二批", "大檔備份.md5"))   # each list grows on its own, without other folders' entries
        self.assertEqual(second, {k: both[k] for k in ("大檔備份.003.rar", "大檔備份.004.rar")})
        text = read(self.p("清單", "大檔備份.md5")).decode()
        self.assertRegex(text, r"\A([0-9a-f]{32} \*[^\n]+\n){4}\Z")

    def test_skip_existing_and_unrecorded(self):
        self.split(S.RAR, (3, 4))
        keep = stamp(self.cloud(3))
        j = self.split(S.RAR, (3, 4))
        self.assertEqual((j.made, j.skipped), ([], [3, 4]))
        text = S.Plan(MAN, self.p("雲端"), "大檔備份", S.RAR, (3, 4)).text()
        self.says(text, "plan.nothing", count=2)
        self.silent(text, "plan.fits", "plan.todo")         # must not look like a lack of space
        os.remove(self.p("雲端", "大檔備份.split.json"))      # no ledger: reuse after verifying again
        j = self.split(S.RAR, (3, 4))
        self.assertEqual((j.made, j.skipped), ([], [3, 4]))
        self.assertEqual(stamp(self.cloud(3)), keep)
        flip(self.cloud(4), 5 * MB)                         # modified: not counted as done; not replaced without consent
        os.utime(self.cloud(4))
        j = self.split(S.RAR, (4,), ok=False)
        self.assertEqual(j.failed[0][1].key, "split.not_replaced")
        self.assertEqual(self.split(S.RAR, (4,), confirm=yes).made, [4])
        self.assertEqual(S.read_md5(self.p("雲端", "大檔備份.md5"))["大檔備份.004.rar"],
                         hashlib.md5(read(self.cloud(4))).hexdigest())

    def test_three_batches(self):
        self.split(S.RAR)
        for k, batch in enumerate(((3,), (1, 4), (2,))):
            d = self.folder("批%d" % k)
            for n in batch:
                shutil.move(self.cloud(n), d)
            j = self.restore(d, k == 2)
            shutil.rmtree(d)
            if k < 2:
                self.assertEqual(j.missing_parts, [[1, 2, 4], [2]][k])
                self.assertFalse(os.path.exists(self.out))
        self.assertTrue(read(self.out) == DATA)

    def test_mixed_formats_and_renamed(self):
        self.split(S.RAR, (1, 3))
        self.split(S.RAW, (2, 4))
        os.rename(self.cloud(1), self.p("雲端", "亂取的名字.bin"))
        os.rename(self.cloud(3), self.p("雲端", "大檔備份.002.rar"))    # outer number is wrong; the inner file name wins
        self.restore(self.p("雲端"))
        self.assertTrue(read(self.out) == DATA)

    def test_new_version_only_changed_parts(self):
        """After changing password and content, redo only the changed parts (new password) and mix them with the old rest."""
        self.split(S.RAR)
        new = bytearray(DATA)
        for off in (10, 70 * MB, SIZE - 10):
            new[off] ^= 1
        man2 = manifest_of(bytes(new), 64 * MB)
        changed = M.compare(MAN, man2)
        self.assertEqual(changed, [1, 2, 4])
        pw2 = "Another_1"
        src2, asked = write(self.p("容器2"), bytes(new)), []
        say = lambda k, t, x: asked.append(t) or True
        j = self.split(S.RAR, changed, man=man2, src=src2, bk=book(pw2), confirm=say)
        self.assertEqual(j.made, changed)
        self.assertEqual([t.key for t in asked], ["split.ask.password_title", "split.ask.locked_title"])     # cannot open vs changed
        j = self.restore(self.p("雲端"), False, man=man2, bk=book(pw2))
        self.assertEqual(j.missing_parts, [3])
        self.says(j, "verdict_tip.wrong_password", pieces="003")
        self.restore(self.p("雲端"), man=man2, bk=book(pw2, PASSWORD))
        self.assertTrue(read(self.out) == bytes(new))
        x = self.folder("解開")                              # extracting and joining by hand is correct too
        for n, pw in ((1, pw2), (2, pw2), (3, PASSWORD), (4, pw2)):
            subprocess.run([UNRAR, "e", "-inul", self.cloud(n), x + os.sep], input=(pw + "\n").encode(), check=True)
        self.assertTrue(b"".join(read(self.p("解開", "data.%03d" % n)) for n in (1, 2, 3, 4)) == bytes(new))

    def test_repair_from_single_rar(self):
        self.split(S.RAR, (3,))
        flip(self.src, 130 * MB)
        self.done(RepairJob(MAN, self.src, [self.cloud(3)], book(), tools()))
        self.assertTrue(read(self.src) == DATA)

    def test_spot_check(self):
        self.split(S.RAR, (1, 2, 3))
        self.split(S.RAW, (4,))
        shutil.copy(self.cloud(4, S.RAW), self.p("雲端", "壞的.004"))
        flip(self.p("雲端", "壞的.004"), 5 * MB)
        before = {n: stamp(self.p("雲端", n)) for n in os.listdir(self.p("雲端"))}
        j = self.done(SpotCheckJob(MAN, [self.p("雲端")], book(), tools()), False)
        self.assertEqual(sorted(a.params["piece"] for a, _, lv in j.rows if lv == "ok"), ["001", "002", "003", "004"])
        self.assertEqual([a.params["piece"] for a, _, lv in j.rows if lv == "bad"], ["004"])
        self.assertEqual({n: stamp(self.p("雲端", n)) for n in os.listdir(self.p("雲端"))}, before)
        j = self.done(SpotCheckJob(MAN, [self.cloud(1)], book("wrong"), tools()), False)
        self.assertEqual(j.rows[0][1].key, "spot.wrong_password")


class Script(Base):
    NAME = "script"

    def run_script(self, folder, pw=PASSWORD, out=None):
        m = self.p("清單.txt")
        write(m, MAN.to_bytes())
        # run a copy elsewhere to prove it needs no project module; -I ignores environment variables and user
        # packages, -S loads no third-party packages
        d = self.folder("腳本")
        shutil.copy(os.path.join(ROOT, "recover.py"), d)
        if HAS_RAR:
            shutil.copy(UNRAR, d)
        r = run_child([PY, "-I", "-S", "-X", "utf8", os.path.join(d, "recover.py"), m, folder, out or self.out], 200,
                      input=(pw + "\n").encode())
        return r.returncode, r.stdout.decode("utf-8", "replace") + r.stderr.decode("utf-8", "replace")

    @needs_rar
    def test_rar_and_raw_in_batches(self):
        self.split(S.RAR, (1, 2, 3))
        self.split(S.RAW, (4,), folder="第二批")
        rc, out = self.run_script(self.p("雲端"))
        self.assertEqual(rc, 1, out)
        self.assertIn("Still missing: 004\n", out.replace("\r", ""))
        rc, out = self.run_script(self.p("第二批"))
        self.assertEqual(rc, 0, out)
        self.assertIn("already done earlier", out)
        self.assertTrue(read(self.out) == DATA)
        self.assertEqual(self.run_script(self.p("雲端"))[0], 2)     # output exists: not overwritten

    @needs_rar
    def test_damaged_and_wrong_password(self):
        self.split(S.RAW)
        flip(self.cloud(2, S.RAW), 100)
        rc, out = self.run_script(self.p("雲端"))
        self.assertEqual(rc, 1, out)
        self.assertIn("Still missing: 002\n", out.replace("\r", ""))
        self.assertFalse(os.path.exists(self.out))
        self.split(S.RAR, (2,), folder="r")
        rc, out = self.run_script(self.p("r"), "wrong")
        self.assertEqual(rc, 1, out)
        self.assertEqual(self.run_script(self.p("r"))[0], 0)
        self.assertTrue(read(self.out) == DATA)


class Rescue(Base):
    NAME = "rescue"

    def test_package(self):
        from engine import rescue
        m = MAN.save(self.p("清單"))
        write(self.p("清單", "大檔備份.md5"), b"0" * 32 + b" *x\n")
        d = self.folder("硬碟A")
        old = write(os.path.join(self.folder(os.path.join("硬碟A", rescue.FOLDER)), "CopyMend_manifest_00000000_20200101.txt"), b"old")
        j = self.done(rescue.RescueJob([d, self.p("不存在")], [m], [self.p("清單", "大檔備份.md5")]), False)
        self.assertEqual([r[2] for r in j.rows], ["ok", "bad"])
        self.assertNotIn(self.d, j.report())
        self.done(rescue.RescueJob([d], [m], []))           # again: update, no duplicates
        names = set(os.listdir(os.path.dirname(old)))
        self.assertEqual(names, {os.path.basename(m), os.path.basename(old), "大檔備份.md5", "recover.py", "RESTORE_GUIDE.txt",
                                 rescue.SOURCE_ZIP})
        self.assertEqual(read(old), b"old")
        self.assertEqual(read(os.path.join(os.path.dirname(old), rescue.SOURCE_ZIP))[:2], b"PK")


assert unittest and C
if __name__ == "__main__":
    run_tests()
