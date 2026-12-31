# SPDX-License-Identifier: GPL-3.0-or-later
"""RAR: passwords, the two encryption checks, damage and the recovery record, telling versions apart, and no
password leaks."""
import ctypes
import os
import random
import shutil
import subprocess
import threading
import time
import unittest
from ctypes import wintypes

from helpers import *                                       # noqa: F401,F403
from helpers import (C, MB, PASSWORD, R, UNRAR, Case, book, manifest_of, needs_rar, read, rnd, run_tests, stamp, tools, workdir,
                     write)
from engine import fill
from engine import split as S
from engine.repair import RepairJob
from engine.restore import RestoreJob, SpotCheckJob

SIZE = 260 * MB + 100                                       # one 256 MiB part (8 blocks) plus one very small part
DATA = rnd(SIZE, 31)
MAN = manifest_of(DATA, 256 * MB)


class _PE32(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("pid", wintypes.DWORD), ("heap", ctypes.c_void_p),
                ("module", wintypes.DWORD), ("threads", wintypes.DWORD), ("parent", wintypes.DWORD), ("pri", wintypes.LONG),
                ("flags", wintypes.DWORD), ("exe", wintypes.WCHAR * 260)]


def children_command_lines(pid):
    """Command lines of all current child processes of this process (asks Windows directly, a few milliseconds each
    time; WMI takes seconds, too slow to see short-lived children)."""
    k, nt = ctypes.WinDLL("kernel32"), ctypes.WinDLL("ntdll")
    k.CreateToolhelp32Snapshot.restype = k.OpenProcess.restype = ctypes.c_void_p
    snap, e, out = ctypes.c_void_p(k.CreateToolhelp32Snapshot(2, 0)), _PE32(), []
    e.size = ctypes.sizeof(e)
    more = k.Process32FirstW(snap, ctypes.byref(e))
    while more:
        if e.parent == pid:
            h = ctypes.c_void_p(k.OpenProcess(0x1000, False, e.pid))
            buf, n = ctypes.create_string_buffer(65536), ctypes.c_ulong()
            if h and nt.NtQueryInformationProcess(h, 60, buf, 65536, ctypes.byref(n)) == 0:    # 60 = command line
                size = int.from_bytes(buf.raw[:2], "little")
                start = int.from_bytes(buf.raw[8:16], "little") - ctypes.addressof(buf)
                out.append(buf.raw[start:start + size].decode("utf-16-le"))
            if h:
                k.CloseHandle(h)
        more = k.Process32NextW(snap, ctypes.byref(e))
    k.CloseHandle(snap)
    return out


@needs_rar
class SelfTestFiles(Case):
    NAME = "rar_selftest"

    def test_leftovers_are_removed(self):
        """Small files left by a self-test killed halfway are removed next time; other files are left alone."""
        out = self.folder("out")
        for n in ("_copymend_selftest_123.rar", "_copymend_selftest_mine.rar", "x.001.rar"):
            write(os.path.join(out, n), b"x")
        tools().self_test(out, "abc123")
        self.assertEqual(sorted(os.listdir(out)), ["_copymend_selftest_mine.rar", "x.001.rar"])


@needs_rar
class Damage(Case):
    NAME = "rardamage"
    good = None

    def setUp(self):
        super().setUp()
        self.src = write(self.p("容器"), DATA)
        if Damage.good is None:                             # only once per process
            keep = os.path.join(workdir(self.NAME), "共用")
            os.makedirs(keep, exist_ok=True)
            self.done(S.SplitJob(MAN, self.src, keep, "x", S.RAR, [1, 2], book(), tools(), None))
            Damage.good = keep
        self.dl = self.folder("下載")
        for n in (1, 2):
            shutil.copy(os.path.join(Damage.good, "x.%03d.rar" % n), self.dl)
        self.rar = self.p("下載", "x.001.rar")
        self.size = os.path.getsize(self.rar)
        self.out = self.p("還原出來的")
        self.r = random.Random(4)

    def burst(self, at, n):
        with open(self.rar, "r+b") as f:
            f.seek(int(at))
            f.write(self.r.randbytes(int(n)))

    def restore(self, ok, tl=None, bk=None):
        before = stamp(self.rar)
        j = self.done(RestoreJob(MAN, [self.dl], self.out, bk or book(), tl or tools()), ok)
        self.assertEqual(stamp(self.rar), before)           # the downloaded original is not touched
        self.assertFalse(os.path.exists(self.p("下載", fill.TEMP_DIR)))
        if ok:
            self.assertTrue(read(self.out) == DATA)
        return j

    def test_scattered_bits(self):
        with open(self.rar, "r+b") as f:
            for _ in range(20):
                pos = self.r.randrange(4096, int(self.size * 0.9))
                f.seek(pos)
                c = f.read(1)
                f.seek(pos)
                f.write(bytes([c[0] ^ 1 << self.r.randrange(8)]))
        self.says(self.restore(True), "fill.recovery_ok")

    def test_burst_4_percent(self):
        self.burst(self.size * 0.3, self.size * 0.04)
        self.says(self.restore(True), "fill.recovery_ok")

    def test_burst_10_percent(self):
        """Cannot be repaired, but the other blocks are still usable and the missing ones are listed correctly;
        filling them from another copy then completes it."""
        a, n = int(self.size * 0.3), int(self.size * 0.1)
        self.burst(a, n)
        j = self.restore(False)
        # RAR data starts near the beginning of the file (off by less than 1 KiB); only the blocks hit are affected
        self.assertEqual(j.remaining, list(range(a // C.BLOCK, (a + n) // C.BLOCK + 1)))
        self.assertLess(len(j.remaining), 4)
        self.assertEqual(j.missing_parts, [1])
        self.says(j, "fill.recovery_failed")
        self.says(j, "fill.salvaged")
        self.says(j, "fill.download_again")
        self.assertFalse(os.path.exists(self.out))
        self.done(RestoreJob(MAN, [self.dl, self.src], self.out, book(), tools()))
        self.assertTrue(read(self.out) == DATA)

    def test_truncated(self):
        with open(self.rar, "r+b") as f:
            f.truncate(int(self.size * 0.8))
        j = self.restore(False)
        self.assertEqual(j.remaining, [6, 7])

    def test_damaged_header(self):
        self.burst(20, 20)
        real, fill.Filler._repair_and_retry = fill.Filler._repair_and_retry, lambda *_: False
        try:
            j = self.restore(False)                         # without help from the recovery record
        finally:
            fill.Filler._repair_and_retry = real
        self.assertEqual(j.missing_parts, [1])
        os.rename(self.rar, self.p("下載", "看不出編號.rar"))
        self.rar = self.p("下載", "看不出編號.rar")
        self.restore(True)

    def test_repair_from_damaged_rar(self):
        """Repair: damage in a RAR outside the needed block can be ignored."""
        with open(self.src, "r+b") as f:
            f.seek(200 * MB)
            f.write(b"x" * 99)
        self.burst(self.size * 0.2, 100000)
        j = self.done(RepairJob(MAN, self.src, [self.rar], book(), tools()))
        self.assertTrue(read(self.src) == DATA)
        self.silent(j, "fill.download_again", "fill.still_missing")

    def test_three_messages_differ(self):
        """Wrong password, damaged file, another version: three different messages."""
        say = lambda bk, man=MAN: SpotCheckJob(man, [self.rar], bk, tools())
        wrong = self.done(say(book("nope")), False).rows[0][1]
        other = bytearray(DATA)
        other[5] ^= 1
        version = self.done(say(book(), manifest_of(bytes(other), 256 * MB)), False).rows[0][1]
        self.burst(self.size * 0.5, 1000)
        damaged = self.done(say(book()), False).rows[0][1]
        self.assertEqual((wrong.key, version.key), ("spot.wrong_password", "spot.other_version"))
        self.says(damaged, "spot.bad_blocks", count=1, total=8)

    def test_wrong_password_then_right(self):
        j = self.restore(False, bk=book("nope"))
        self.assertEqual([p.number for p in j.locked_parts], [1, 2])
        self.says(j, "fill.wrong_password")
        self.restore(True, bk=book("nope", PASSWORD))

    def test_names_hidden_without_password(self):
        for pw in (["-p-"], ["-pwrong"]):
            r = subprocess.run([UNRAR, "lb", *pw, "--", self.rar], capture_output=True, stdin=subprocess.DEVNULL)
            self.assertNotIn(b"data", r.stdout)
            self.assertEqual(r.stdout.strip(), b"")
        self.assertNotIn(b"data.001", read(self.rar))
        self.assertEqual(tools().inner_names(self.rar, PASSWORD), ["data.001"])


class NoWinRar(Case):
    """A computer without WinRAR: RAR pieces are named as the reason, with both ways to go on, and nothing is created."""
    NAME = "norar"

    def setUp(self):
        super().setUp()
        self.data = rnd(70 * MB, 9)
        self.man = manifest_of(self.data, 64 * MB)
        self.out = os.path.join(self.folder("new"), "file")
        self.src = self.folder("pieces")

    def fake(self, n):
        """Looks like an encrypted RAR piece; without WinRAR nothing more can be known about it."""
        return write(os.path.join(self.src, "x.%03d.rar" % n), b"Rar!\x1a\x07\x01\x00" + bytes(5000))

    def raw(self, n):
        off, size = self.man.parts[n - 1][:2]
        return write(os.path.join(self.src, "x.%03d" % n), self.data[off:off + size])

    def test_tools_need_both_programs_in_one_folder(self):
        t = tools(False)
        self.assertEqual((t.rar, t.unrar, t.note.key), (None, None, "rar.not_found"))
        for fn, key in ((t.need_rar, "rar.needed_to_create"), (t.need_unrar, "rar.needed_to_read")):
            with self.assertRaises(C.CopyError) as e:
                fn()
            self.assertEqual(e.exception.key, key)
        d, version = self.folder("WinRAR"), R.file_version
        self.addCleanup(setattr, R, "file_version", version)
        rar, unrar = os.path.join(d, "Rar.exe"), os.path.join(d, "UnRAR.exe")
        write(rar, b"x")
        R.file_version = lambda p: (7, 30, 0, 0)
        self.assertEqual(R.RarTools(rar, search=False).note.key, "rar.no_unrar")
        write(unrar, b"x")
        t = R.RarTools(rar, search=False)
        self.assertEqual((t.rar, t.unrar, t.note.key), (rar, unrar, "rar.found"))
        for old in (rar, unrar):                            # one of the two is too old: neither is used
            R.file_version = lambda p: (7, 22, 0, 0) if p == old else (7, 30, 0, 0)
            t = R.RarTools(rar, search=False)
            self.assertEqual((t.rar, t.unrar, t.note.key), (None, None, "rar.too_old"))
        R.file_version = lambda p: (7, 23, 0, 0)
        self.assertEqual(R.RarTools(rar, search=False).rar, rar)

    def test_restore_from_rar_only(self):
        for n in (1, 2):
            self.fake(n)
        j = self.done(RestoreJob(self.man, [self.src], self.out, book(), tools(False)), False)
        self.assertEqual(self.says(j.fatal, "rar.two_ways")["count"], 2)
        self.assertEqual(os.listdir(self.p("new")), [])

    def test_repair_from_rar_only(self):
        bad = write(self.p("bad"), b"x" + self.data[1:])
        before = stamp(bad)
        self.fake(1)
        j = self.done(RepairJob(self.man, bad, [self.src], book(), tools(False)), False)
        self.says(j.fatal, "rar.two_ways", count=1)
        self.assertEqual(stamp(bad), before)

    def test_other_sources_are_still_used(self):
        self.raw(1)
        self.fake(2)
        j = self.done(RestoreJob(self.man, [self.src], self.out, book(), tools(False)), False)
        self.assertEqual((j.missing_parts, j.deletable), ([2], [1]))
        self.says(j.conclusion, "rar.two_ways", count=1)
        copy = write(self.p("copy"), self.data)
        self.done(RestoreJob(self.man, [self.src, copy], self.out, book(), tools(False)))
        self.assertTrue(read(self.out) == self.data)

    def test_spot_check_does_not_call_them_good(self):
        self.raw(1)
        self.fake(2)
        j = self.done(SpotCheckJob(self.man, [self.src], book(), tools(False)), False)
        self.assertEqual([(t.key, level) for _, t, level in j.rows], [("spot.intact_raw", "ok"), ("spot.no_tool", "warn")])
        self.says(j.conclusion, "rar.two_ways", count=1)
        self.silent(j, "spot.all_intact")

    def test_encrypted_split_is_refused(self):
        src, out = write(self.p("c"), self.data), self.folder("out")
        j = self.done(S.SplitJob(self.man, src, out, "x", S.RAR, [1, 2], book(), tools(False), None), False)
        self.assertEqual(j.fatal.key, "rar.needed_to_create")
        self.assertEqual(os.listdir(out), [])

    @needs_rar
    def test_extracted_with_another_program(self):
        """The second way: extract every piece into one folder (7-Zip gives the same data.001, data.002 ...), then use
        that folder as the source, without WinRAR."""
        src, out, x = write(self.p("c"), self.data), self.folder("out"), self.folder("extracted")
        self.done(S.SplitJob(self.man, src, out, "x", S.RAR, [1, 2], book(), tools(), None))
        for n in (1, 2):
            subprocess.run([UNRAR, "e", "-inul", os.path.join(out, "x.%03d.rar" % n), x + os.sep],
                           input=(PASSWORD + "\n").encode(), check=True)
        self.assertEqual(sorted(os.listdir(x)), ["data.001", "data.002"])
        self.done(SpotCheckJob(self.man, [x], book(), tools(False)))
        self.done(RestoreJob(self.man, [x], self.out, book(), tools(False)))
        self.assertTrue(read(self.out) == self.data)


@needs_rar
class Password(Case):
    NAME = "rarpw"

    def test_rules(self):
        for bad in ("", "a b", "密碼", 'a"b', "x" * 128, "ａ", "a\tb"):
            with self.assertRaises(C.CopyError, msg=repr(bad)) as e:
                R.validate_password(bad)
            if len(bad) > 3:
                self.assertNotIn(bad, str(e.exception))
        R.validate_password("x" * 127)
        self.assertNotIn(PASSWORD, repr(book()))

    def test_all_symbols_roundtrip(self):
        """Every allowed symbol reaches RAR correctly, and the file opens through another path."""
        chars = "".join(chr(c) for c in range(0x21, 0x7F) if chr(c) != '"')
        for pw in (chars[:60], chars[60:], "-p", "\\", "%PATH%", "'x'", "@a", "x" * 127):
            tools().self_test(self.d, pw)
        self.assertEqual(os.listdir(self.d), [])

    def test_first_gate_self_test(self):
        """Simulate a wrong variable name: the small RAR made before starting catches it and leaves nothing behind."""
        with self.assertRaises(C.CopyError) as e:
            self._broken(lambda: tools().self_test(self.d, PASSWORD))
        self.assertEqual(e.exception.key, "rartest.not_encrypted")
        self.assertEqual(os.listdir(self.d), [])

    def test_second_gate_header(self):
        """If the first check is skipped, the header check on each RAR must still catch it and delete that file."""
        data = rnd(70 * MB, 5)
        man = manifest_of(data, 64 * MB)
        src, out = write(self.p("c"), data), self.folder("out")
        t = tools()
        t.self_test = lambda *a: None
        j = S.SplitJob(man, src, out, "x", S.RAR, [1, 2], book(), t, None)
        self._broken(lambda: self.done(j, False))
        self.assertEqual(j.fatal.key, "rar.not_encrypted")
        self.assertEqual([n for n in os.listdir(out) if ".rar" in n], [])
        self.says(j.conclusion, "split.unencrypted_deleted")
        self.silent(j, "split.leftover")

    def test_unencrypted_file_that_cannot_be_deleted(self):
        """Never say that it was deleted if it is still there."""
        data = rnd(70 * MB, 5)
        man = manifest_of(data, 64 * MB)
        src, out = write(self.p("c"), data), self.folder("out")
        t = tools()
        t.self_test = lambda *a: None
        j = S.SplitJob(man, src, out, "x", S.RAR, [1, 2], book(), t, None)
        orig = os.remove

        def stuck(p, *a, **k):
            if str(p).endswith(".partial"):
                raise PermissionError(13, "in use")
            return orig(p, *a, **k)
        S.os.remove = stuck
        try:
            self._broken(lambda: self.done(j, False))
        finally:
            S.os.remove = orig
        self.assertEqual(j.fatal.key, "rar.not_encrypted")
        self.assertTrue([n for n in os.listdir(out) if n.endswith(".partial")])
        self.says(j.conclusion, "split.leftover")
        self.silent(j, "split.unencrypted_deleted")

    def _broken(self, fn):
        old, R.PASSWORD_ENV = R.PASSWORD_ENV, "RAR"         # WinRAR 7.30 ignores this name: no encryption, no error
        try:
            fn()
        finally:
            R.PASSWORD_ENV = old

    def test_password_never_leaks(self):
        """Run split, repair and restore once each: no password on any command line or in any produced file."""
        data = rnd(200 * MB, 6)
        man = manifest_of(data, 128 * MB)
        src, out, lists = write(self.p("c"), data), self.folder("out"), self.folder("清單")
        seen, stop = set(), threading.Event()

        def watch():
            while not stop.is_set():
                seen.update(children_command_lines(os.getpid()))
                time.sleep(0.01)
        t = threading.Thread(target=watch, daemon=True)
        t.start()
        jobs = [self.done(S.SplitJob(man, src, out, "x", S.RAR, [1, 2], book(), tools(), lists))]
        man.save(lists)
        with open(src, "r+b") as f:
            f.write(b"bad")
        jobs.append(self.done(RepairJob(man, src, [self.p("out", "x.001.rar")], book(), tools())))
        jobs.append(self.done(RestoreJob(man, [out], self.p("新檔"), book(), tools())))
        stop.set()
        t.join(patient(30))
        lines = "\n".join(seen)
        self.assertRegex(lines.lower(), r"\\rar\.exe")      # make sure child processes were really seen
        self.assertIn("unrar.exe", lines.lower())
        self.assertNotIn(PASSWORD, lines)
        for j in jobs:
            self.assertNotIn(PASSWORD, j.report() + repr(vars(j)["messages"]))
        secrets = [PASSWORD.encode(), PASSWORD.encode("utf-16-le")]
        for base, _, names in os.walk(self.d):
            for n in names:
                body = read(os.path.join(base, n))
                self.assertFalse(any(s in body for s in secrets), n)
        self.assertIsNone(jobs[0].password)

    def test_purge_makes_unrar_read_disk(self):
        """Purge the system cache before verifying: the first read after it is clearly slower than a cached one,
        which proves memory did not answer."""
        p = write(self.p("big"), rnd(512 * MB, 8))

        def speed():
            t = time.perf_counter()
            with open(p, "rb", buffering=0) as f:
                b = bytearray(8 * MB)
                while f.readinto(b):
                    pass
            return 512 / (time.perf_counter() - t)
        cached = max(speed() for _ in range(4))             # the best one: another program may be busy
        S.winfile.purge_cache(p)
        cold = speed()
        print("(cached %.0f MB/s, after purging %.0f MB/s)" % (cached, cold), end=" ")
        self.assertLess(cold, cached / 2)


assert unittest
if __name__ == "__main__":
    run_tests()
