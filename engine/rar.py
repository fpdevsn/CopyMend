# SPDX-License-Identifier: GPL-3.0-or-later
"""Everything to do with RAR lives here: finding the tools, creating, extracting, repairing, and passwords.

Password rules:
  - Kept only in memory (PasswordBook). Never written to any file, never on a command line, in error messages or on screen.
  - To Rar.exe (creating): standard input carries the data, so the password goes through an environment variable.
    Testing showed WinRAR 7.30 reads RARINISWITCHES. With a wrong variable name RAR neither encrypts nor reports an
    error, so there are two checks: self_test() and header_encrypted().
  - To UnRAR.exe, and to Rar.exe for repair: through standard input.
The text output of RAR and UnRAR contains paths and varies with language, so it is always discarded; only the exit code
and the actual content are used.
"""
import contextlib
import ctypes
import hashlib
import hmac
import msvcrt
import os
import re
import shutil
import subprocess
import time
import zlib

from i18n import tr

from .common import BLOCK, MiB, CopyError

PASSWORD_ENV = "RARINISWITCHES"             # variable name confirmed by testing with WinRAR 7.30
MIN_VERSION = (7, 23)
SIGNATURE = b"Rar!\x1a\x07\x01\x00"
INNER = "data.%03d"                         # name inside the RAR; visible only with the password; identifies the part
_NO_WINDOW = 0x08000000
_PIPE = 1 * MiB

_EXIT_CODES = (1, 2, 3, 5, 6, 7, 8, 9, 10, 11, 12, 13, 255)


def exit_text(rc):
    return tr("rar.exit", reason=tr("rar.exit.%d" % rc if rc in _EXIT_CODES else "rar.exit.unknown"), number=rc)


# ───────────────────────── Passwords ─────────────────────────

def validate_password(pw):
    """Raise CopyError if the rules are not met; the message does not contain the password."""
    if not pw:
        raise CopyError("password.empty")
    if len(pw) > 127:
        raise CopyError("password.too_long", limit=127, length=len(pw))
    if any(not (0x21 <= ord(c) <= 0x7E) or c == '"' for c in pw):
        raise CopyError("password.characters")


class PasswordBook:
    """The passwords entered since the program was opened. Gone on closing the program or clearing the passwords."""

    def __init__(self):
        self._items = []

    def add(self, pw):
        validate_password(pw)
        if pw in self._items:
            self._items.remove(pw)
        self._items.insert(0, pw)           # most recently entered is tried first

    def clear(self):
        self._items.clear()

    def all(self):
        return list(self._items)

    @property
    def current(self):
        return self._items[0] if self._items else None

    def __len__(self):
        return len(self._items)

    def __repr__(self):
        return "<PasswordBook: %d>" % len(self._items)


# ───────────────────────── RAR5 header (parsed here, independent of the WinRAR language) ─────────────────────────

class Header:
    """Header at the start of a RAR file.

    kind: "none" (not RAR5) / "damaged" / "plain" (headers not encrypted) / "encrypted".
    """

    def __init__(self, kind, kdf=0, salt=b"", check=b""):
        self.kind, self.kdf, self.salt, self.check = kind, kdf, salt, check

    def password_ok(self, pw):
        """Judge the password with the check value in the header; True / False. None if the header has no check value.

        It is checked directly rather than via UnRAR's exit code, because UnRAR may return 12 both for a wrong password
        and for a file read error.
        """
        if self.kind != "encrypted" or not self.check:
            return None
        v = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), self.salt, (1 << self.kdf) + 32, 32)
        fold = bytes(v[i] ^ v[i + 8] ^ v[i + 16] ^ v[i + 24] for i in range(8))
        return hmac.compare_digest(fold, self.check)


def _vint(d, i):
    v = shift = 0
    while True:
        c = d[i]
        i += 1
        v |= (c & 0x7F) << shift
        if not c & 0x80:
            return v, i
        shift += 7
        if shift > 63:
            raise ValueError


def read_header(path):
    """Layout: signature 8, CRC32 4, header size, type, ... In a file made with -hp the first header is always type 4
    (archive encryption).
    """
    with open(path, "rb") as f:
        d = f.read(256)
    if d[:8] != SIGNATURE:
        return Header("none")
    try:
        size, i = _vint(d, 12)
        end = i + size
        crc_ok = end <= len(d) and zlib.crc32(d[12:end]) == int.from_bytes(d[8:12], "little")
        kind, i = _vint(d, i)
        if kind != 4:
            return Header("plain" if kind == 1 and (crc_ok or end > len(d)) else "damaged")
        if not crc_ok:
            return Header("damaged")
        flags, i = _vint(d, i)
        if flags & 1:
            _, i = _vint(d, i)
        _, i = _vint(d, i)                              # encryption version
        eflags, i = _vint(d, i)
        kdf, salt, check = d[i], d[i + 1:i + 17], b""
        if eflags & 1:
            raw = d[i + 17:i + 29]
            if len(raw) == 12 and hashlib.sha256(raw[:8]).digest()[:4] == raw[8:]:
                check = raw[:8]
        if kdf > 24:
            return Header("damaged")
        return Header("encrypted", kdf, salt, check)
    except (IndexError, ValueError):
        return Header("damaged")


def header_encrypted(path):
    """True = names and content are encrypted; False = not encrypted; None = cannot tell yet (file only just created)."""
    try:
        with open(path, "rb") as f:
            d = f.read(32)
    except OSError:
        return None
    if len(d) < 32:
        return None
    if d[:8] != SIGNATURE:
        return False
    try:
        _, i = _vint(d, 12)
        return _vint(d, i)[0] == 4
    except (IndexError, ValueError):
        return False


# ───────────────────────── Subprocesses ─────────────────────────

def _clean_env():
    return {k: v for k, v in os.environ.items() if k.upper() not in ("RAR", "RARINISWITCHES")}


def _big_pipe():
    """A larger pipe: the default of only 4 KiB is too slow for large amounts of data.

    Returns (read-end file object, write-end fd).
    """
    import _winapi
    r, w = _winapi.CreatePipe(None, _PIPE)
    return os.fdopen(msvcrt.open_osfhandle(r, os.O_RDONLY), "rb", 0), msvcrt.open_osfhandle(w, 0)


class Extractor:
    """Have UnRAR extract to standard output and read as it goes, with no intermediate file.

    Damaged content is still output (-kb); the caller checks it block by block.
    """

    def __init__(self, unrar, path, password):
        out, w = _big_pipe()
        try:
            self.proc = subprocess.Popen(
                [unrar, "p", "-kb", "-inul", "-cfg-"] + ([] if password else ["-p-"]) + ["--", path],
                stdin=subprocess.PIPE, stdout=w, stderr=subprocess.DEVNULL, env=_clean_env(), creationflags=_NO_WINDOW)
        except OSError:
            out.close()
            raise CopyError("rar.cannot_run", program="UnRAR.exe") from None
        finally:
            os.close(w)
        self.out = out
        try:
            if password:
                self.proc.stdin.write((password + "\n").encode("ascii"))
            self.proc.stdin.close()
        except OSError:
            pass

    def read_into(self, view):
        """Fill view as far as possible and return the actual length; shorter than view means the end was reached."""
        got = 0
        while got < len(view):
            n = self.out.readinto(view[got:got + 4 * MiB])
            if not n:
                break
            got += n
        return got

    def kill(self):
        if self.proc.poll() is None:
            self.proc.kill()

    def close(self):
        """Close and return the exit code. Closing before everything is read aborts UnRAR."""
        self.out.close()
        try:
            return self.proc.wait(30)
        except subprocess.TimeoutExpired:
            self.kill()
            return self.proc.wait(30)


@contextlib.contextmanager
def _watched(job, proc=None):
    """Register the subprocess with the job while it runs: cancel kills it, and the watchdog stops the job if it is
    unresponsive for too long. Right afterwards, check whether the job was stopped.
    """
    if not job:
        yield
        return
    if proc:
        job.procs.add(proc)
    job.io_since = time.monotonic()
    try:
        yield
    finally:
        job.io_since = None
        job.procs.discard(proc)
        job.check_cancel()                                  # aborted subprocesses fail too; don't blame file or password


def not_ours(path, rc):
    """After creating failed, judge whether RAR made the file at this location. True only if it certainly did not.

    If another file was already there, RAR leaves it alone and exits with 13 (damaged archive); a file that RAR itself
    created always starts with the RAR signature.
    """
    try:
        with open(path, "rb") as f:
            d = f.read(len(SIGNATURE))
    except OSError:
        return False
    return rc == 13 or len(d) == len(SIGNATURE) and d != SIGNATURE


class Creator:
    """Start RAR, which takes data from standard input and makes a standalone, encrypted RAR5 with a recovery record."""

    def __init__(self, rar, archive, number, recovery, password):
        env = _clean_env()
        env[PASSWORD_ENV] = '"-hp%s"' % password
        args = [rar, "a", "-m0", "-htb", "-rr%d" % recovery, "-y", "-inul", "-si" + INNER % number, "--", archive]
        self.archive = archive
        try:
            self.proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                         stderr=subprocess.DEVNULL, env=env, bufsize=0, creationflags=_NO_WINDOW)
        except OSError:
            raise CopyError("rar.cannot_run", program="Rar.exe") from None

    def write(self, view):
        try:
            while len(view):
                view = view[self.proc.stdin.write(view[:4 * MiB]):]
        except OSError:
            rc = self.proc.wait(30)
            raise CopyError("rar.interrupted", reason=exit_text(rc)) from None

    def finish(self):
        """Wrap up after all data is sent. Counts only if RAR succeeded and encryption is confirmed; otherwise raise."""
        self.proc.stdin.close()
        rc = self.proc.wait()
        if rc != 0:
            raise CopyError("rar.create_failed", reason=exit_text(rc))
        if header_encrypted(self.archive) is not True:
            raise CopyError("rar.not_encrypted")

    def kill(self):
        if self.proc.poll() is None:
            self.proc.kill()
            try:
                self.proc.wait(30)
            except subprocess.TimeoutExpired:
                pass


# ───────────────────────── Tool locations ─────────────────────────

def file_version(path):
    """File version of an executable, e.g. (7, 30, 0, 0); None if it cannot be read."""
    v = ctypes.WinDLL("version")
    n = v.GetFileVersionInfoSizeW(ctypes.c_wchar_p(path), None)
    if not n:
        return None
    buf = ctypes.create_string_buffer(n)
    p, k = ctypes.c_void_p(), ctypes.c_uint()
    if not v.GetFileVersionInfoW(ctypes.c_wchar_p(path), 0, n, buf) or \
            not v.VerQueryValueW(buf, ctypes.c_wchar_p("\\"), ctypes.byref(p), ctypes.byref(k)) or k.value < 16:
        return None
    ms, ls = (ctypes.c_uint32 * 4).from_address(p.value)[2:4]
    return ms >> 16, ms & 0xFFFF, ls >> 16, ls & 0xFFFF


def _candidates():
    import winreg
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for name in ("exe64", "exe32"):
            try:
                with winreg.OpenKey(root, r"SOFTWARE\WinRAR") as k:         # read only; the registry is never written
                    yield os.path.join(os.path.dirname(winreg.QueryValueEx(k, name)[0]), "Rar.exe")
            except OSError:
                pass
    for v in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)"):
        if os.environ.get(v):
            yield os.path.join(os.environ[v], "WinRAR", "Rar.exe")
    found = shutil.which("Rar.exe")
    if found:
        yield found


class RarTools:
    """The user's own WinRAR: Rar.exe (creating and recovery record repair) and UnRAR.exe (reading).

    WinRAR is not shipped with this program. Both executables must come from the same folder and both must be new enough;
    if either is missing or too old, that installation is not used at all and both paths are None.
    note: which WinRAR is in use, or why there is none.
    """

    def __init__(self, rar=None, search=True):
        self.rar = self.unrar = None
        self.note = tr("rar.not_found")
        need = "%d.%d" % MIN_VERSION
        for p in ([rar] if rar else []) + (list(_candidates()) if search else []):
            if not os.path.isfile(p):
                continue
            un = os.path.join(os.path.dirname(p), "UnRAR.exe")
            if not os.path.isfile(un):
                self.note = tr("rar.no_unrar")
                continue
            v, w = file_version(p), file_version(un)
            if v and w and min(v[:2], w[:2]) >= MIN_VERSION:
                self.rar, self.unrar, self.note = p, un, tr("rar.found", version="%d.%02d" % v[:2])
                break
            self.note = tr("rar.too_old", version=need)

    def need_rar(self):
        if not self.rar:
            raise CopyError("rar.needed_to_create", version="%d.%d" % MIN_VERSION, reason=self.note)
        return self.rar

    def need_unrar(self):
        if not self.unrar or not os.path.isfile(self.unrar):
            raise CopyError("rar.needed_to_read", version="%d.%d" % MIN_VERSION)
        return self.unrar

    # ── Reading ──
    def inner_names(self, path, password):
        """File names inside the RAR; [] if it cannot be opened. (-inul must not be added: it suppresses the list too.)"""
        try:
            r = subprocess.run([self.need_unrar(), "lb", "-cfg-"] + ([] if password else ["-p-"]) + ["--", path],
                               input=((password or "") + "\n").encode("ascii"), stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, env=_clean_env(), timeout=120, creationflags=_NO_WINDOW)
        except (OSError, subprocess.TimeoutExpired):
            return []
        return [x for x in r.stdout.decode("utf-8", "replace").splitlines() if x]

    def extract(self, path, password):
        return Extractor(self.need_unrar(), path, password)

    # ── Creating ──
    def create(self, archive, number, recovery, password):
        return Creator(self.need_rar(), archive, number, recovery, password)

    def self_test(self, folder, password, recovery=5, job=None):
        """Before starting, make a small RAR: confirm it is really encrypted, opens with the password you entered, and
        that the recovery record can really repair damage.

        Creating passes the password through an environment variable; opening uses UnRAR.exe with the password on
        standard input. Because the two paths differ, "the password did not take effect" and "the password was read as
        different characters" are caught now instead of after many hours of work.
        The recovery record is the same: if it does not work nothing shows until a file is damaged and cannot be
        repaired, so a small stretch is damaged on purpose and tried first.
        """
        validate_password(password)
        name = "_copymend_selftest_%d" % os.getpid()
        path, fix_dir = os.path.join(folder, name + ".rar"), os.path.join(folder, name)
        data = os.urandom(MiB)
        try:
            self._clean_tests(folder)                       # left over from a test that was force-killed
            c = self.create(path, 0, recovery, password)
            try:
                with _watched(job, c):
                    c.write(memoryview(data))
                    c.proc.stdin.close()
                    rc = c.proc.wait(120)
            except subprocess.TimeoutExpired:
                raise CopyError("rartest.no_answer") from None
            finally:
                c.kill()
            if rc != 0:
                raise CopyError("rartest.failed", reason=exit_text(rc))
            h = read_header(path)
            if h.kind != "encrypted":
                raise CopyError("rartest.not_encrypted")
            if not self._opens(path, password, data, job):
                raise CopyError("rartest.cannot_open")
            with open(path, "r+b") as f:                    # damage 64 bytes in the middle of the data area
                f.seek(len(data) // 2)
                old = f.read(64)
                f.seek(len(data) // 2)
                f.write(bytes(x ^ 0xFF for x in old))
            if self._opens(path, password, data, job):
                raise CopyError("rartest.damage_unnoticed")
            os.mkdir(fix_dir)
            with _watched(job):
                fixed = self.repair(path, fix_dir, job, 120)
            if not fixed or header_encrypted(fixed) is not True or not self._opens(fixed, password, data, job):
                raise CopyError("rartest.recovery_useless")
        finally:
            self._clean_tests(folder)

    def _opens(self, path, password, data, job=None):
        """It opens, and the content is exactly the same as data."""
        x = self.extract(path, password)
        got = bytearray(len(data) + 1)
        with _watched(job, x):
            try:
                n = x.read_into(memoryview(got))
            finally:
                rc = x.close()
        return rc == 0 and got[:n] == data

    @staticmethod
    def _clean_tests(folder):
        """Delete the self-test files and temp folders; only this program's fixed name format is recognized, and inside
        a folder only files produced by repair are deleted.
        """
        for n in os.listdir(folder):
            m, p = re.fullmatch(r"_copymend_selftest_[0-9]+(\.rar)?", n), os.path.join(folder, n)
            if not m:
                continue
            try:
                if m.group(1):
                    os.remove(p)
                elif os.path.isdir(p) and not os.path.islink(p):
                    for x in os.listdir(p):
                        if re.match(r"(fixed|rebuilt)\.", x, re.I):
                            os.remove(os.path.join(p, x))
                    os.rmdir(p)                             # fails if anything else is in it, so it is kept
            except OSError:
                pass

    # ── Recovery record repair ──
    def repair(self, path, out_dir, job=None, timeout=None):
        """Repair with the recovery record; the result goes into out_dir and the original is untouched.

        Returns the path if a file was produced (the caller checks whether its content is right), otherwise None.
        """
        if not self.rar:
            return None
        p = subprocess.Popen([self.rar, "r", "-y", "-inul", "-cfg-", "--", path, out_dir + os.sep], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=_clean_env(), cwd=out_dir,
                             creationflags=_NO_WINDOW)
        end = time.monotonic() + timeout if timeout else None
        if job:
            job.procs.add(p)
        try:
            while p.poll() is None:
                if job and job.stopping() or end and time.monotonic() > end:
                    p.kill()
                    p.wait(30)
                    return None
                time.sleep(0.1)
        finally:
            if job:
                job.procs.discard(p)
        fixed = [n for n in os.listdir(out_dir) if n.lower().startswith("fixed.")]
        return os.path.join(out_dir, fixed[0]) if fixed else None


def estimated_size(data_len, recovery):
    """Approximate size of one RAR: content + recovery record + headers. Measured: a 5% recovery record adds about 5.2%."""
    return int(data_len * (1 + recovery * 0.0106)) + 4 * MiB


NAME_HINT = re.compile(r"\.(\d{3})(?!\d)[^.]*\.rar$", re.I)
INNER_RE = re.compile(r"^data\.(\d{3})$", re.I)

assert BLOCK % MiB == 0
