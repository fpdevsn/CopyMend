# SPDX-License-Identifier: GPL-3.0-or-later
"""Sync: one source to several targets, writing only the parts that differ; the manifest is produced at the same time.

Data flow:
    source drive ──read once──> block pool ──same memory──┬─> hashes the manifest needs (whole file, each part, each block)
                                                          ├─> target 1: read same position, compare, write only differences
                                                          └─> target 2 ...
Each block is recycled only after all its users are done with it; the slowest one sets the overall speed.

Second stage (can be turned off): each target is re-read from start to end and verified against the manifest just made
(the same code as the check function).
Targets may all be left empty, in which case this simply creates a manifest for the file.
"""
import os
import threading
import time

from blake3 import blake3

from i18n import join, tr

from . import common as C
from . import manifest as M
from . import winfile
from .check import FileCheck, hash_line
from .common import ALIGN, BLOCK, GiB, MiB, SUB, Buffer, CopyError, Job, Pool, Track, Worker, align_up


class TargetWorker(Worker):
    """Read the same position of the target file, compare byte by byte with the source, and write back only the
    differing parts."""

    def __init__(self, job, name, f, track):
        super().__init__(job, name)
        self.f, self.track = f, track
        self.buf = Buffer(BLOCK)
        self.changed = []           # (offset, length, BLAKE3 of the source content)
        self.changed_bytes = 0
        self.verified_bytes = 0
        self.check = None           # the second stage's FileCheck
        self.result = None          # the second stage's CheckResult
        self.extra = 0              # comparing only: zero bytes past the end that a real run would cut off

    @property
    def hashed_bytes(self):
        return self.check.done if self.check else 0

    @property
    def different(self):
        return bool(self.changed_bytes or self.extra)

    def _dead(self):
        """The watchdog has given up on this drive: when a stuck write recovers, the file must not be changed any more.
        (On cancel, the section in hand is written to completion.)"""
        return self.abandoned or self.job.fatal is not None

    def process(self, b):
        C.read_exact(self.f, self.buf.addr, b.length, b.offset, self)
        if winfile.memequal(self.buf.addr, b.addr, b.length):
            self.track.states[b.index] = C.OK
            return
        runs = []
        for s in range(0, b.length, SUB):
            n = min(SUB, b.length - s)
            if winfile.memequal(self.buf.addr + s, b.addr + s, n):
                continue
            if runs and runs[-1][0] + runs[-1][1] == s:
                runs[-1][1] += n
            else:
                runs.append([s, n])
        total = sum(n for _, n in runs)
        if self.changed_bytes + total > self.job.max_change:
            raise CopyError("sync.over_limit_compare" if self.job.dry_run else "sync.over_limit",
                            limit="%.1f GiB" % (self.job.max_change / GiB))
        for s, n in runs:
            if not self.alive_ok or self.job.stopping():
                return
            pos = b.offset + s
            if not self.job.dry_run:
                C.write_all(self.f, b.addr + s, align_up(n), pos, self, self._dead)     # the reader zeroed the tail padding
                if n % ALIGN:
                    self.io_since = time.monotonic()
                    self.f.set_size(self.job.size)              # only at the end of file; cut back to original length
                self.io_since = None
            self.changed.append((pos, n, blake3(b.view[s:s + n]).digest()))
            self.changed_bytes += n
        self.track.states[b.index] = C.DIFF if self.job.dry_run else C.FIXED

    def finish(self):
        """The unchanged parts were already read from the drive and compared; here the written parts are read back
        and verified."""
        if self.job.dry_run:
            return True
        self.state = "verifying_changes"
        self.io_since = time.monotonic()
        self.f.flush()
        self.io_since = None
        for pos, n, want in self.changed:
            if self.job.stopping() or not self.alive_ok:
                return False
            C.read_exact(self.f, self.buf.addr, n, pos, self)
            if blake3(self.buf.view[:n]).digest() != want:
                raise CopyError("verify.read_back_differs", position=C.commas(pos))
            self.verified_bytes += n
        if self.verified_bytes != self.changed_bytes:
            raise CopyError("verify.part_missed")
        if self.f.size() != self.job.size:
            raise CopyError("verify.wrong_length")
        return self._full_check() if self.job.full_hash else True

    def _full_check(self):
        """Second stage: check the whole target against the manifest just made, so a hash mismatch can be traced to
        specific blocks."""
        self.state = "waiting_manifest"
        while not self.job.manifest_ready.wait(0.2):
            if self.job.stopping() or not self.alive_ok:
                return False
        man = self.job.man
        if man is None:
            return False
        self.state = "verifying"
        states = bytearray(man.nblocks)
        self.check = FileCheck(self.f, man, states, lambda: self.job.stopping() or self.abandoned, self)
        self.result = self.check.run()
        if self.result is None:
            return False
        if not self.result.intact:
            bad = self.result.damaged
            for i in bad:
                self.track.states[i] = states[i]
            raise CopyError(join([tr("sync.full_check_failed"),
                                  tr("sync.bad_blocks", blocks=C.ranges_text(bad, 6, 20)) if bad else ""]))
        return True

    def cleanup(self):
        self.f.close()


class SyncJob(Job):
    KIND = "sync"
    SAMPLES = 32
    MIN_SAME = 0.75             # sampled before starting; refuse if the matching ratio is below this

    def __init__(self, source, targets, manifest_dir, part_size=M.PART_DEFAULT, dry_run=False, full_hash=True,
                 buffer_bytes=C.POOL_BYTES, max_change=GiB):
        super().__init__()
        self.source, self.targets = source, list(targets)
        self.manifest_dir, self.part_size = manifest_dir, part_size
        self.dry_run = dry_run and bool(self.targets)
        self.full_hash = full_hash and not self.dry_run
        self.pool = Pool(max(8, min(buffer_bytes, C.POOL_BYTES) // BLOCK))
        self.max_change = max_change
        self.size = 0
        self.src = None
        self.read_bytes = 0
        self.extra = {}             # comparing only: number of the target -> zero bytes past the end
        self.man = self.manifest_path = self.manifest_error = None
        self.manifest_ready = threading.Event()
        self.builder, self.workers, self.outs = None, [], []
        self.reader = None
        if not self.targets:
            self.KIND = "manifest"
        self.tracks = [Track(tr("name.source"), source, "read", 0)] + [
            Track(tr("name.target", number=i), p, "read" if self.dry_run else "write", 0) for i, p in enumerate(self.targets, 1)]

    # ── Checks before starting ──
    def _preflight(self):
        paths = [C.same_path_key(p) for p in [self.source] + self.targets]
        if len(set(paths)) != len(paths):
            raise CopyError("sync.duplicates")
        if not self.dry_run:
            C.forbid_outputs([self.source], self.targets)
        try:
            self.src = winfile.RawFile(self.source)
        except OSError as e:
            raise CopyError("sync.source_error", error=C.error_text(e))
        self.size = self.src.size()
        if self.size == 0:
            raise CopyError("sync.source_empty")
        M.check_part_size(self.size, self.part_size)
        files, longer = [], []
        try:
            for i, p in enumerate(self.targets, 1):
                tag = tr("name.target_on", number=i, drive=C.drive_tag(p))
                try:
                    f = winfile.RawFile(p, write=not self.dry_run)
                except OSError as e:
                    raise CopyError("sync.target_error", target=tag, error=C.error_text(e))
                files.append((tag, f))
                if f.size() == self.size:
                    continue
                # A file whose length is not a multiple of 4096 gets less than 4096 bytes of extra zero padding if an
                # earlier run was interrupted while writing its end. Cut it back only if the excess is all zeros;
                # any content means we did not leave it there, so refuse. Comparing changes nothing and only mentions it
                if not C.tail_excess_is_zero(f, self.size, self):
                    raise CopyError("sync.target_size", target=tag)
                longer.append((tag, f))
                if self.dry_run:
                    self.extra[i - 1] = f.size() - self.size
            self._sample(files if self.size >= 64 * MiB else longer)
            for _, f in () if self.dry_run else longer:     # cut back only after sampling confirms it is the same file
                self.check_cancel()                         # cancel during the pre-start checks leaves everything untouched
                f.set_size(self.size)
            self.check_cancel()
        except BaseException:
            for _, f in files:
                f.close()
            raise
        return files

    def _sample(self, files):
        """Sample 1 MiB at each of 32 evenly spaced positions in the file. The head and tail are avoided, because they
        may legitimately differ (the headers of an encrypted container after a password change).

        Files below 64 MiB are sampled only if their end is to be cut off: 32 smaller stretches, or as many as a very small
        file has room for. Their content is compared only up to the length of the source.
        """
        if not files:
            return
        unit = min(MiB, max(ALIGN, self.size // (2 * self.SAMPLES) // ALIGN * ALIGN))
        spots = sorted({(self.size * (i + 1) // (self.SAMPLES + 1)) // ALIGN * ALIGN for i in range(self.SAMPLES)})
        a, b = Buffer(MiB), Buffer(MiB)
        same = [0] * len(files)                             # by position: the texts in "files" are only for display
        for off in spots:
            if self.cancelled:
                return
            n = min(unit, self.size - off)
            C.read_exact(self.src, a.addr, n, off, self)
            for k, (tag, f) in enumerate(files):
                try:
                    C.read_exact(f, b.addr, n, off, self)
                except OSError as e:
                    raise CopyError("sync.target_error", target=tag, error=C.error_text(e))
                same[k] += winfile.memequal(a.addr, b.addr, n)
        for (tag, _), n in zip(files, same):
            if n < len(spots) * self.MIN_SAME:
                raise CopyError("sync.not_a_copy", target=tag, samples=len(spots), same=n)

    # ── Reader ──
    class _Reader(threading.Thread):
        """Only this thread reads the source; the file is closed as soon as reading is done."""

        def __init__(self, job):
            super().__init__(daemon=True)
            self.job, self.io_since = job, None

        def run(self):
            j = self.job
            try:
                off = 0
                while off < j.size:
                    if j.outs and not any(w.alive_ok for w in j.outs):
                        raise CopyError("sync.all_targets_failed")
                    b = j.pool.get(j.stopping)
                    if b is None:
                        return
                    n, got = min(BLOCK, j.size - off), False
                    try:
                        C.read_exact(j.src, b.addr, n, off, self)
                        got = True
                    finally:
                        if not got:
                            j.pool.give_back(b)
                    C.pad_zero(b, n)
                    b.offset, b.length, b.index = off, n, off // BLOCK
                    users = [w for w in j.workers if w.alive_ok]
                    j.pool.hold(b, len(users))
                    for w in users:
                        if not w.offer(b):
                            j.pool.release(b)
                    j.tracks[0].states[b.index] = C.OK
                    off += n
                    j.read_bytes = off
            except Exception as e:                          # noqa: BLE001
                j.fatal = j.fatal or (e.text if isinstance(e, CopyError) and e.key == "sync.all_targets_failed" else
                                      tr("sync.source_error", error=C.error_text(e)))
            finally:
                self.io_since = None
                j.src.close()                               # the source is no longer needed, so release it at once
                for w in j.workers:
                    w.offer(None)

    def _on_hang(self, clock):
        if clock is self.reader:
            self.fatal = self.fatal or tr("sync.source_silent", count=self.IO_TIMEOUT)
        elif clock in self.outs:
            clock.io_since = None
            if not clock.finished.is_set():
                clock.abandon(tr("job.drive_skipped", count=self.IO_TIMEOUT))
        else:
            super()._on_hang(clock)

    # ── Main flow ──
    def _work(self):
        self.phase = "preflight"
        files = []
        try:
            files = self._preflight()
            self.builder = M.Builder(self, self.size, self.part_size)
        except BaseException:
            for _, f in files:
                f.close()
            if self.src:
                self.src.close()
            raise
        n = (self.size + BLOCK - 1) // BLOCK
        for t in self.tracks:
            t.states = bytearray(n)
        self.outs = [TargetWorker(self, tag, f, t) for (tag, f), t in zip(files, self.tracks[1:])]
        for k, n in self.extra.items():
            self.outs[k].extra = n
        self.workers = self.builder.workers + self.outs
        self.reader = self._Reader(self)
        self.clocks = [self, self.reader] + self.outs
        self.begin("comparing" if self.dry_run else "updating" if self.outs else "hashing", self.size)
        for w in self.workers:
            w.start()
        self.reader.start()
        while not self.builder.finished():
            for w in self.builder.workers:
                if w.error:
                    self.fatal = self.fatal or tr("job.hash_failed", error=w.error)
            time.sleep(0.05)
        if not self.stopping() and self.builder.complete():
            self.man = self.builder.build()
            try:
                self.manifest_path = self.man.save(self.manifest_dir)
                self.say(tr("sync.manifest_saved", version=self.man.version))
            except C.ERRORS as e:
                self.manifest_error = tr("sync.manifest_not_saved", error=C.error_text(e))
                self.say(self.manifest_error)
        self.manifest_ready.set()
        for w in self.outs:
            w.finished.wait()
        self._success = (not self.stopping() and self.read_bytes == self.size and self.man is not None
                         and self.manifest_error is None and all(w.alive_ok and w.state == "done" for w in self.outs))

    def _tick(self):
        live = [w for w in self.outs if w.alive_ok]
        if not self.builder:
            return
        two = bool(live) and self.full_hash and self.read_bytes == self.size and all(
            w.done_bytes == self.size for w in live)
        if two and self.phase != "verifying":
            self.begin("verifying", self.size)
        if live:
            low = min(live, key=lambda w: w.hashed_bytes if two else w.done_bytes)
            self.done = low.hashed_bytes if two else low.done_bytes
            self.slowest = low.label if len(live) > 1 else ""
        else:
            self.done = min(w.done_bytes for w in self.builder.workers)
        self.tracks[0].say(tr("sync.track.read", size=C.human(self.read_bytes)) if self.read_bytes < self.size else
                           tr("sync.track.source_done"), "ok")
        for w, t in zip(self.outs, self.tracks[1:]):
            t.verified = w.hashed_bytes / self.size
            if w.error:
                t.say(w.error, "bad")
                continue
            facts = [tr("state." + w.state), tr("sync.track.different", size=C.human(w.changed_bytes), count=len(w.changed))]
            if w.state == "verifying":
                facts.append(tr("sync.track.verified", percent="%.1f" % (w.hashed_bytes * 100 / self.size)))
            elif self.read_bytes - w.done_bytes > GiB:
                facts.append(tr("sync.track.behind", size=C.human(self.read_bytes - w.done_bytes)))
            if w.state == "done" and w.result:
                facts.append(tr("sync.track.same_hashes"))
            level = "dim" if w.state != "done" else "warn" if self.dry_run and w.different else "ok"
            t.say(join(facts, "gap"), level)

    def _finish(self):
        self.manifest_ready.set()
        self._tick()
        if self.cancelled:
            return
        done = [w for w in self.outs if w.alive_ok and w.state == "done"]
        if self.dry_run:
            if not self._success:
                self.conclude(tr("sync.compare_failed_because", error=self.fatal) if self.fatal else
                              tr("sync.compare_failed"), "bad")
            elif any(w.different for w in self.outs):
                self.conclude(tr("sync.compare_different"), "warn")
            else:
                self.conclude(tr("sync.compare_same"), "ok")
        elif self.fatal:
            return
        elif not self.outs:
            self.conclude(tr("sync.manifest_made", version=self.man.version) if self._success else
                          self.manifest_error or tr("sync.manifest_not_made"), "ok" if self._success else "bad")
        elif self._success:
            self.conclude(tr("sync.done_full" if self.full_hash else "sync.done_changes_only", count=len(done)), "ok")
        else:
            left = len(self.outs) - len(done)
            self.conclude(join([tr("sync.n_failed", count=left) if left else "", tr("sync.n_done", count=len(done)),
                                self.manifest_error]), "bad")

    def _report_body(self):
        mode = "manifest" if not self.targets else "compare" if self.dry_run else "full" if self.full_hash else "changes"
        m = self.man
        out = [tr("sync.mode." + mode), tr("report.source", drive=C.drive_tag(self.source), bytes=C.commas(self.size),
                                           read=C.commas(self.read_bytes))]
        if m:
            out += [join([tr("report.new_manifest", version=m.version, pieces=m.nparts, blocks=m.nblocks),
                          "" if self.manifest_path else tr("report.manifest_not_saved")]),
                    tr("hash.plain", name="BLAKE3", hash=m.blake3), tr("hash.plain", name="MD5", hash=m.md5)]
        for w in self.outs:
            out += ["", "[%s] %s" % (w.label, w.error or tr("state." + w.state)),
                    "  " + tr("report.compared", bytes=C.commas(w.done_bytes), changed=C.commas(w.changed_bytes),
                              count=len(w.changed))]
            if w.extra:
                out.append("  " + tr("sync.tail_extra", target=w.label, bytes=C.commas(w.extra)))
            if self.dry_run:
                continue
            out.append("  " + tr("report.changes_verified", bytes=C.commas(w.verified_bytes)))
            r = w.result
            if r:
                out += ["  " + hash_line(r, name, a, b) for name, a, b in (("BLAKE3", r.blake3, m.blake3), ("MD5", r.md5, m.md5))]
                out += ["  " + t for t in r.detail_lines(100)]
            elif self.full_hash:
                out.append("  " + tr("report.full_check_unfinished", bytes=C.commas(w.hashed_bytes)))
        return out
