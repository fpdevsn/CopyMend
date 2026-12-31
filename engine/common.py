# SPDX-License-Identifier: GPL-3.0-or-later
"""Shared engine pieces: constants, errors, the memory block pool, consumer threads and the job skeleton (with watchdog).

This folder (engine) does not import Qt at all, so it can be run with plain Python.
"""
import ctypes
import mmap
import os
import queue
import re
import threading
import time

import i18n
from i18n import Text, join, plain, tr
from jobkit.errors import FileBusyError, JobkitError

from . import winfile

NAME, VERSION = "CopyMend", "V1.0"
MiB = 1024 * 1024
GiB = 1024 * MiB
ALIGN = 4096
BLOCK = 32 * MiB            # block: unit of reading, comparing, locating damage and repair; also the manifest's hash unit
SUB = 1 * MiB               # when sync finds a difference, it narrows the write down to this unit
POOL_BYTES = 2 * GiB        # upper limit of the block pool

# Block map states. A larger number matters more: when the screen squeezes many blocks into one cell it takes the maximum,
# so a bad block is never hidden
UNREAD, OK, FIXED, DIFF, MISSING, BAD, UNREADABLE = 0, 1, 2, 3, 4, 5, 6
DAMAGED = (MISSING, BAD, UNREADABLE)


class CopyError(Exception):
    """An error that stops the whole job, or makes one consumer drop out. The message has no full paths or file names.

    Takes a translation key and its parameters, or a Text that already exists (such as an error met earlier).
    """

    def __init__(self, key, **params):
        self.text = key if isinstance(key, Text) else tr(key, **params)
        self.key, self.params = self.text.key, self.text.params
        super().__init__(str(self.text))


ERRORS = (CopyError, OSError, JobkitError)      # errors met when accessing files (jobkit errors are not OSError)


def error_text(e):
    """Turn an exception into text safe for the screen and records: no file names or paths.
    Every exception that is shown must go through here.

    This program's own messages (CopyError, winfile.FileError) are used as they are. Python's own OSError appends the
    path, so only the error description and code are kept. Other exceptions may carry any message, so only the type
    name is kept.
    """
    if isinstance(e, (CopyError, winfile.FileError)):
        return e.text
    if isinstance(e, FileBusyError):
        return tr("file.busy", count=e.attempts)
    if isinstance(e, OSError):
        code = getattr(e, "winerror", None)
        safe = isinstance(e.strerror, str) and "\\" not in e.strerror and "/" not in e.strerror
        reason = winfile.reason(code) or (plain(e.strerror.rstrip("。. ")) if safe else tr("file.access_failed"))
        return tr("file.windows_error", reason=reason, code=code) if code else \
            tr("file.other_error", reason=reason, number=e.errno)
    return plain(type(e).__name__)


# ───────────────────────── Small helpers ─────────────────────────

def align_up(n):
    return (n + ALIGN - 1) // ALIGN * ALIGN


def drive_of(path):
    return os.path.splitdrive(os.path.abspath(path))[0] or "/"


def drive_tag(path):
    """Drive letter plus volume label, used on screen and in records; contains no file name or path."""
    d = drive_of(path)
    try:
        label = winfile.volume_label(d + "\\")
    except OSError:
        label = ""
    return ("%s %s" % (d, label)).strip()


def same_path_key(path):
    return os.path.normcase(os.path.realpath(path))


def human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if abs(n) < 1000:
            return "%d B" % n if unit == "B" else "%.1f %s" % (n, unit)
        n /= 1000
    return "%.3f TB" % n


def commas(n):
    return format(n, ",")


def runs_of(nums):
    """[1, 2, 3, 7] gives [[1, 3], [7, 7]]."""
    runs = []
    for n in sorted(nums):
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    return runs


def ranges_text(nums, width=3, limit=0):
    """Format numbers as runs: [1,2,3,7] gives the run 001 to 003 and then 007, zero-padded to width, with the
    punctuation of the current language. limit: list at most this many runs; if there are more, say how many are left.
    The result keeps the numbers themselves in ``.nums``."""
    runs = runs_of(nums)
    show = runs[:limit] if limit else runs
    out = str(tr("range.separator")).join(
        "%0*d" % (width, a) if a == b else tr("range.span", first="%0*d" % (width, a), last="%0*d" % (width, b))
        for a, b in show)
    out = tr("range.more", ranges=out, count=len(runs) - len(show)) if len(show) < len(runs) else plain(out)
    out.nums = tuple(sorted(nums))
    return out


_DASHES = "-‐‑‒–—―−~～〜－"        # every hyphen, dash and wave dash somebody may type, half or full width


def list_text(items):
    """Names side by side, with the comma of the current language."""
    return plain(str(tr("join.list")).join(items))


def blocks_text(first, last):
    """Block number or run of block numbers, as a noun phrase."""
    return tr("block.one", block="%06d" % first) if first == last else \
        tr("block.span", first="%06d" % first, last="%06d" % last)


def parse_ranges(text, top):
    """"1-50, 60, 100-120" gives [1..50, 60, 100..120]. Blank means everything.
    Half-width and full-width commas, hyphens and digits are all accepted, whatever the interface language.
    Raises CopyError if the format is wrong or a number is out of range."""
    text = (text or "").strip()
    if not text:
        return list(range(1, top + 1))
    out = set()
    for part in re.split(r"[,，、､;；\s]+", re.sub(r"\s*[%s]\s*" % re.escape(_DASHES), "-", text)):
        if not part:
            continue
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
        if not m:
            raise CopyError("range.unreadable", text=part)
        a, b = int(m.group(1)), int(m.group(2) or m.group(1))
        if a < 1 or b < a or b > top:
            raise CopyError("range.out_of_bounds", text=part, last=top)
        out.update(range(a, b + 1))
    return sorted(out)


def file_stamp(path):
    """File size and modification time, used to tell whether the file was changed after a check."""
    s = os.stat(path)
    return s.st_size, s.st_mtime_ns


def forbid_outputs(sources, outputs):
    """A source must not be any file this job will write to (output, temporary, progress and record files).
    Aliases that link to the same file count too."""
    keys = {same_path_key(p) for p in outputs}
    real = [p for p in outputs if os.path.exists(p)]
    for s in sources:
        same = same_path_key(s) in keys
        for p in real:
            try:
                same = same or os.path.samefile(s, p)
            except OSError:
                pass
        if same:
            raise CopyError("job.source_is_output")


def retry_busy(fn, seconds=20):
    """A freshly written file is often held briefly by antivirus software; wait a moment and retry while it is busy,
    and raise only if it still fails."""
    end = time.monotonic() + seconds
    while True:
        try:
            return fn()
        except OSError as e:
            if getattr(e, "winerror", None) not in (5, 32, 33) or time.monotonic() > end:
                raise
            time.sleep(0.3)


# ───────────────────────── Memory ─────────────────────────

class Buffer:
    """Page-aligned memory (mmap guarantees the alignment) whose address can be passed to system calls."""

    def __init__(self, size=BLOCK):
        self.mm = mmap.mmap(-1, size)
        self.view = memoryview(self.mm)
        self._keep = ctypes.c_char.from_buffer(self.mm)
        self.addr = ctypes.addressof(self._keep)
        self.offset = 0
        self.length = 0
        self.index = 0
        self.pending = 0


class Pool:
    """A block pool with an upper limit. Blocks are allocated only when needed, then returned and reused."""

    def __init__(self, max_blocks):
        self.max = max_blocks
        self.made = 0
        self.free = []
        self.cv = threading.Condition()

    def get(self, stopped):
        with self.cv:
            while True:
                if stopped():
                    return None
                if self.free:
                    return self.free.pop()
                if self.made < self.max:
                    self.made += 1
                    break
                self.cv.wait(0.5)
        return Buffer(BLOCK)

    def hold(self, buf, users):
        """Register how many users the block has; with 0 users it is recycled at once."""
        with self.cv:
            buf.pending = users
            if users == 0:
                self.free.append(buf)
                self.cv.notify_all()

    def release(self, buf):
        with self.cv:
            buf.pending -= 1
            if buf.pending == 0:
                self.free.append(buf)
                self.cv.notify_all()

    def give_back(self, buf):
        """Shortcut for a single user: return the block directly when done."""
        self.hold(buf, 0)

    def in_use(self):
        with self.cv:
            return self.made - len(self.free)


# ───────────────────────── Reading ─────────────────────────

_GONE = {2, 3, 6, 21, 55, 59, 64, 433, 1167, 1617}      # unplugged, not ready, bad handle etc.: not a bad sector, no retry


def error_code(e):
    """The Windows error code behind an exception, also when this program's own error wraps another one."""
    code = getattr(e, "winerror", None)
    if code is None and isinstance(getattr(e, "text", None), Text):
        code = next((t.params["code"] for t in e.text.walk() if "code" in t.params), None)
    return code


def device_gone(e):
    """Whether this read error means the whole device has disappeared (not a bad sector, so no point retrying)."""
    return error_code(e) in _GONE


def read_exact(f, addr, n, offset, clock):
    """Read n bytes (a tail shorter than 4096 is read up to the alignment). Getting fewer than n is an error.
    clock.io_since is what the watchdog looks at."""
    clock.io_since = time.monotonic()
    try:
        got = f.pread(addr, align_up(n), offset)
    finally:
        clock.io_since = None
    if got < n:
        raise CopyError("file.short_read", position=commas(offset))


def write_all(f, addr, n, offset, clock, dead):
    """Write n bytes. dead() is checked every 8 MiB: once the watchdog has given up, a stuck thread that recovers
    must not write any further."""
    for s in range(0, n, winfile.IO_CHUNK):
        if dead():
            raise CopyError("job.stopped_writing")
        clock.io_since = time.monotonic()
        try:
            f.pwrite(addr + s, min(winfile.IO_CHUNK, n - s), offset + s)
        finally:
            clock.io_since = None
    if dead():
        raise CopyError("job.stopped_writing")


def read_resilient(f, addr, n, offset, clock, stopped=lambda: False):
    """Read one block; on a read error, retry with smaller ranges (32 MiB, then 1 MiB, then 64 KiB, then once more).

    Returns True if everything was read; False if part of it cannot be read at all (bad sector). If the device has
    disappeared, the error is raised as usual.
    """
    def attempt(a, m, pos):
        try:
            read_exact(f, a, m, pos, clock)
            return True
        except OSError as e:
            if device_gone(e):
                raise
            return False

    if attempt(addr, n, offset):
        return True
    f.size()                                    # go on only if the device is still there; otherwise this raises
    for s in range(0, n, MiB):
        m = min(MiB, n - s)
        if stopped():
            return False
        if attempt(addr + s, m, offset + s):
            continue
        for t in range(0, m, 65536):
            k = min(65536, m - t)
            if not (attempt(addr + s + t, k, offset + s + t) or attempt(addr + s + t, k, offset + s + t)):
                return False
    return True


def pad_zero(buf, n):
    """When n is not a multiple of 4096, zero the padding up to the alignment (it is only ever written past the end of
    the file, which is truncated right after)."""
    if n % ALIGN:
        ctypes.memset(buf.addr + n, 0, align_up(n) - n)


def tail_excess_is_zero(f, size, clock):
    """When the file is less than 4096 bytes longer than size, whether the excess is all zeros (padding left by an
    interruption while writing the end of the file)."""
    actual = f.size()
    if not size < actual < size + ALIGN:
        return False
    start = size // ALIGN * ALIGN
    b = Buffer(3 * ALIGN)
    read_exact(f, b.addr, actual - start, start, clock)
    return not any(b.view[size - start:actual - start])


# ───────────────────────── Consumer threads ─────────────────────────

class Worker(threading.Thread):
    """Receives blocks and processes them. After a failure it still drains its queue and returns the blocks,
    so the others are not affected.

    job needs: pool, stopping(), cancelled.
    """

    def __init__(self, job, name):
        super().__init__(daemon=True)
        self.job = job
        self.label = name
        self.q = queue.SimpleQueue()
        self.lock = threading.Lock()
        self.abandoned = False
        self.error = None
        self.state = "waiting"      # a code; the screen shows state.<code>
        self.done_bytes = 0
        self.io_since = None        # when the current wait on the drive started, for the watchdog
        self.finished = threading.Event()

    @property
    def alive_ok(self):
        return self.error is None and not self.abandoned

    def offer(self, buf):
        with self.lock:
            if self.abandoned:
                return False
            self.q.put(buf)
            return True

    def fail(self, msg):
        if self.error is None:
            self.error = msg
            self.state = "failed"

    def abandon(self, msg):
        """The drive has not responded for a long time: stop waiting for it and take back the blocks in its queue.
        The block stuck inside the system call cannot be recycled, because the driver may still be accessing it."""
        with self.lock:
            self.abandoned = True
            self.fail(msg)
            while True:
                try:
                    b = self.q.get_nowait()
                except queue.Empty:
                    break
                if b is not None:
                    self.job.pool.release(b)
        self.finished.set()

    def run(self):
        try:
            while True:
                b = self.q.get()
                if b is None:
                    break
                try:
                    if self.alive_ok and not self.job.stopping():
                        self.state = "running"
                        self.process(b)
                        self.done_bytes += b.length
                except Exception as e:                      # noqa: BLE001
                    self.fail(error_text(e))
                finally:
                    self.io_since = None
                    self.job.pool.release(b)
                if self.abandoned:
                    break
            if self.alive_ok and not self.job.stopping() and self.finish() and self.alive_ok and not self.job.stopping():
                self.state = "done"                         # cancel can arrive during finish(), so check again after it
        except Exception as e:                              # noqa: BLE001
            self.fail(error_text(e))
        finally:
            self.io_since = None
            if self.error is None and self.state != "done":
                self.state = "cancelled" if self.job.cancelled else "unfinished"
            try:
                self.cleanup()
            except Exception as e:                          # noqa: BLE001
                self.fail(error_text(e))
            self.finished.set()

    def process(self, b):
        raise NotImplementedError

    def finish(self):
        """Wrap up. Return True only if everything was done; if cancelled midway it must return False, and the state
        must not show as finished."""
        raise NotImplementedError

    def cleanup(self):
        pass


class HashWorker(Worker):
    """Hash of the whole data stream."""

    def __init__(self, job, name, h):
        super().__init__(job, name)
        self.h = h
        self.digest = None

    def process(self, b):
        self.h.update(b.view[:b.length])

    def finish(self):
        self.digest = self.h.hexdigest()
        return True


# ───────────────────────── Data for the screen ─────────────────────────

class Track:
    """One block map strip on screen, for one file. The engine only fills in data; the UI reads it periodically."""

    def __init__(self, name, path, role, blocks):
        self.name = name                    # display label, such as target 1
        self.path = path                    # for on-screen display only, never written to records
        self.role = role                    # "read" (read-only) / "write" (will be written to) / "new" (new file)
        self.states = bytearray(blocks)
        self.verified = 0.0                 # blue line: verification progress, 0 to 1
        self.text = ""
        self.level = "dim"                  # dim / ok / warn / bad

    def say(self, text, level="dim"):
        self.text, self.level = text, level


# ───────────────────────── Job skeleton ─────────────────────────

class Job:
    """One job. run() blocks until it ends; the real work goes in _work(), which runs on another thread while this one
    acts as the watchdog.

    The UI reads these fields from another thread: phase, done, total, tracks, messages, fatal, cancelled, conclusion,
    conclusion_level.
    """
    KIND = "job"                            # a code: the record's file name uses it as is, the screen shows kind.<code>
    IO_TIMEOUT = 180                        # seconds; a single access longer than this means the drive stopped responding

    def __init__(self):
        self.phase = "preparing"            # a code; the screen shows phase.<code>
        self.done = self.total = 0
        self.slowest = ""
        self.tracks = []
        self.messages = []
        self.fatal = None
        self.cancelled = False
        self.started = self.ended = None
        self.conclusion, self.conclusion_level = "", "dim"
        self.brief = ""                     # short line for the bottom bar, if eliding the conclusion's middle would mislead
        self.io_since = None                # when the main worker thread's own current wait on a drive started
        self.clocks = [self]                # objects the watchdog watches (each has io_since)
        self.procs = set()                  # running child processes (each has kill()); ended too when the job stops
        self.detail = ""                    # the detail step being done now
        self.confirm = None                 # provided by the UI: confirm(kind, title, text) returns True / False
        self.pool = Pool(8)
        self._success = False
        self._lock = threading.Lock()
        self._sealed = False                # True: all that had to be done is done; a later cancel does not count
        self._closed = False                # True: run() ended; a stuck thread recovering later cannot change the conclusion

    # State
    def stopping(self):
        return self.cancelled or self.fatal is not None

    def cancel(self):
        with self._lock:
            if not self._sealed:
                self.cancelled = True

    def seal(self):
        """Call before a final step that, once done, means the job is complete (such as renaming to the final file name):
        raises if already stopped; otherwise a later cancel has no effect.
        This keeps the job's result and the conclusion on screen consistent."""
        with self._lock:
            self.check_cancel()
            self._sealed = True

    def say(self, text):
        """Progress note, shown on screen at once and also written to the record.
        Must not contain file names, paths or passwords."""
        self.messages.append(text)

    def begin(self, phase, total):
        """Enter a new phase. Reset the counters before changing the name, so the screen never counts the previous
        phase's progress toward the new one."""
        self.done, self.total = 0, total
        self.phase = phase

    def check_cancel(self):
        """Raise if cancelled, or if the watchdog has stopped the job. Every resize, write and rename must pass
        through here first."""
        if self.cancelled:
            raise CopyError("job.cancelled_by_user")
        if self.fatal:
            raise CopyError(self.fatal)

    def ask(self, kind, title, text, default=False):
        """Call when the user has to decide; waits for the answer. Without a UI, default is used (always False for
        dangerous actions)."""
        self.check_cancel()
        yes = bool(self.confirm(kind, title, text)) if self.confirm else default
        self.check_cancel()                                 # cancel may have been pressed while waiting for the answer
        return yes

    # For subclasses
    def _work(self):
        raise NotImplementedError

    def _on_hang(self, clock):
        self.fatal = self.fatal or tr("job.drive_silent", count=self.IO_TIMEOUT)

    def _tick(self):
        """Called every 0.2 seconds; subclasses can update progress here."""

    def _finish(self):
        """Called whether the job succeeded or not; used to close files and set the conclusion."""

    def stop_note(self):
        """What the user must know, appended to the conclusion on cancel or error."""
        return ""

    def ok(self):
        return self._success and not self.stopping()

    def run(self):
        self.started = time.time()
        winfile.keep_awake(True)
        try:
            t = threading.Thread(target=self._guard, daemon=True)
            t.start()
            while t.is_alive():
                now = time.monotonic()
                hung = False
                for c in list(self.clocks):
                    s = c.io_since
                    if s and now - s > self.IO_TIMEOUT:
                        self._on_hang(c)
                        hung = hung or c.io_since == s and self.stopping()
                if self.stopping():
                    for p in list(self.procs):
                        p.kill()            # lets threads stuck reading or writing pipes return
                self._tick()
                if hung:
                    t.join(3)
                    break                   # thread is stuck in a system call; stop waiting (its memory is not recycled)
                t.join(0.2)
            self._tick()
        finally:
            self.ended = time.time()
            winfile.keep_awake(False)
            note = self.stop_note()
            if self.cancelled:
                self.conclude(join([tr("job.cancelled"), note]), "warn")
            elif self.ok():
                if not self.conclusion:
                    self.conclude(tr("job.done"), "ok")
            elif not self.conclusion or self.conclusion_level == "ok":      # no clear success, so no success conclusion may stay
                self.conclude(join([tr("job.failed_because", error=self.fatal) if self.fatal else tr("job.failed"), note]),
                              "bad")
            self._closed = True
            self.phase = "cancelled" if self.cancelled else "stopped" if self.fatal else "ended"
        return self.ok()

    def _guard(self):
        try:
            self._work()
            with self._lock:
                self._sealed = self._sealed or not self.stopping()      # cancel after all is done does not affect the result
        except Exception as e:                              # noqa: BLE001
            if not self.cancelled:
                self.fatal = self.fatal or error_text(e)
        finally:
            try:
                self._finish()
            except Exception as e:                          # noqa: BLE001
                self.fatal = self.fatal or error_text(e)

    def conclude(self, text, level):
        if self._closed:
            return
        self.conclusion, self.conclusion_level = text, level

    # Records
    def _report_head(self):
        t = lambda x: time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(x)) if x else "-"
        lines = [tr("record.title", version=VERSION, kind=tr("kind." + self.KIND)), tr("record.started", time=t(self.started)),
                 tr("record.ended", time=t(self.ended)), tr("record.result", text=self.conclusion)]
        if self.fatal:
            lines.append(tr("record.error", text=self.fatal))
        return lines

    def _report_body(self):
        return []

    def report(self):
        """Plain-text report. Only drive letters, volume labels and results are written, never file names or paths."""
        lines = self._report_head() + [""] + self._report_body()
        if self.messages:
            lines += ["", tr("record.steps")] + ["  " + m for m in self.messages]
        return "\n".join(lines).rstrip() + "\n"
