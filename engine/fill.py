# SPDX-License-Identifier: GPL-3.0-or-later
"""Engine shared by repair and restore: writes the needed blocks from the available sources to the correct positions.

There are two kinds of source: another complete copy, or piece files (encrypted RAR, or raw split).
Everything to be written goes through Filler.offer(): only content whose hash matches the manifest enters the write queue.
It is the only way in for writes.
"""
import os
import queue
import re
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from blake3 import blake3

from i18n import join, tr

from . import common as C
from . import rar as R
from . import winfile
from .common import ALIGN, BLOCK, GiB, CopyError, align_up

RAW_HINT = re.compile(r"\.(\d{3})(?!\d)[^.]*$")
TEMP_DIR = "CopyMend_repair_tmp"
OTHER_VERSION = "other_version"         # a verdict code; see Filler.verdict


# ───────────────────────── Identifying piece files ─────────────────────────

class PartFile:
    """One piece file. index: which part it is (from 0; None if it cannot be identified).

    status: "ready" / "password" (wrong password, or none entered yet) /
    "damaged" (broken header; must be repaired before it can be read) /
    "no_tool" (a RAR, but WinRAR is not installed, so nothing can be said about its content).
    """

    def __init__(self, path, kind, index, status="ready", password=None):
        self.path, self.kind, self.index = path, kind, index
        self.status, self.password = status, password
        # file_stamp() of this very file, once it was read from start to end in this run and all of it was right; else None.
        # Only then may the user be told to delete it: a number in a name proves nothing about the content.
        self.proved = None

    @property
    def named(self):
        """The number in the external file name (what the user sees), or None. index says which part the content is;
        the two can differ."""
        return number_in_name(self.path)

    @property
    def number(self):
        return self.index + 1 if self.index is not None else None

    @property
    def label(self):
        return tr("name.piece", piece="%03d" % self.number) if self.number else tr("name.piece_unknown")


def number_in_name(path):
    name = os.path.basename(path)
    m = R.NAME_HINT.search(name) or RAW_HINT.search(name)
    return int(m.group(1)) if m else None


def number_carried(path):
    """The number a person would see in this name, even where number_in_name() finds none ("x.001.rar (1)", "x.001.bak").
    Used only to notice that several files carry the same number."""
    found = re.findall(r"\.(\d{3})(?!\d)", os.path.basename(path))
    return int(found[-1]) if found else None


def identify(path, man, book, tools):
    """Work out which part a file is; returns None if it is not a piece file.

    For RAR the inner name data.NNN is authoritative, so a renamed file is still recognised. For a raw split the extension
    is tried first, then a match on the hash of the first block.
    Whether the length is right is not judged here; the caller decides. Raises OSError when the file cannot be read,
    which must not be treated as "not a piece file".
    """
    name = os.path.basename(path)
    size = os.path.getsize(path)
    ok = lambda k: k if k is not None and 0 <= k < man.nparts else None
    hint = R.NAME_HINT.search(name)
    hint = ok(int(hint.group(1)) - 1) if hint else None
    head = R.read_header(path)
    if head.kind != "none" or name.lower().endswith(".rar"):
        if not tools.unrar:
            return PartFile(path, "rar", hint, "no_tool")
        if head.kind in ("none", "damaged"):
            return PartFile(path, "rar", hint, "damaged")
        pw = None
        if head.kind == "encrypted":
            pw = next((p for p in book.all() if head.password_ok(p) is not False), None)
            if pw is None:
                return PartFile(path, "rar", hint, "password")
        for n in tools.inner_names(path, pw):
            m = R.INNER_RE.match(n)
            if m:
                k = ok(int(m.group(1)) - 1)
                return PartFile(path, "rar", k, "ready", pw) if k is not None else None
        return PartFile(path, "rar", hint, "ready" if hint is not None else "damaged", pw)
    m = RAW_HINT.search(name)
    k = ok(int(m.group(1)) - 1) if m else None
    if k is not None:
        return PartFile(path, "raw", k)
    if size in {n for _, n, _, _ in man.parts} and size != man.size:
        with open(path, "rb") as f:
            d = blake3(f.read(BLOCK)).digest()
        hits = [p for p in range(man.nparts) if man.parts[p][1] == size and man.blocks[man.part_blocks(p)[0]] == d]
        if len(hits) == 1:
            return PartFile(path, "raw", hits[0])
    return None


class PieceRead:
    """What reading one piece file from start to end showed."""

    def __init__(self):
        self.states = {}                    # block -> C.OK / C.BAD / C.UNREADABLE
        self.size = None                    # raw piece file of the wrong length: its actual length (nothing was read then)
        self.more = False                   # RAR: extra data follows the right content
        self.rc = 0                         # RAR: exit code of UnRAR

    @property
    def intact(self):
        return bool(self.states) and all(s == C.OK for s in self.states.values()) and not self.more and not self.rc


def read_piece(job, man, tools, pf, seen):
    """Read a whole piece file and compare it with the manifest: length, every block and, for a RAR, that nothing follows.

    seen(block, state) is called after each block; it returns True to stop there. Raises OSError if reading breaks off, and
    stops with check_cancel() like everything else.
    """
    r, buf = PieceRead(), C.Buffer()
    start, length = man.parts[pf.index][:2]
    x = f = None
    try:
        if pf.kind == "rar":
            x = tools.extract(pf.path, pf.password)
            job.procs.add(x)
        else:
            f = winfile.RawFile(pf.path)
            if f.size() != length:
                r.size = f.size()
                return r
        for i in man.part_blocks(pf.index):
            job.check_cancel()
            n = man.block_len(i)
            if x:
                job.io_since = time.monotonic()
                got = x.read_into(buf.view[:n]) == n
                job.io_since = None
            else:
                got = C.read_resilient(f, buf.addr, n, i * BLOCK - start, job, job.stopping)
            job.check_cancel()                              # a killed UnRAR or a stop part way looks like a bad block
            ok = got and blake3(buf.view[:n]).digest() == man.blocks[i]
            r.states[i] = C.OK if ok else C.BAD if got or x else C.UNREADABLE
            if seen(i, r.states[i]):
                return r
        if x and r.intact:                                  # right content but extra data follows, so not our file
            job.io_since = time.monotonic()
            r.more = x.read_into(buf.view[:1]) != 0
    finally:
        job.io_since = None
        if f:
            f.close()
        if x:
            job.procs.discard(x)
            r.rc = x.close()
    job.check_cancel()
    return r


_SKIP = (".md5", ".txt", ".json", ".partial", ".jktmp", ".py", ".exe", ".zip")
_OWN = (".md5", ".split.json", ".progress.json", ".jktmp")           # this program's own side files; no need to tell the user


class Sources:
    """Turns the paths the user gave (files or folders) into a list of sources, keeping the user's order.

    spot: spot check. Piece files longer than the part size are listed too, not treated as copies or skipped.
    exclude: files that must not be used as sources (the one being repaired); skipped if it sits in a source folder.
    outputs: files that will be written this time. No file actually found in a folder may be any of them either
    (for example a hard link to the .partial).
    """

    def __init__(self, job, paths, man, book, tools, spot=False, exclude=(), outputs=()):
        self.items = []                     # ("copy", path) or ("part", PartFile)
        self.given = set()                  # files the user named directly (not found inside a folder)
        self.unreadable = []                # in use, bad sector or no permission; kept apart from "not a piece file"
        self.unrelated = 0                  # how many unrelated files are in the folders
        files, exclude = [], {C.same_path_key(p) for p in exclude}
        for p in paths:
            if os.path.isdir(p):
                for n in sorted(os.listdir(p), key=str.lower):
                    x, low = os.path.join(p, n), n.lower()
                    if os.path.isdir(x) or low.endswith(_OWN) or exclude and C.same_path_key(x) in exclude:
                        continue
                    if low.endswith(_SKIP):
                        self.unrelated += 1
                    else:
                        files.append((x, True))
            elif os.path.isfile(p):
                files.append((p, False))
                self.given.add(p)
            else:
                raise CopyError("sources.not_found")
        C.forbid_outputs([p for p, _ in files], outputs)
        named = {}                          # number in the file name -> files; includes unreadable, locked, unidentified
        for p, _ in files:
            named.setdefault(number_carried(p), set()).add(C.same_path_key(p))
        self.numbers = {n for n in named if n}
        self.several = {n for n in self.numbers if len(named[n]) > 1}           # numbers carried by two or more files

        def look(item):
            p, from_dir = item
            if job.stopping():
                return None
            try:
                size = os.path.getsize(p)
                is_rar = p.lower().endswith(".rar") or size > 8 and R.read_header(p).kind != "none"
                if size == man.size and not is_rar and (man.nparts > 1 or not RAW_HINT.search(p)):
                    return "copy", p
                part = identify(p, man, book, tools)
                if part and (spot or part.kind == "rar" or size <= man.part_size):
                    return "part", part
                return None if from_dir else ("copy", p)        # different length, but its good regions are still usable
            except OSError:
                return "unreadable", p
            finally:
                job.done += 1

        job.begin("identifying", len(files))
        with ThreadPoolExecutor(4) as pool:
            for (p, _), got in zip(files, pool.map(look, files)):
                if not got:
                    self.unrelated += 1
                elif got[0] == "unreadable":
                    self.unreadable.append(p)
                else:
                    self.items.append(got)
        if self.unreadable and not spot:
            job.say(tr("sources.unreadable", count=len(self.unreadable)))
        if self.no_tool() and not spot:
            job.say(two_ways(len(self.no_tool())))

    @property
    def parts(self):
        return [x for k, x in self.items if k == "part"]

    @property
    def copies(self):
        return [x for k, x in self.items if k == "copy"]

    def have(self):
        """Indexes of the parts currently usable."""
        return {p.index for p in self.parts if p.index is not None and p.status not in ("password", "no_tool")}

    def no_tool(self):
        return [p for p in self.parts if p.status == "no_tool"]

    def need_tool(self):
        """Raise when every source is a RAR that cannot be opened here, before anything is created or written."""
        blocked = self.no_tool()
        if blocked and len(blocked) == len(self.items):
            raise CopyError(two_ways(len(blocked)))

    def locked(self):
        return [p for p in self.parts if p.status == "password"]


def two_ways(count):
    """What to do about RAR piece files on a computer without WinRAR."""
    return tr("rar.two_ways", count=count, version="%d.%d" % R.MIN_VERSION)


# ───────────────────────── Writing side ─────────────────────────

class _Writer(threading.Thread):
    """The only thread that writes to the file, so that reading and writing can overlap."""

    def __init__(self, job, man, out, high):
        super().__init__(daemon=True)
        self.job, self.man, self.out = job, man, out
        self.high = high                    # not None: past here space may be unallocated; _grow() runs before jumping ahead
        self._zero = self._now = None
        self.q = queue.Queue(maxsize=3)
        self.error = None
        self.io_since = None
        self.idle = threading.Event()
        self.idle.set()
        self.lock = threading.Lock()
        self.count = 0
        self.written = []

    def put(self, buf):
        with self.lock:
            self.count += 1
            self.idle.clear()
        while True:
            if self.error or self.job.stopping():
                self._one_less()
                return False
            try:
                self.q.put(buf, timeout=0.2)
                return True
            except queue.Full:
                pass

    def _one_less(self):
        with self.lock:
            self.count -= 1
            if self.count == 0:
                self.idle.set()

    def run(self):
        while True:
            b = self.q.get()
            if b is None:
                return
            try:
                if not self.error and not self.job.stopping():
                    self._write(b)
            except Exception as e:                          # noqa: BLE001
                self.error = C.error_text(e)
            finally:
                self.io_since = None
                self.job.pool.give_back(b)
                self._one_less()

    def _dead(self):
        return self.job.fatal is not None

    def _grow(self, to):
        """Before jumping ahead to `to`, zero-fill the unallocated gap sequentially, so the system does not fill one huge
        range at once and stop responding. Returns False if stopped part way.

        Zero-filling must never change the file's content: read the block back first and write zeros only if the whole
        block is already all zeros. If it holds anything non-zero, or cannot be read, skip it without writing.
        So even if high is estimated too early, it only reads a few extra blocks and damages nothing.
        Repair and restore share this rule.
        """
        if self._zero is None:
            self._zero, self._now = C.Buffer(BLOCK), C.Buffer(BLOCK)
        while self.high < to:
            if self.job.stopping():
                return False
            pos, n = self.high, min(BLOCK, to - self.high)
            try:
                C.read_exact(self.out, self._now.addr, n, pos, self)
                blank = winfile.memequal(self._now.addr, self._zero.addr, n)
            except (OSError, CopyError):
                blank = False
            if blank:
                if self.job.stopping():
                    return False
                C.write_all(self.out, self._zero.addr, n, pos, self, self._dead)
            self.high = pos + n
        return True

    def _write(self, b):
        if self.high is not None and b.offset > self.high and not self._grow(b.offset):
            return
        n = b.length
        C.pad_zero(b, n)
        C.write_all(self.out, b.addr, align_up(n), b.offset, self, self._dead)
        if n % ALIGN:
            self.io_since = time.monotonic()
            self.out.set_size(self.man.size)                # can only happen at the end of the file
        if self.high is not None:
            self.high = max(self.high, b.offset + align_up(n))
        self.written.append(b.index)
        self.job.on_written(b.index)


class Filler:
    """Fills the needed blocks into out. Use as a context manager to start and stop the writer thread.

    job needs: pool, stopping(), clocks, procs, say(), on_written(block number), states (for the screen).
    """

    def __init__(self, job, man, out, need, tools, temp_dirs, high=None):
        self.job, self.man, self.out, self.tools = job, man, out, tools
        self.need = set(need)               # blocks not filled yet
        self.temp_dirs = temp_dirs
        self.on_progress = None             # called after each accepted block (restore saves progress periodically with it)
        # part index -> why its piece file could not supply everything, as a code: "damaged", "mismatch",
        # "other_version", "wrong_password" or "no_tool". The screen shows verdict.<code>.
        self.verdict = {}
        self.w = _Writer(job, man, out, high)
        job.clocks.append(self.w)

    def __enter__(self):
        self.w.start()
        return self

    def __exit__(self, *_):
        if self.job.stopping():
            self._force_stop()
        else:
            self.w.q.put(None)
        self.w.join()                       # the caller may close the file only after the writer thread has fully stopped

    def _force_stop(self):
        while True:
            try:
                self.w.q.put_nowait(None)
                return
            except queue.Full:
                try:
                    b = self.w.q.get_nowait()
                except queue.Empty:
                    continue
                self.job.pool.give_back(b)                  # buffers still waiting to be written must be returned too
                self.w._one_less()

    def offer(self, b):
        """The only way in for writes: written only if the hash matches the manifest. Ownership of b is handed over.
        Returns whether this block is usable."""
        i = b.index
        good = taken = False
        try:
            good = (i in self.need and b.offset == i * BLOCK and b.length == self.man.block_len(i)
                    and blake3(b.view[:b.length], max_threads=4).digest() == self.man.blocks[i])
            taken = good and self.w.put(b)
        finally:
            if not taken:
                self.job.pool.give_back(b)
        if not good:
            return False
        if not taken:
            if self.w.error:
                raise CopyError("fill.write_failed", error=self.w.error)
            return False
        self.need.discard(i)
        if self.on_progress:
            self.on_progress()
        return True

    def flush(self):
        """Wait for all writes to finish and ask the drive to flush its write cache to disk.
        Only after that may these blocks be recorded as done."""
        while not self.w.idle.wait(0.2):
            if self.job.stopping():
                return False
        if self.w.error:
            raise CopyError("fill.write_failed", error=self.w.error)
        self.job.check_cancel()
        self.job.io_since = time.monotonic()
        try:
            self.out.flush()
        finally:
            self.job.io_since = None
        self.job.check_cancel()                             # may return long after the job stopped: no more record updates
        return True

    # ── Taking from the various sources ──
    def run(self, sources):
        """Take from each source in turn; whatever one source cannot supply is left for the next."""
        for kind, x in sources.items:
            if not self.need or self.job.stopping():
                break
            if kind == "copy":
                self._from_copy(x)
            elif x.index is None or self.need.intersection(self.man.part_blocks(x.index)):
                try:
                    self._from_part(x)
                except OSError as e:                        # this piece file is unusable; other sources carry on
                    self.job.say(tr("fill.piece_interrupted", piece=x.label, error=C.error_text(e)))

    def _buf(self, i, n):
        b = self.job.pool.get(lambda: self.job.stopping() or self.w.error)
        if b is None:
            if self.w.error:
                raise CopyError("fill.write_failed", error=self.w.error)
            return None
        b.index, b.offset, b.length = i, i * BLOCK, n
        return b

    def _take(self, i, n, read):
        """Borrow a buffer, read block i into it with read(buffer), and hand it to the writer after checking. All sources
        go through here, so borrowing and returning buffers is written in this one place: read, unreadable, mismatched,
        exception or stopped part way, every path returns the buffer.

        Returns True = accepted; False = unreadable or mismatched; None = the job has stopped.
        """
        b = self._buf(i, n)
        if b is None:
            return None
        got = False
        try:
            got = read(b)
        finally:
            if not got:
                self.job.pool.give_back(b)
        return self.offer(b) if got else False

    def _from_copy(self, path):
        job, tag = self.job, C.drive_tag(path)
        try:
            f = winfile.RawFile(path)
        except OSError as e:
            job.say(tr("fill.copy_unusable", drive=tag, error=C.error_text(e)))
            return
        good = bad = 0
        try:
            size = f.size()
            for i in sorted(self.need):
                n = self.man.block_len(i)
                if i * BLOCK + n > size:
                    continue
                ok = self._take(i, n, lambda b: C.read_resilient(f, b.addr, n, b.offset, job, job.stopping))
                if ok is None:
                    return
                good += ok
                bad += not ok
        except OSError as e:                                # source dropped out; what was filled stands, try the next
            job.say(tr("fill.copy_interrupted", drive=tag, error=C.error_text(e)))
        finally:
            job.io_since = None
            f.close()
        if not job.stopping():
            job.say(join([tr("fill.copy_used", drive=tag, count=good), tr("fill.copy_also_bad", count=bad) if bad else ""]))

    def _from_part(self, pf):
        job = self.job
        if pf.status == "no_tool":                          # explained once, when the sources were listed
            if pf.index is not None:
                self.verdict[pf.index] = "no_tool"
            return
        if pf.status == "password":
            job.say(tr("fill.wrong_password", piece=pf.label))
            if pf.index is not None:
                self.verdict[pf.index] = "wrong_password"
            return
        job.detail = tr("detail.reading", piece=pf.label)
        before = len(self.need)
        if pf.kind == "raw":
            self._pass_raw(pf)
            left = self._left(pf)
            if left:
                self.verdict[pf.index] = "mismatch"
                job.say(join([tr("fill.raw_mismatch", piece=pf.label, count=len(left)),
                              tr("fill.good_blocks_used", count=before - len(self.need))]))
            return
        rc = self._pass_rar(pf, pf.path) if pf.status == "ready" else 3
        left = self._left(pf)
        if not left and pf.index is not None or job.stopping():
            return
        if rc == 0:
            return self._other_version(pf)
        # Damaged: step 1 is to repair with the recovery record
        job.say(tr("fill.recovery_try", piece=pf.label))
        job.detail = tr("detail.recovering", piece=pf.label)
        if self._repair_and_retry(pf) or job.stopping():
            return
        left = self._left(pf)
        if pf.index is None:
            job.say(tr("fill.header_unknown"))
            return
        self.verdict[pf.index] = "damaged"
        job.say(join([tr("fill.salvaged", piece=pf.label, count=before - len(self.need)),
                      tr("fill.still_missing", count=len(left), blocks=C.ranges_text(left, 6, 10)), tr("fill.download_again")]))

    def _other_version(self, pf):
        self.verdict[pf.index] = OTHER_VERSION
        self.job.say(tr("fill.other_version", piece=pf.label))

    def _left(self, pf):
        return self.need.intersection(self.man.part_blocks(pf.index)) if pf.index is not None else set()

    def _pass_raw(self, pf):
        job = self.job
        try:
            f = winfile.RawFile(pf.path)
        except OSError as e:
            job.say(tr("fill.piece_unusable", piece=pf.label, error=C.error_text(e)))
            return
        try:
            size, (start, length) = f.size(), self.man.parts[pf.index][:2]
            stamp, good = C.file_stamp(pf.path), 0
            for i in sorted(self._left(pf)):
                n, off = self.man.block_len(i), i * BLOCK - start
                if off + n > size:
                    continue
                ok = self._take(i, n, lambda b: C.read_resilient(f, b.addr, n, off, job, job.stopping))
                if ok is None:
                    return
                good += ok
            if size == length and good == len(self.man.part_blocks(pf.index)):
                pf.proved = stamp
        except OSError as e:
            job.say(tr("fill.piece_interrupted", piece=pf.label, error=C.error_text(e)))
        finally:
            job.io_since = None
            f.close()

    def _pass_rar(self, pf, path):
        """Extract the RAR and check it block by block. Returns the UnRAR exit code; returns 0 when it ends early
        because everything needed has been obtained."""
        job, blocks = self.job, self.man.part_blocks(pf.index)
        stamp = C.file_stamp(path)
        x = self.tools.extract(path, pf.password)
        job.procs.add(x)
        missed, got, good, more = False, 0, 0, True

        def read(b):
            nonlocal got
            job.io_since = time.monotonic()
            try:
                got = x.read_into(b.view[:b.length])
            finally:
                job.io_since = None
            return got == b.length
        try:
            for i in blocks:
                n, wanted = self.man.block_len(i), i in self.need
                ok = self._take(i, n, read)
                if ok is None:
                    return None
                if got < n:
                    break
                good += ok
                missed = missed or wanted and not ok
                if not missed and not self._left(pf) and good < len(blocks):
                    return 0
            if good == len(blocks):                         # all of it was right; is that also all there is?
                job.io_since = time.monotonic()
                more = x.read_into(memoryview(bytearray(1))) != 0
        finally:
            job.io_since = None
            job.procs.discard(x)
            rc = x.close()
        if not more and rc == 0 and path == pf.path and not job.stopping():     # not for a file made by recovery
            pf.proved = stamp
        return rc

    def _repair_and_retry(self, pf):
        """Step 1: repair into a new file using the recovery record, then read it again.
        Returns True = the question of this part is settled."""
        job, size = self.job, os.path.getsize(pf.path)
        for base in [os.path.dirname(pf.path)] + self.temp_dirs:
            tmp = os.path.join(base, TEMP_DIR)
            try:
                if shutil.disk_usage(base).free < size + size // 20 + GiB // 4:
                    continue
                os.makedirs(tmp, exist_ok=True)
                if os.listdir(tmp):
                    clear_temp(base)
                    os.makedirs(tmp, exist_ok=True)
                break
            except OSError:
                continue
        else:
            job.say(tr("fill.recovery_no_space", piece=pf.label))
            return False
        try:
            fixed = self.tools.repair(pf.path, tmp, job)
            if not fixed or job.stopping():
                if not job.stopping():
                    job.say(tr("fill.recovery_failed", piece=pf.label))
                return False
            if pf.index is None or pf.status == "damaged":
                again = identify(fixed, self.man, job.book, self.tools)
                if not again or again.status != "ready" or again.index is None:
                    if again and again.status == "password":
                        job.say(tr("fill.recovery_password", piece=pf.label))
                        if pf.index is not None:
                            self.verdict[pf.index] = "wrong_password"
                        return True
                    return False
                pf.index, pf.password = again.index, again.password
            rc = self._pass_rar(pf, fixed)
            if job.stopping():
                return False
            if not self._left(pf):
                job.say(tr("fill.recovery_ok", piece=pf.label))
                return True
            if rc == 0:
                self._other_version(pf)
                return True
            job.say(tr("fill.recovery_partly", piece=pf.label))
            return False
        finally:
            clear_temp(base)


def clear_temp(base):
    """Delete only the temporary folder this program created, and in it only the names produced by RAR repair
    (starting with fixed. or rebuilt.)."""
    tmp = os.path.join(base, TEMP_DIR)
    try:
        for n in os.listdir(tmp):
            if n.lower().startswith(("fixed.", "rebuilt.")):
                os.remove(os.path.join(tmp, n))
        os.rmdir(tmp)
    except OSError:
        pass
