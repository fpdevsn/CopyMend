# SPDX-License-Identifier: GPL-3.0-or-later
"""Split: following the manifest, cut the file into pieces for cloud storage (encrypted RAR or direct split), and maintain
the cloud checksum file (.md5).
"""
import hashlib
import json
import os
import queue
import re
import shutil
import threading
import time

from blake3 import blake3

from i18n import join, tr
from jobkit import atomic

from . import common as C
from . import rar as R
from . import winfile
from .check import doubt_text
from .common import BLOCK, GiB, MiB, CopyError, Job, Track

RAR, RAW = "rar", "raw"
_RESERVED = re.compile(r"(con|prn|aux|nul|com\d|lpt\d)(\..*)?", re.I)


def check_name(name):
    """Whether the cloud file name can be used; if not, say why."""
    if not name or not name.strip():
        raise CopyError("piece_name.empty")
    bad = sorted(set(re.findall(r'[<>:"/\\|?*\x00-\x1f]', name)))
    if bad:
        raise CopyError("piece_name.characters", characters=" ".join(c for c in bad if c >= " "))
    if name != name.strip() or name.endswith("."):
        raise CopyError("piece_name.spaces")
    if _RESERVED.fullmatch(name):
        raise CopyError("piece_name.reserved", name=name)
    if len(name) > 120:
        raise CopyError("piece_name.too_long", limit=120)


def file_name(name, number, fmt):
    return "%s.%03d%s" % (name, number, ".rar" if fmt == RAR else "")


# ───────────────────────── Cloud checksum file ─────────────────────────

MD5_LINE = re.compile(r"([0-9a-fA-F]{32}) [ *](.+)")


def read_md5(path):
    """Read a .md5 file: {file name: md5}. Empty if the file does not exist."""
    try:
        text = atomic.read_bytes(path).decode("utf-8-sig", "replace")
    except FileNotFoundError:
        return {}
    return {m.group(2): m.group(1).lower() for m in map(MD5_LINE.fullmatch, text.splitlines()) if m}


class CloudList:
    """<cloud name>.md5: the MD5 of the files actually uploaded. One copy in the output folder and one in the manifest
    folder next to the program; entries accumulate when splitting in batches.

    Each copy accumulates on its own and they are never merged: the same cloud name may be used in different folders,
    and merging would bring in files that are not in this folder, or outdated values.
    """

    def __init__(self, name, folder, manifest_dir):
        self.paths = [os.path.join(folder, name + ".md5")]
        if manifest_dir:
            self.paths.append(os.path.join(manifest_dir, name + ".md5"))
        for p in self.paths:
            if not self._ours(p):
                raise CopyError("split.md5_not_ours")
        self.items = {p: read_md5(p) for p in self.paths}

    @staticmethod
    def _ours(path):
        """Every line of an existing file must be understood, so that updating it loses nothing someone else wrote."""
        if not os.path.exists(path):
            return True
        lines = atomic.read_bytes(path).decode("utf-8-sig", "replace").splitlines()
        return all(MD5_LINE.fullmatch(x) for x in lines if x.strip())

    def put(self, filename, md5, check=lambda: None):
        """check: called before every save; it raises if the job has stopped, and nothing more is updated."""
        for p, items in self.items.items():
            if items.get(filename) != md5:
                check()
                items[filename] = md5
                atomic.write_text(p, "".join("%s *%s\n" % (v, k) for k, v in sorted(items.items())))


class Ledger:
    """Ledger in the output folder: which part content each piece file was made from, and its size, modification time
    and MD5 when verified. Used to decide whether it can be skipped.

    An entry without an MD5 counts as not verified: the file is checked again and the MD5 is added.
    """

    def __init__(self, name, folder):
        self.path = os.path.join(folder, name + ".split.json")
        try:
            self.items = atomic.read_json(self.path)
            if not isinstance(self.items, dict):
                self.items = {}
        except (OSError, ValueError):
            self.items = {}

    def matches(self, filename, path, part_b3):
        d = self.items.get(filename)
        try:
            return (isinstance(d, dict) and d.get("part") == part_b3 and self.md5(filename) is not None
                    and [d.get("size"), d.get("mtime")] == list(C.file_stamp(path)))
        except OSError:
            return False

    def md5(self, filename):
        x = self.items[filename].get("md5")
        return x if isinstance(x, str) and re.fullmatch("[0-9a-f]{32}", x) else None

    def put(self, filename, path, part_b3, md5):
        size, mtime = C.file_stamp(path)
        self.items[filename] = {"part": part_b3, "size": size, "mtime": mtime, "md5": md5}
        self._save()

    # Marker for an unfinished file (.partial), recorded before work starts. On a rerun after a forced kill it tells
    # whether the file was left by this program or belongs to the user.
    def making(self, tmp_name):
        return self.items.get(tmp_name) == {"making": True}

    def mark(self, tmp_name, on):
        if on != self.making(tmp_name):
            if on:
                self.items[tmp_name] = {"making": True}
            else:
                del self.items[tmp_name]
            self._save()

    def _save(self):
        atomic.write_bytes(self.path, json.dumps(self.items, ensure_ascii=False, indent=1).encode("utf-8"))


# ───────────────────────── Estimate before starting ─────────────────────────

class Plan:
    """What this batch will do and how much space it needs. Looks only at names, sizes and the ledger, not at content,
    so it is fast.
    """

    def __init__(self, man, folder, name, fmt, numbers, recovery=5):
        ledger = Ledger(name, folder)
        self.done, self.todo, self.exists = [], [], []
        for n in numbers:
            fn = file_name(name, n, fmt)
            p = os.path.join(folder, fn)
            if os.path.exists(p):
                if ledger.matches(fn, p, man.parts[n - 1][2]):
                    self.done.append(n)
                    continue
                self.exists.append(n)
            self.todo.append(n)
        size = lambda n: R.estimated_size(man.parts[n - 1][1], recovery) if fmt == RAR else man.parts[n - 1][1]
        self.sizes = {n: size(n) for n in self.todo}
        self.need = sum(self.sizes.values())
        self.free = shutil.disk_usage(folder).free
        self.fits, used = 0, Job_MARGIN
        for n in self.todo:
            used += self.sizes[n]
            if used > self.free:
                break
            self.fits += 1

    def text(self):
        if not self.todo:
            return join([tr("plan.nothing", count=len(self.done)), tr("split.not_read")])
        return join([
            tr("plan.todo", count=len(self.todo), need=C.human(self.need), free=C.human(self.free)),
            tr("plan.fits", count=self.fits) if self.fits < len(self.todo) else "",
            tr("plan.skipped", count=len(self.done)) if self.done else "", tr("split.not_read") if self.done else "",
            tr("plan.unchecked", count=len(self.exists)) if self.exists else ""])


Job_MARGIN = 256 * MiB


# ───────────────────────── Split job ─────────────────────────

class _SourceReader(threading.Thread):
    """Read the next few blocks ahead, so that reading the source and writing the RAR overlap. Each block is checked
    against the manifest once read.
    """

    def __init__(self, job, f, indexes):
        super().__init__(daemon=True)
        self.job, self.f, self.indexes = job, f, indexes
        self.q = queue.Queue(maxsize=3)
        self.quit = False
        self.io_since = None

    def stopped(self):
        return self.quit or self.job.stopping()

    def _put(self, x):
        while not self.stopped():
            try:
                self.q.put(x, timeout=0.2)
                return True
            except queue.Full:
                pass
        return False

    def run(self):
        man = self.job.man
        try:
            for i in self.indexes:
                b = self.job.pool.get(self.stopped)
                if b is None:
                    return
                n = man.block_len(i)
                b.index, b.offset, b.length = i, i * BLOCK, n
                good = False
                try:
                    good = C.read_resilient(self.f, b.addr, n, b.offset, self, self.stopped) and \
                        blake3(b.view[:n]).digest() == man.blocks[i]
                finally:
                    if not good:
                        self.job.pool.give_back(b)
                if not good:
                    if self.stopped():
                        return
                    self.job.tracks[0].states[i] = C.BAD
                    self._put(CopyError("split.copy_damaged", block="%06d" % i))
                    return
                self.job.tracks[0].states[i] = C.OK
                if not self._put(b):
                    self.job.pool.give_back(b)
                    return
        except Exception as e:                              # noqa: BLE001
            self._put(e)

    def get(self):
        while not self.job.stopping():
            try:
                x = self.q.get(timeout=0.2)
            except queue.Empty:
                continue
            if isinstance(x, Exception):
                raise x if isinstance(x, CopyError) else CopyError("split.copy_interrupted", error=C.error_text(x))
            return x
        return None

    def close(self):
        self.quit = True
        self.join()                         # reading must fully stop before closing the file or the next part
        while True:
            try:
                x = self.q.get_nowait()
            except queue.Empty:
                return
            if not isinstance(x, Exception):
                self.job.pool.give_back(x)


class _Md5OnDisk(threading.Thread):
    """Read the whole file from the drive (bypassing the system cache) and compute its MD5."""

    def __init__(self, job, path):
        super().__init__(daemon=True)
        self.job, self.path = job, path
        self.digest = self.error = self.io_since = None
        self.quit = False                   # once the content is known not to match, no need to read the whole file

    def run(self):
        f = None
        try:
            f = winfile.RawFile(self.path)
            size, h, b, off = f.size(), hashlib.md5(), C.Buffer(8 * MiB), 0
            while off < size:
                if self.quit or self.job.stopping():
                    return
                n = min(8 * MiB, size - off)
                C.read_exact(f, b.addr, n, off, self)
                h.update(b.view[:n])
                off += n
            self.digest = h.hexdigest()
        except Exception as e:                              # noqa: BLE001
            self.error = C.error_text(e)
        finally:
            self.io_since = None
            if f:
                f.close()


class _Occupied(CopyError):
    """Someone else's file already has the temporary name (.partial). Not created by this run, so it must not be deleted."""

    def __init__(self):
        super().__init__("split.tmp_occupied")


class SplitJob(Job):
    KIND = "split"

    def __init__(self, man, copy, folder, name, fmt, numbers, book, tools, manifest_dir, recovery=5, confirm=None):
        super().__init__()
        self.man, self.copy, self.folder, self.name, self.fmt = man, copy, folder, name, fmt
        self.numbers, self.recovery = list(numbers), recovery
        self.book, self.tools, self.manifest_dir, self.confirm = book, tools, manifest_dir, confirm
        self.tracks = [Track(tr("name.copy"), copy, "read", man.nblocks), Track(tr("name.pieces"), folder, "new", man.nblocks)]
        self.made, self.skipped, self.failed = [], [], []   # part numbers; failed holds (number, reason)
        self.trusted = []                   # those in skipped that were skipped on the ledger alone, not re-read this time
        self.leftover = []                  # failed unfinished files that could not be deleted
        self.plain_deleted = False          # RAR made a file without encryption, and that file is certainly gone again
        self._making = None                 # part whose .partial this run really created and has not yet renamed or deleted
        self.stop_reason = ""
        self.replace_ok = {}                # {situation: whether the user agreed to replace}
        self.locked = False

    # ── Before starting ──
    def _prepare(self):
        man = self.man
        check_name(self.name)
        if not self.numbers:
            raise CopyError("split.nothing_chosen")
        if not os.path.isdir(self.folder):
            raise CopyError("split.no_folder")
        if not 1 <= self.recovery <= 10:
            raise CopyError("split.recovery_range", low=1, high=10)
        names = [file_name(self.name, n, self.fmt) for n in self.numbers]
        outs = [os.path.join(self.folder, x) for n in names for x in (n, n + ".partial")]
        outs += [os.path.join(d, self.name + x) for d in (self.folder, self.manifest_dir) if d
                 for x in (".md5", ".split.json")]
        C.forbid_outputs([self.copy], outs)
        if self.fmt == RAR:
            pw = self.password = self.book.current
            R.validate_password(pw or "")
            self.tools.need_rar()
            self._same_password(pw)
            self.detail = tr("detail.rar_test")
            self.tools.self_test(self.folder, pw, self.recovery, self)
        f = winfile.RawFile(self.copy)
        try:
            if f.size() != man.size:
                raise CopyError("split.copy_size", now=C.commas(f.size()), want=C.commas(man.size))
            b, bad = C.Buffer(), 0
            for i in {0, man.nblocks - 1}:
                n = man.block_len(i)
                ok = C.read_resilient(f, b.addr, n, i * BLOCK, self, self.stopping)
                bad += ok and blake3(b.view[:n]).digest() != man.blocks[i]     # unreadable does not mean a different version
            if man.nblocks > 1 and bad == 2:
                raise CopyError(join([tr("split.copy_other_version"), doubt_text("other")]))
        except BaseException:
            f.close()
            raise
        return f

    def _same_password(self, pw):
        """If the folder already holds a RAR set of the same name, first confirm that the entered password opens it."""
        pat = re.compile(re.escape(self.name) + r"\.\d{3}\.rar$", re.I)
        for n in sorted(os.listdir(self.folder)):
            if not pat.match(n):
                continue
            try:
                ok = R.read_header(os.path.join(self.folder, n)).password_ok(pw)
            except OSError:
                continue
            if ok is None:
                continue
            if not ok and not self.ask(
                    "warn", tr("split.ask.password_title"),
                    join([tr("split.ask.password"), tr("split.ask.password_effect")], "para")):
                raise CopyError("split.password_differs")
            return

    # ── Main flow ──
    def _work(self):
        man = self.man
        self.phase = "preflight"
        f = self._prepare()
        try:
            self.check_cancel()
            self.ledger = Ledger(self.name, self.folder)
            self.cloud = CloudList(self.name, self.folder, self.manifest_dir)
            self.begin("splitting", 2 * sum(man.parts[n - 1][1] for n in self.numbers))
            for k, n in enumerate(self.numbers, 1):
                self.check_cancel()
                self.head = {"piece": "%03d" % n, "number": k, "total": len(self.numbers)}
                base = self.done
                try:
                    go = self._one(f, n)
                except C.ERRORS as e:
                    self.check_cancel()
                    why = C.error_text(e)
                    self.failed.append((n, why))
                    self.say(tr("split.piece_failed", piece="%03d" % n, error=why))
                    for i in man.part_blocks(n - 1):
                        self.tracks[1].states[i] = C.BAD
                    if why.key == "rar.not_encrypted":      # the next one would not be encrypted either: stop everything
                        gone = not os.path.lexists(os.path.join(self.folder, file_name(self.name, n, self.fmt) + ".partial"))
                        self.plain_deleted = gone and n not in self.leftover
                        raise CopyError(why)
                    go = True
                self.done = base + 2 * man.parts[n - 1][1]
                if not go:
                    break
        finally:
            self.io_since = None
            f.close()
        self._success = not self.stopping() and not self.failed and len(self.made) + len(self.skipped) == len(self.numbers)

    def _paint(self, n, state):
        for i in self.man.part_blocks(n - 1):
            self.tracks[1].states[i] = state

    def _one(self, f, n):
        """Make part n. Returns False = not enough space, stop here."""
        fn = file_name(self.name, n, self.fmt)
        path, tmp = os.path.join(self.folder, fn), os.path.join(self.folder, fn + ".partial")
        b3 = self.man.parts[n - 1][2]
        existed = os.path.exists(path)
        if existed:
            if self.ledger.matches(fn, path, b3):           # verified, size/time unchanged; stays grey: not read now
                self.cloud.put(fn, self.ledger.md5(fn), self.check_cancel)
                self.skipped.append(n)
                self.trusted.append(n)
                return True
            self.detail = tr("split.detail.checking", **self.head)
            base = self.done
            md5 = self._verify(n, path)
            self.done = base
            if self.stopping():
                return True
            if md5:
                self._register(n, fn, path, md5)
                self.skipped.append(n)
                return True
            locked = self.locked
            if locked not in self.replace_ok:
                case = "locked" if locked else "differs"
                self.replace_ok[locked] = self.ask(
                    "warn", tr("split.ask.%s_title" % case),
                    join([tr("split.ask." + case, piece="%03d" % n), tr("split.ask.replace")], "para"))
            if not self.replace_ok[locked]:
                raise CopyError("split.not_replaced_locked" if locked else "split.not_replaced")
        need = (R.estimated_size(self.man.parts[n - 1][1], self.recovery) if self.fmt == RAR
                else self.man.parts[n - 1][1]) + Job_MARGIN
        if os.path.exists(tmp):
            if not self.ledger.making(fn + ".partial"):     # not recorded by this program: may be the user's file, ask first
                if "partial" not in self.replace_ok:
                    self.replace_ok["partial"] = self.ask(
                        "danger", tr("split.ask.partial_title"),
                        join([tr("split.ask.partial", piece="%03d" % n), tr("split.ask.partial_effect"),
                              tr("split.ask.partial_yours")], "para"))
                if not self.replace_ok["partial"]:
                    raise CopyError("split.partial_refused")
            self.check_cancel()
            if not self._discard(n, tmp, 20):               # unfinished file from an interrupted run (our temporary name)
                raise CopyError("split.partial_stuck")
        free = shutil.disk_usage(self.folder).free
        if free < need:
            self.stop_reason = tr("split.no_space", piece="%03d" % n, need=C.human(need), free=C.human(free))
            self.say(self.stop_reason)
            return False
        good = False
        self.ledger.mark(fn + ".partial", True)
        try:
            self.detail = tr("split.detail.making", **self.head)
            (self._make_rar if self.fmt == RAR else self._make_raw)(f, n, tmp)
            if self.stopping():
                return True
            self._paint(n, C.FIXED)
            self.detail = tr("split.detail.verifying", **self.head)
            C.retry_busy(lambda: winfile.purge_cache(tmp))
            md5 = self._verify(n, tmp)
            if self.stopping():
                return True
            if not md5:
                raise CopyError("split.verify_failed")
            self.check_cancel()
            if existed:
                atomic.replace_with_retry(tmp, path, retries=100)       # user agreed to replace, new file verified
            else:
                C.retry_busy(lambda: os.rename(tmp, path))              # fails if the destination exists; never overwrites
            good, self._making = True, None
        finally:
            if not good and not self._closed:               # stuck thread resuming after the job ended: touch nothing
                if self._making:
                    self._discard(n, tmp, 5)
                    self._making = None
                else:                                       # never created: any file there is not ours
                    self._unmark(tmp)
        self._register(n, fn, path, md5)
        self.made.append(n)
        return True

    def _discard(self, n, tmp, seconds):
        """Delete an unfinished file. If it cannot be deleted, record it: the conclusion must tell the user, and must not
        say it was deleted.
        """
        try:
            if os.path.exists(tmp):
                C.retry_busy(lambda: os.remove(tmp), seconds)
        except C.ERRORS:
            if n not in self.leftover:
                self.leftover.append(n)
            return False
        if n in self.leftover:
            self.leftover.remove(n)
        self._unmark(tmp)
        return True

    def _unmark(self, tmp):
        try:
            self.ledger.mark(os.path.basename(tmp), False)
        except C.ERRORS:                                    # our file is already gone; a marker left behind is harmless
            pass

    def _register(self, n, fn, path, md5):
        """Records made after verification passes. The in-progress marker is cleared first: then, whichever later step is
        interrupted, a .partial of the same name is never mistaken for ours and deleted.

        Every save is preceded and followed by a stop check: a stuck thread that resumes later must not update the
        completion records.
        """
        self.ledger.mark(fn + ".partial", False)
        self.check_cancel()
        self.cloud.put(fn, md5, self.check_cancel)
        self.check_cancel()
        self.ledger.put(fn, path, self.man.parts[n - 1][2], md5)
        self._paint(n, C.OK)

    def _feed(self, f, n, sink):
        """Read part n, check it block by block against the manifest, and hand each to sink(block)."""
        r = _SourceReader(self, f, self.man.part_blocks(n - 1))
        self.clocks.append(r)
        r.start()
        try:
            for i in self.man.part_blocks(n - 1):
                b = r.get()
                if b is None:
                    return
                try:
                    sink(b)
                finally:
                    self.pool.give_back(b)
                self.tracks[1].states[i] = C.FIXED
                self.done += b.length
        finally:
            r.close()
            self.clocks.remove(r)

    def _make_rar(self, f, n, tmp):
        if os.path.lexists(tmp):                            # RAR must create the file itself (no reserving), so look again
            raise _Occupied()
        c = self.tools.create(tmp, n, self.recovery, self.password)
        self._making = n
        self.procs.add(c)
        checked = False

        def sink(b):
            nonlocal checked
            self.io_since = time.monotonic()
            try:
                c.write(b.view[:b.length])
            finally:
                self.io_since = None
            if not checked:                                 # spot missing encryption early, without finishing the part
                state = R.header_encrypted(tmp)
                if state is False:
                    raise CopyError("rar.not_encrypted")
                checked = state is True
        try:
            self._feed(f, n, sink)
            if self.stopping():
                return
            c.finish()
        except CopyError:
            c.kill()
            if R.not_ours(tmp, c.proc.returncode):
                self._making = None
                raise _Occupied() from None
            raise
        finally:
            self.io_since = None
            c.kill()
            self.procs.discard(c)

    def _make_raw(self, f, n, tmp):
        if not winfile.reserve(tmp):
            raise _Occupied()
        self._making = n
        out = C.retry_busy(lambda: winfile.RawFile(tmp, write=True))
        start, size = self.man.parts[n - 1][:2]
        try:
            def sink(b):
                C.pad_zero(b, b.length)
                C.write_all(out, b.addr, C.align_up(b.length), b.offset - start, self, lambda: self.fatal is not None)
            self._feed(f, n, sink)
            if not self.stopping():
                self.io_since = time.monotonic()
                out.set_size(size)
                out.flush()
        finally:
            self.io_since = None
            out.close()

    def _verify(self, n, path):
        """Read-back verification. If the content matches the manifest, return the MD5 of this file itself, else None."""
        man, (start, size, b3, md5) = self.man, self.man.parts[n - 1]
        blocks = man.part_blocks(n - 1)
        b, h = C.Buffer(), blake3()
        self.locked = False
        if self.fmt == RAR:
            head = R.read_header(path)
            pw = next((p for p in self.book.all() if head.password_ok(p) is not False), None)
            self.locked = head.kind == "encrypted" and pw is None       # cannot open is not the same as mismatch
            if head.kind != "encrypted" or pw is None:
                return None
            m, x, ok, rc = _Md5OnDisk(self, path), None, False, None
            self.clocks.append(m)
            m.start()
            try:                                            # from here, on any failure wait for m, or it keeps the file held
                x = self.tools.extract(path, pw)
                self.procs.add(x)
                for i in blocks:
                    if self.stopping():
                        return None
                    k = man.block_len(i)
                    self.io_since = time.monotonic()
                    got = x.read_into(b.view[:k])
                    self.io_since = None
                    if got != k or blake3(b.view[:k]).digest() != man.blocks[i]:
                        break
                    h.update(b.view[:k])
                    self.done += k
                else:
                    ok = x.read_into(b.view[:1]) == 0 and h.hexdigest() == b3
            finally:
                self.io_since = None
                m.quit = not ok
                try:
                    if x:
                        self.procs.discard(x)
                        rc = x.close()
                finally:
                    m.join()
                    self.clocks.remove(m)
            if m.error:
                raise CopyError("split.read_back_failed", error=m.error)
            return m.digest if ok and rc == 0 else None
        f = winfile.RawFile(path)
        try:
            if f.size() != size:
                return None
            hm = hashlib.md5()
            for i in blocks:
                if self.stopping():
                    return None
                k = man.block_len(i)
                C.read_exact(f, b.addr, k, i * BLOCK - start, self)
                if blake3(b.view[:k]).digest() != man.blocks[i]:
                    return None
                hm.update(b.view[:k])
                self.done += k
            return md5 if hm.hexdigest() == md5 else None
        finally:
            f.close()

    # ── Conclusion ──
    def _finish(self):
        self.password = None
        n = len(self.made) + len(self.skipped)
        text = tr("split.counts", made=len(self.made), existing=len(self.skipped))
        self.tracks[1].say(text, "ok" if self._success else "warn")
        if self.stopping():
            return
        k, level = len(self.trusted), "ok"
        if self._success and k == len(self.numbers):
            said = [tr("split.nothing_to_do", count=k), tr("split.not_read")]
        elif self._success and k:
            said = [tr("split.done"), text, tr("split.n_verified", count=n - k), tr("split.n_trusted", count=k),
                    tr("split.not_read")]
        elif self._success:
            said = [tr("split.done_verified"), text]
        elif self.stop_reason:
            said, level = [self.stop_reason, tr("split.so_far", done=n, total=len(self.numbers))], "warn"
        else:
            said, level = [tr("split.n_failed", count=len(self.failed),
                              pieces=C.ranges_text([k for k, _ in self.failed])), text], "bad"
        self.conclude(join(said + [self.stop_note()]), level)

    def stop_note(self):
        notes = [tr("split.unencrypted_deleted")] if self.plain_deleted else []
        if self.leftover:
            notes.append(tr("split.leftover", pieces=C.ranges_text(self.leftover)))
        if self._making:                                    # thread stuck in a system call, no chance to clean up
            notes.append(tr("split.maybe_leftover", piece="%03d" % self._making))
        return join(notes) if notes else ""

    password = None

    def _report_body(self):
        man = self.man
        out = [tr("report.manifest", version=man.version, created=man.created_text(), bytes=C.commas(man.size)),
               tr("report.copy", drive=C.drive_tag(self.copy)), tr("report.output", drive=C.drive_tag(self.folder)),
               tr("report.format_rar", percent=self.recovery) if self.fmt == RAR else tr("report.format_raw")]
        checked = [n for n in self.skipped if n not in self.trusted]
        for key, nums in (("report.made", self.made), ("report.existing_checked", checked), ("report.trusted", self.trusted)):
            if nums:
                out.append(tr(key, pieces=C.ranges_text(nums)))
        return out + [tr("split.piece_failed", piece="%03d" % n, error=why) for n, why in self.failed]


assert GiB % BLOCK == 0
