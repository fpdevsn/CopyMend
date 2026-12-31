# SPDX-License-Identifier: GPL-3.0-or-later
"""Check: read a file from start to end, verify it against the manifest and find which blocks are damaged.

FileCheck is the full re-read verification of one file, shared by four places:
the check function, the second stage of sync, the full check after a repair, and the full check after a restore.
"""
import hashlib
import threading

from blake3 import blake3

from i18n import join, tr

from . import common as C
from . import winfile
from .common import CopyError, HashWorker, Job, Pool, Track, Worker


class CheckResult:
    """Check result of one file. states is the state of each block (common.OK / BAD / UNREADABLE / MISSING)."""

    def __init__(self, man, actual_size, states):
        self.man, self.actual_size, self.states = man, actual_size, states
        self.blake3 = self.md5 = None       # whole-file hashes; None if a block is unreadable or the length differs
        self.digests = {}                   # mismatched block -> its BLAKE3 then; memory only, to detect later changes
        self.stamp = None                   # (size, modification time) at the time of the check
        self.path = None

    def _pick(self, *kinds):
        return [i for i, s in enumerate(self.states) if s in kinds] if any(k in self.states for k in kinds) else []

    @property
    def damaged(self):
        return self._pick(*C.DAMAGED)

    @property
    def differs(self):
        """Read without any error, but not what the manifest says. Not necessarily damage: mounting or editing the file after
        the manifest was made looks exactly the same."""
        return self._pick(C.BAD)

    @property
    def unreadable(self):
        return self._pick(C.UNREADABLE)

    @property
    def missing(self):
        return self._pick(C.MISSING)

    @property
    def size_ok(self):
        return self.actual_size == self.man.size

    @property
    def intact(self):
        """Intact: same length, every block actually read and matching, and whole-file BLAKE3 and MD5 matching too."""
        return (self.size_ok and self.states.count(C.OK) == self.man.nblocks
                and self.blake3 == self.man.blake3 and self.md5 == self.man.md5)

    @property
    def other_version(self):
        """The first and last blocks both differ: usually not damage, but a file that was changed after the manifest
        was made. An encrypted container whose password was changed is one example: both the header and the backup
        header at the end of the file change."""
        return self.states[0] == C.BAD and self.states[-1] == C.BAD

    @property
    def version_doubt(self):
        """Whether this file may not be the version in the manifest: "" (no doubt), "other" (first and last blocks both
        differ) or "unsure" (cannot be determined). doubt_text() gives the explanation.
        The check result and the question asked before a repair share this one judgement.

        As long as one of the first and last blocks was actually read and matches, it is certainly the same version.
        If neither matches it cannot be certain, including when they are unreadable or missing: a repair would turn a
        newer version back into old content, which would then match the old manifest exactly and could not be detected
        afterwards.
        """
        if C.OK in (self.states[0], self.states[-1]):
            return ""
        return "other" if self.other_version else "unsure"

    @property
    def maybe_changed(self):
        """Whether to say that the differences may be new content. With a version doubt, doubt_text() says more than that."""
        return bool(self.differs) and not self.version_doubt

    def summary(self):
        if self.intact:
            return tr("check.sum.intact")
        parts = []
        if self.differs:
            parts.append(tr("check.sum.damaged", count=len(self.differs)))
        if self.unreadable:
            parts.append(tr("check.sum.unreadable", count=len(self.unreadable)))
        if not self.size_ok:
            d = self.actual_size - self.man.size
            parts.append(tr("check.sum.longer" if d > 0 else "check.sum.shorter", bytes=C.commas(abs(d))))
        return join(parts) if parts else tr("check.sum.hash_mismatch")

    def detail_lines(self, limit=60):
        """Where the damage is: block numbers, offset, and which piece file they belong to."""
        runs = []
        for i in self.damaged:
            p = self.man.part_of(i)
            if runs and runs[-1][1] == i - 1 and runs[-1][2:] == [p, self.states[i]]:
                runs[-1][1] = i
            else:
                runs.append([i, i, p, self.states[i]])
        why = {C.BAD: "check.line.differs", C.UNREADABLE: "check.line.unreadable", C.MISSING: "check.line.missing"}
        out = [tr(why[s], blocks=C.blocks_text(a, b), offset=C.commas(a * C.BLOCK), piece="%03d" % (p + 1))
               for a, b, p, s in runs[:limit]]
        if len(runs) > limit:
            out.append(tr("list.more", count=len(runs) - limit))
        return out


def look(f, man, i, buf, clock, stopped):
    """Re-read one block and return (state, actual BLAKE3 if the content does not match)."""
    n = man.block_len(i)
    if i * C.BLOCK + n > f.size():
        return C.MISSING, None
    if not C.read_resilient(f, buf.addr, n, i * C.BLOCK, clock, stopped):
        return C.UNREADABLE, None
    d = blake3(buf.view[:n], max_threads=4).digest()
    return (C.OK, None) if d == man.blocks[i] else (C.BAD, d)


def unchanged(f, r, clock, stopped, again=False):
    """Before relying on an existing check result: re-read the first block, the last block and every block recorded as
    damaged; states and hashes must all match the record.

    Size and modification time alone are not enough: some programs restore a file's modification time after changing
    it (VeraCrypt does so by default). Returns False if stopped midway.
    again: this was confirmed only just now. This time unreadable blocks get just one whole-block read, without the
    long retries with smaller ranges: still unreadable counts as unchanged; readable means the state has changed
    (the whole file may have been replaced), so the result is void.
    """
    if f.size() != r.actual_size:
        return False
    buf = C.Buffer()
    for i in sorted({0, r.man.nblocks - 1, *r.damaged}):
        if again and r.states[i] == C.UNREADABLE:
            try:
                C.read_exact(f, buf.addr, r.man.block_len(i), i * C.BLOCK, clock)
            except OSError as e:
                if C.device_gone(e):
                    raise
                if stopped():
                    return False
                continue
            return False
        got = look(f, r.man, i, buf, clock, stopped)
        if stopped() or got != (r.states[i], r.digests.get(i)):
            return False
    return True


def doubt_text(code):
    """The explanation for CheckResult.version_doubt; an empty string when there is no doubt."""
    return tr("doubt." + code) if code else ""


class _Compare(Worker):
    """Compare each block's BLAKE3 with the manifest; for mismatches, also record the actual hash."""

    def __init__(self, job, states, digests):
        super().__init__(job, "blocks")
        self.states, self.digests = states, digests

    def process(self, b):
        d = blake3(b.view[:b.length]).digest()
        good = d == self.job.man.blocks[b.index]
        if not good:
            self.digests[b.index] = d
        self.states[b.index] = C.OK if good else C.BAD

    def finish(self):
        return True


class FileCheck:
    """Fully re-read an open file and verify it against the manifest. Reading happens on the caller's thread and three
    other threads do the computing, so reading does not have to stop and wait.

    owner: object providing io_since, which the watchdog looks at; stopped: returning True aborts.
    """
    DEPTH = 5                               # at most five 32 MiB blocks per file, regardless of file size

    def __init__(self, f, man, states, stopped, owner=None):
        self.f, self.man, self.states = f, man, states
        self.stopped = stopped
        self.owner = owner or self
        self.io_since = None
        self.done = 0
        self.cancelled = False              # part of the interface Worker expects
        self.pool = Pool(self.DEPTH)

    def stopping(self):
        return self.stopped()

    def run(self):
        """Return a CheckResult, or None if stopped midway. Errors such as a vanished device are raised."""
        man, actual = self.man, self.f.size()
        res = CheckResult(man, actual, self.states)
        cmp_ = _Compare(self, self.states, res.digests)
        whole = [HashWorker(self, "BLAKE3", blake3()), HashWorker(self, "MD5", hashlib.md5())]
        workers = [cmp_] + whole
        for w in workers:
            w.start()
        feed_whole = actual == man.size
        try:
            for i in range(man.nblocks):
                off, n = i * C.BLOCK, man.block_len(i)
                if off + n > actual:
                    self.states[i] = C.MISSING
                    self.done += n
                    continue
                b = self.pool.get(self.stopped)
                if b is None:
                    return None
                b.offset, b.length, b.index = off, n, i
                got = False
                try:
                    got = C.read_resilient(self.f, b.addr, n, off, self.owner, self.stopped)
                finally:
                    if not got:
                        self.pool.give_back(b)      # return it on read failure, raised error or stop midway
                if not got:
                    if self.stopped():
                        return None
                    self.states[i] = C.UNREADABLE
                    feed_whole = False              # a section is missing, so the whole-file hash cannot be computed
                    self.done += n
                    continue
                users = [cmp_] + (whole if feed_whole else [])
                self.pool.hold(b, len(users))
                for w in users:
                    w.offer(b)
                self.done += n
        finally:
            for w in workers:
                w.offer(None)
            for w in workers:                       # even on stop or error, wait for all blocks to be freed (max 5, quick)
                w.finished.wait()
        for w in workers:
            if w.error:
                raise CopyError("job.hash_failed", error=w.error)
        if self.stopped():
            return None
        if C.UNREAD in self.states:
            raise CopyError("check.block_skipped")
        if feed_whole:
            res.blake3, res.md5 = whole[0].digest, whole[1].digest
        return res


class CheckJob(Job):
    """Check one or more files against the same manifest. The files are processed at the same time without waiting for
    each other; all are opened read-only."""
    KIND = "check"

    class _One(threading.Thread):
        def __init__(self, job, k, path, track):
            super().__init__(daemon=True)
            self.job, self.k, self.path, self.track = job, k, path, track
            self.tag = C.drive_tag(path)
            self.io_since = None
            self.error = self.result = self.check = None
            self.dropped = False
            self.over = threading.Event()

        def stopped(self):
            return self.job.stopping() or self.dropped

        def run(self):
            f = None
            try:
                stamp = C.file_stamp(self.path)
                f = winfile.RawFile(self.path)
                self.check = FileCheck(f, self.job.man, self.track.states, self.stopped, self)
                r = self.check.run()
                if r and not self.dropped:
                    r.stamp, r.path = stamp, self.path
                    self.result = r
            except Exception as e:                          # noqa: BLE001
                if not self.dropped:
                    self.error = tr("winerr.file_not_found") if isinstance(e, FileNotFoundError) else C.error_text(e)
            finally:
                self.io_since = None
                if f:
                    f.close()
                self.over.set()

        def drop(self, msg):
            self.dropped, self.error = True, msg
            self.over.set()

        @property
        def done(self):
            return self.check.done if self.check else 0

    def __init__(self, man, paths):
        super().__init__()
        self.man, self.paths = man, list(paths)
        self.tracks = [Track(tr("name.file", number=i), p, "read", man.nblocks) for i, p in enumerate(self.paths, 1)]
        self.items = []

    def _work(self):
        if not self.paths:
            raise CopyError("check.no_files")
        if len({C.same_path_key(p) for p in self.paths}) != len(self.paths):
            raise CopyError("check.duplicates")
        self.begin("checking", self.man.size)
        self.items = [self._One(self, k, p, t) for k, (p, t) in enumerate(zip(self.paths, self.tracks), 1)]
        self.clocks = [self] + self.items
        for x in self.items:
            x.start()
        for x in self.items:
            x.over.wait()
        self._success = not self.stopping() and all(x.result for x in self.items)

    def _on_hang(self, clock):
        if clock is self:
            super()._on_hang(clock)
        else:
            clock.io_since = None
            clock.drop(tr("job.drive_skipped", count=self.IO_TIMEOUT))

    def _tick(self):
        live = [x for x in self.items if not x.over.is_set()] or self.items
        if live:
            low = min(live, key=lambda x: x.done)
            self.done = low.done
            self.slowest = tr("name.file_on", number=low.k, drive=low.tag) if len(self.items) > 1 else ""
        for x in self.items:
            if x.error:
                x.track.say(tr("check.track.failed", error=x.error), "bad")
            elif x.result:
                r = x.result
                x.track.say(r.summary(), "ok" if r.intact else "bad")
            else:
                n, dead = x.track.states.count(C.BAD), x.track.states.count(C.UNREADABLE)
                x.track.say(tr("job.cancelled") if self.cancelled else
                            join([tr("check.track.found", count=n) if n else tr("check.track.running"),
                                  tr("check.sum.unreadable", count=dead) if dead else ""]), "bad" if n or dead else "dim")

    def _finish(self):
        self._tick()
        if self.stopping():
            return
        good = [x for x in self.items if x.result and x.result.intact]
        failed = [x for x in self.items if x.error]
        bad = len(self.items) - len(good) - len(failed)
        if len(good) == len(self.items):
            self.conclude(tr("check.all_intact", count=len(good)) if len(good) > 1 else tr("check.intact"), "ok")
        else:
            words = [tr("check.n_intact", count=len(good))] if good else []
            words += [tr("check.n_damaged", count=bad)] if bad else []
            words += [tr("check.n_failed", count=len(failed))] if failed else []
            self.conclude(join([tr("check.finished")] + words), "bad")

    # Results
    def results(self):
        return [x.result for x in self.items if x.result]

    def good_elsewhere(self):
        """Which files have a good copy of each bad block: [(block number, [bad file numbers], [good file numbers])]."""
        done = [(x.k, x.result) for x in self.items if x.result]
        out = []
        for i in sorted({i for _, r in done for i in r.damaged}):
            out.append((i, [k for k, r in done if r.states[i] != C.OK], [k for k, r in done if r.states[i] == C.OK]))
        return out

    def elsewhere_lines(self, limit=60):
        rows, runs = self.good_elsewhere(), []
        for i, bad, good in rows:
            dead = any(x.result.states[i] == C.UNREADABLE for x in self.items if x.result)
            if runs and runs[-1][1] == i - 1 and runs[-1][2:] == [bad, good, dead]:
                runs[-1][1] = i
            else:
                runs.append([i, i, bad, good, dead])
        name = lambda ks: C.list_text(tr("name.file", number=k) for k in ks)
        some, none = ("check.elsewhere", "check.elsewhere_unreadable"), ("check.nowhere", "check.nowhere_unreadable")
        out = [tr(some[dead], blocks=C.blocks_text(a, b), bad=name(bad), good=name(good)) if good else
               tr(none[dead], blocks=C.blocks_text(a, b), bad=name(bad)) for a, b, bad, good, dead in runs[:limit]]
        return out + ([tr("list.more", count=len(runs) - limit)] if len(runs) > limit else [])

    def _report_body(self):
        m = self.man
        out = [tr("report.manifest", version=m.version, created=m.created_text(), bytes=C.commas(m.size))]
        for x in self.items:
            out += ["", "[%s] %s" % (tr("name.file_on", number=x.k, drive=x.tag),
                                     x.error or (x.result.summary() if x.result else tr("job.cancelled")))]
            r = x.result
            if r:
                out += ["  " + hash_line(r, name, a, b) for name, a, b in (("BLAKE3", r.blake3, m.blake3), ("MD5", r.md5, m.md5))]
                if r.version_doubt:
                    out.append("  " + doubt_text(r.version_doubt))
                if r.maybe_changed:
                    out.append("  " + tr("check.maybe_changed"))
                out += ["  " + t for t in r.detail_lines(200)]
        if len(self.items) > 1:
            lines = self.elsewhere_lines(200)
            if lines:
                out += ["", tr("report.elsewhere")] + ["  " + t for t in lines]
        return out


def hash_line(result, name, value, want):
    """Report line: a whole-file hash and whether it matches the manifest."""
    if value:
        return tr("hash.matches" if value == want else "hash.differs", name=name, hash=value)
    return tr("hash.none_unreadable" if result.size_ok else "hash.none_length", name=name)
