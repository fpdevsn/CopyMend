# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared by the tests: fake data, temp folders, fault injection layer. All files go only into test_tmp\\.

Tests compare translation keys, codes and numbers, never the words on screen. Setting COPYMEND_GARBAGE=1 replaces every
text by meaningless characters, and all engine tests must still pass (run_all.py --garbage does this).
COPYMEND_NO_WINRAR=1 behaves as if WinRAR were not installed.
COPYMEND_PATIENCE=5 makes the time limits longer (limits.py). COPYMEND_SLOW_DRIVE=40 pretends that all files are on one drive
that reads and writes 40 MiB/s; all tests must pass on it.
Some file and folder names are Chinese on purpose, to cover paths outside ASCII.
"""
import atexit
import ctypes
import faulthandler
import hashlib
import os
import shutil
import sys
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
for s in (sys.stdout, sys.stderr):
    if hasattr(s, "reconfigure"):
        s.reconfigure(encoding="utf-8", errors="replace")

import limits                                               # noqa: E402
from limits import patient, run_child                       # noqa: E402
from blake3 import blake3                                   # noqa: E402

import i18n                                                 # noqa: E402
from engine import common as C, manifest as M, rar as R, winfile     # noqa: E402


class Garbage(dict):
    """A translation table in which every key exists and no text means anything."""

    def __contains__(self, key):
        return True

    def __getitem__(self, key):
        return "\u25a6%s\u25a6" % hashlib.md5(key.encode()).hexdigest()[:4].translate({c: 0x2460 + c % 20 for c in range(128)})


if os.environ.get("COPYMEND_GARBAGE"):
    i18n.install(Garbage())
if os.environ.get("COPYMEND_NO_WINRAR"):
    R._candidates = lambda: ()

MB = C.MiB
TEMP = os.path.join(ROOT, "test_tmp")
PASSWORD = "Test-Pw_9!x#%&"                                 # fake password for tests
UNRAR = os.path.join(os.environ.get("ProgramFiles", ""), "WinRAR", "UnRAR.exe")
PY = sys.executable


HAS_RAR = bool(R.RarTools().rar)
needs_rar = unittest.skipUnless(HAS_RAR, "WinRAR is not installed")


def time_limit(seconds):
    """Time limit for each test process: when exceeded, print where it is stuck and exit."""
    faulthandler.dump_traceback_later(seconds, exit=True)


def workdir(name):
    d = os.path.join(TEMP, "%s_%d" % (name, os.getpid()))
    os.makedirs(d, exist_ok=True)
    atexit.register(shutil.rmtree, d, True)
    return d


# ───────── Fault injection: a layer wrapped around the real winfile ─────────
FAULT = {}                                                  # path -> fn(op, offset, file object)
SLOW_DRIVE = float(os.environ.get("COPYMEND_SLOW_DRIVE") or 0) * MB
_drive, _drive_free = threading.Lock(), [0.0]


def drag(n):
    """COPYMEND_SLOW_DRIVE: every access waits for its turn, as on a slow drive shared by all files."""
    if SLOW_DRIVE:
        with _drive:
            now = time.monotonic()
            _drive_free[0] = max(now, _drive_free[0]) + n / SLOW_DRIVE
            wait = _drive_free[0] - now
        time.sleep(wait)


class FaultFile(winfile.RawFile):
    def __init__(self, path, write=False):
        self.path, self.writable = path, write
        super().__init__(path, write)

    def _f(self, op, off):
        fn = FAULT.get(self.path)
        if fn:
            fn(op, off, self)

    def pread(self, addr, n, off):
        assert addr % 4096 == 0 and n % 4096 == 0 and off % 4096 == 0
        self._f("r", off)
        drag(n)
        return super().pread(addr, n, off)

    def pwrite(self, addr, n, off):
        assert self.writable and addr % 4096 == 0 and n % 4096 == 0 and off % 4096 == 0
        self._f("w", off)
        drag(n)
        super().pwrite(addr, n, off)

    def set_size(self, n):
        self._f("size", n)
        super().set_size(n)

    def flush(self):
        self._f("flush", 0)
        super().flush()


winfile.RawFile = FaultFile


def bad_sector():
    return winfile.FileError("file.read_failed", 23, position="0")


def gone():
    """The drive was unplugged."""
    return winfile.FileError("file.read_failed", 1167, position="0")


def broken():
    """A failure without any Windows error code."""
    return OSError("simulated failure")


def throw(e):
    """For use in a lambda."""
    raise e


def _note_job(job, run=C.Job.run):
    Stuck.job = job
    return run(job)


C.Job.run = _note_job


class Stuck:
    """A drive that stops answering: the first access to path for which when(op, offset) is true does not return.

    IO_TIMEOUT stays as it is, because a shorter one would also give up good drives on a slow computer. Only the stuck access
    is made to look old, by moving back the time at which it began. real=True instead waits for one real second, for jobs in
    which nothing else is being read or written at that moment.
    """
    job = None                                              # the job that is running
    all = []

    def __init__(self, path, when, real=False):
        self.when, self.real = when, real
        self.thread, self.watched, self.answered, self.expired = None, False, threading.Event(), False
        self.after = []                                     # what the thread did after the drive answered again
        Stuck.all.append(self)
        if path:
            FAULT[path] = self

    def __call__(self, op, off, _=None):
        me = threading.current_thread()
        if self.thread:
            if self.answered.is_set() and me is self.thread:
                self.after.append((op, off))
            return
        if not self.when(op, off):
            return
        self.thread, job = me, self.job
        clock = me if me in job.clocks else job
        self.watched = clock.io_since is not None
        if self.real:
            job.IO_TIMEOUT = 1
        elif self.watched:
            clock.io_since -= job.IO_TIMEOUT + 1
        self.expired = not self.answered.wait(patient(90))

    def release(self):
        """The drive answers again. Waits until the thread has ended."""
        self.answered.set()
        if self.thread:
            self.thread.join(patient(60))


def poke(f, pos, data=None):
    """Change bytes on disk through the same exclusive file object (imitates content on the drive going bad by itself)."""
    b = C.Buffer(8192)
    start = pos // 4096 * 4096
    winfile_pread = super(FaultFile, f).pread
    winfile_pread(b.addr, 4096, start)
    b.mm[pos - start] ^= 1
    super(FaultFile, f).pwrite(b.addr, 4096, start)


# ───────── Fake data ─────────

def rnd(size, seed):
    """Bytes that look random, always the same for one seed. (BLAKE3 can produce any length, much faster than random.)"""
    return blake3(b"fake data %d" % seed).digest(length=size)


# Writing large fake files took half of the time of some tests, and most of them have nearly the same content. So the large
# files of a finished test are kept, and the next test gets one of them after it was compared in full and corrected.
STOCK_FROM, STOCK_FILES = 32 * MB, 4
_stock, _written = [], set()


def write(path, data):
    if len(data) >= STOCK_FROM and not os.path.exists(path):
        _written.add(path)
        if _from_stock(path, data):
            return path
    with open(path, "wb") as f:
        f.write(data)
    return path


def _from_stock(path, data):
    size = len(data)
    spots = [size * (2 * i + 1) // 16 for i in range(8)]

    def alike(p):
        if abs(os.path.getsize(p) - size) > MB:
            return False
        with open(p, "rb") as f:
            return sum(f.seek(s) == s and f.read(64) == data[s:s + 64] for s in spots) >= 6
    p = next((p for p in _stock if alike(p)), None)
    if not p:
        return False
    _stock.remove(p)
    os.replace(p, path)
    step = 256 * 1024
    now = bytearray(step)
    with open(path, "r+b", buffering=0) as f:
        for off in range(0, size, step):
            want = data[off:off + step]
            n = f.readinto(now)
            if n < len(want) or now[:len(want)] != want:
                f.seek(off)
                f.write(want)
        f.truncate(size)
    os.utime(path)                                          # a new file, as far as the test is concerned
    return True


def _keep_files():
    """At the end of a test: keep its large ordinary files for the next one."""
    folder = os.path.join(workdir("stock"))
    for p in sorted(_written):
        try:
            if len(_stock) < STOCK_FILES and os.stat(p).st_file_attributes & ~0x2020 == 0:      # only "archive", "not indexed"
                kept = os.path.join(folder, "%d_%d" % (len(_stock), time.monotonic_ns()))
                os.replace(p, kept)
                _stock.append(kept)
        except OSError:
            pass                                            # deleted by the test, or still open: not kept
    _written.clear()


def read(path):
    with open(path, "rb") as f:
        return f.read()


def flip(path, *offsets):
    with open(path, "r+b") as f:
        for off in offsets:
            f.seek(off)
            c = f.read(1)
            f.seek(off)
            f.write(bytes([c[0] ^ 1]))


def manifest_of(data, part_size):
    """A separate, simple implementation used to check the manifest produced by the engine."""
    cut = lambda n: [data[i:i + n] for i in range(0, len(data), n)]
    parts, pos = [], 0
    for x in cut(part_size):
        parts.append((pos, len(x), blake3(x).hexdigest(), hashlib.md5(x).hexdigest()))
        pos += len(x)
    return M.Manifest(len(data), part_size, blake3(data).hexdigest(), hashlib.md5(data).hexdigest(), parts,
                      [blake3(x).digest() for x in cut(C.BLOCK)])


def stamp(path):
    s = os.stat(path)
    return s.st_size, s.st_mtime_ns, blake3(read(path), max_threads=4).hexdigest()


def tools(rar=True):
    """The WinRAR of this computer, or none at all."""
    return R.RarTools() if rar else R.RarTools(search=False)


# ───────── What a job told the user, as keys and parameters ─────────

def heard(fn):
    """Every (key, parameters) used while fn() runs."""
    seen, orig = [], i18n._rebuild

    def spy(shown, key="", params=None, parts=()):
        if key:
            seen.append((key, params or {}))
        return orig(shown, key, params, parts)
    i18n._rebuild = spy
    try:
        fn()
    finally:
        i18n._rebuild = orig
    return seen


def said(x):
    """Everything a job says in its conclusion, error, messages and report; or everything in one text."""
    if x is None or isinstance(x, str):
        return [(t.key, t.params) for t in x.walk() if t.key] if isinstance(x, i18n.Text) else []
    return [y for t in [x.conclusion, x.fatal, *x.messages] for y in (said(t) if t else [])] + heard(x.report)


def said_deletable(job):
    """Numbers of the pieces the user is told may be deleted."""
    return sorted({n for k, p in said(job) if k == "restore.deletable" for n in p["pieces"].nums})


def book(*pws):
    b = R.PasswordBook()
    for p in reversed(pws or (PASSWORD,)):
        b.add(p)
    return b


class Case(unittest.TestCase):
    NAME = "case"

    def setUp(self):
        self.d = os.path.join(workdir(self.NAME), self._testMethodName)
        shutil.rmtree(self.d, ignore_errors=True)
        os.makedirs(self.d)
        FAULT.clear()
        C.Job.IO_TIMEOUT = 180

    def tearDown(self):
        FAULT.clear()
        for s in Stuck.all:
            s.release()
        Stuck.all.clear()
        _keep_files()
        shutil.rmtree(self.d, ignore_errors=True)

    def p(self, *names):
        return os.path.join(self.d, *names)

    def folder(self, name):
        os.makedirs(self.p(name), exist_ok=True)
        return self.p(name)

    def says(self, x, key, **params):
        """x (a job or a text) says this, with these parameters. Returns all parameters of the first match."""
        hits = [p for k, p in said(x) if k == key]
        good = [p for p in hits if all(p.get(n) == v for n, v in params.items())]
        self.assertTrue(good, "%s %s was not said; %s" % (key, params, hits or sorted({k for k, _ in said(x)})))
        return good[0]

    def silent(self, x, *keys):
        """x says none of these."""
        self.assertEqual([k for k, _ in said(x) if k in keys], [])

    def given_up(self, stuck):
        """The job ended without waiting for the access that is stuck. Then the drive answers again; returns what the thread
        still did."""
        self.assertTrue(stuck.thread, "nothing got stuck")
        self.assertTrue(stuck.watched, "the watchdog does not see this access")
        self.assertFalse(stuck.expired, "the job waited for the drive")
        stuck.release()
        self.assertFalse(stuck.thread.is_alive(), "the thread does not end")
        return stuck.after

    def done(self, job, ok=True):
        """Run and check the result; print the report on failure."""
        got = job.run()
        self.assertEqual(got, ok, job.report())
        return job


def run_tests(limit=300):
    time_limit(patient(limit))
    limits.main()


__all__ = [n for n in dir() if not n.startswith("__")]
assert ctypes and threading
