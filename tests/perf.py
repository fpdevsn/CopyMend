# SPDX-License-Identifier: GPL-3.0-or-later
"""Performance measurement (about a minute; run it on its own): python tests\\perf.py

1. Fake files in memory: how fast the computation runs when checking several files at once (no drive involved).
   Goal: at least 1000 MB/s in total, so that the drives and not the computation set the speed.
2. SSD: speed and CPU use of checking one file and of syncing one target.
3. Speed of making one RAR (including read-back verification).
"""
import ctypes
import os
import shutil
import time

from helpers import *                                       # noqa: F401,F403
from helpers import C, M, MB, book, manifest_of, rnd, time_limit, tools, winfile, workdir, write
from engine import split as S
from engine.check import CheckJob
from engine.sync import SyncJob

time_limit(400)
D = workdir("perf")
CPUS = os.cpu_count()


def timed(name, job, size):
    a, c = time.perf_counter(), time.process_time()
    ok = job.run()
    t, cpu = time.perf_counter() - a, time.process_time() - c
    print("%-52s %7.0f MB/s  %5.1f s  CPU %4.0f%% (100%% = one core of %d)  %s"
          % (name, size / MB / t, t, cpu * 100 / t, CPUS, "ok" if ok else job.report()), flush=True)


class MemFile:
    """Fake file in memory: the same 64 MiB of content repeated."""
    unit = C.Buffer(64 * MB)
    size_ = 3 * C.GiB

    def __init__(self, path, write=False):
        pass

    def size(self):
        return self.size_

    def pread(self, addr, n, off):
        ctypes.memmove(addr, self.unit.addr + off % (64 * MB), n)
        return n

    def close(self):
        pass


chunk = rnd(64 * MB, 1)
MemFile.unit.mm[:] = chunk
real = winfile.RawFile
names = [write(os.path.join(D, "mem%d" % i), b"x") for i in range(5)]
winfile.RawFile = MemFile
man = SyncJob(names[0], [], os.path.join(D, "清單"), part_size=C.GiB)
timed("memory: all hashes of a manifest", man, MemFile.size_)
timed("memory: checking 5 files at once (total)", CheckJob(man.man, names), 5 * MemFile.size_)
winfile.RawFile = real

size = 2 * C.GiB
data = rnd(size, 2)
a, b = write(os.path.join(D, "a"), data), write(os.path.join(D, "b"), data[:C.GiB] + b"!" * MB + data[C.GiB + MB:])
del data
j = SyncJob(a, [b], os.path.join(D, "清單"), part_size=2 * C.GiB)
timed("SSD: sync 1 target (same drive, both phases)", j, size)
timed("SSD: check 1 file", CheckJob(j.man, [a]), size)
out = os.path.join(D, "out")
os.makedirs(out)
timed("SSD: make and verify one 2 GiB encrypted RAR", S.SplitJob(j.man, a, out, "x", S.RAR, [1], book(), tools(), None), size)
c = tools().create(os.path.join(out, "y.rar"), 1, 5, "abc123")
t = time.perf_counter()
with open(a, "rb") as f:
    while True:
        x = f.read(32 * MB)
        if not x:
            break
        c.write(memoryview(x))
c.finish()
print("  making only (source cached): %.0f MB/s" % (size / MB / (time.perf_counter() - t)))
t = time.perf_counter()
x = tools().extract(os.path.join(out, "y.rar"), "abc123")
buf = C.Buffer()
while x.read_into(buf.view) == C.BLOCK:
    pass
x.close()
print("  extracting with UnRAR (file cached): %.0f MB/s" % (size / MB / (time.perf_counter() - t)))
shutil.rmtree(D, ignore_errors=True)
assert manifest_of and M
