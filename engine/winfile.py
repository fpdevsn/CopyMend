# SPDX-License-Identifier: GPL-3.0-or-later
"""Windows file access layer: reads and writes that bypass the system cache (FILE_FLAG_NO_BUFFERING).

Why bypass the cache:
  With ordinary reads during verification, freshly written content may be answered straight from RAM, which means the
  drive was never really read.

NO_BUFFERING rules: offset, length and memory address must all be multiples of the sector size.
This program always aligns to 4096 (works for both 512e and 4Kn drives).
"""
import ctypes
from ctypes import wintypes

from i18n import plain, tr

ALIGN = 4096
IO_CHUNK = 8 * 1024 * 1024          # maximum length of a single system call

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_INVALID = ctypes.c_void_p(-1).value

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_READ = 0x1
OPEN_EXISTING = 3
FILE_FLAG_NO_BUFFERING = 0x20000000
FILE_FLAG_SEQUENTIAL_SCAN = 0x08000000
ERROR_HANDLE_EOF = 38
FILE_END_OF_FILE_INFO = 6           # information class for SetFileInformationByHandle


class _OVERLAPPED(ctypes.Structure):
    _fields_ = [("Internal", ctypes.c_void_p), ("InternalHigh", ctypes.c_void_p),
                ("Offset", wintypes.DWORD), ("OffsetHigh", wintypes.DWORD),
                ("hEvent", wintypes.HANDLE)]


_k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                             wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
_k32.CreateFileW.restype = ctypes.c_void_p
for _f in (_k32.ReadFile, _k32.WriteFile):
    _f.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
                   ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(_OVERLAPPED)]
    _f.restype = wintypes.BOOL
_k32.FlushFileBuffers.argtypes = [ctypes.c_void_p]
_k32.FlushFileBuffers.restype = wintypes.BOOL
_k32.CloseHandle.argtypes = [ctypes.c_void_p]
_k32.GetFileSizeEx.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_longlong)]
_k32.GetFileSizeEx.restype = wintypes.BOOL
_k32.SetFileInformationByHandle.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
_k32.SetFileInformationByHandle.restype = wintypes.BOOL

_memcmp = ctypes.CDLL("msvcrt").memcmp
_memcmp.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t]
_memcmp.restype = ctypes.c_int


def memequal(a, b, n):
    """Whether two memory ranges are identical (a C function, so the GIL is released while it runs)."""
    return _memcmp(a, b, n) == 0


_REASONS = {2: "winerr.file_not_found", 3: "winerr.path_not_found", 5: "winerr.access_denied", 32: "winerr.in_use",
            33: "winerr.in_use", 112: "winerr.disk_full", 39: "winerr.disk_full", 23: "winerr.crc", 1117: "winerr.io_device",
            21: "winerr.not_ready", 55: "winerr.device_gone", 433: "winerr.device_gone", 1167: "winerr.not_connected"}


def reason(code):
    """What a Windows error code means, in the interface language; None if it is not one we explain."""
    return tr(_REASONS[code]) if code in _REASONS else None


class FileError(OSError):
    """A failed access. Callers decide by ``winerror``, never by the words.

    The path is deliberately left out, so file names never get into records.
    """

    def __init__(self, key, code=None, **params):
        super().__init__()
        self.winerror = code
        what = tr(key, **params)
        self.text = what if code is None else \
            tr("file.failed", what=what, reason=reason(code) or plain(ctypes.FormatError(code).strip().rstrip("。.")), code=code)

    def __str__(self):
        return str(self.text)


def _fail(key, **params):
    raise FileError(key, ctypes.get_last_error(), **params)


class RawFile:
    """pread/pwrite interface. write=True opens exclusively; otherwise others may read but may not write."""

    def __init__(self, path, write=False):
        access = GENERIC_READ | (GENERIC_WRITE if write else 0)
        share = 0 if write else FILE_SHARE_READ
        p = path if path.startswith("\\\\") else "\\\\?\\" + path.replace("/", "\\")
        self._h = _k32.CreateFileW(p, access, share, None, OPEN_EXISTING,
                                   FILE_FLAG_NO_BUFFERING | FILE_FLAG_SEQUENTIAL_SCAN, None)
        if self._h in (None, _INVALID):
            self._h = None
            _fail("file.cannot_open")

    def size(self):
        v = ctypes.c_longlong()
        if not _k32.GetFileSizeEx(self._h, ctypes.byref(v)):
            _fail("file.cannot_get_size")
        return v.value

    def pread(self, addr, n, offset):
        """Read n bytes into addr and return the length actually read (shorter at end of file)."""
        done = 0
        while done < n:
            want = min(IO_CHUNK, n - done)
            pos = offset + done
            ov = _OVERLAPPED(Offset=pos & 0xFFFFFFFF, OffsetHigh=pos >> 32)
            got = wintypes.DWORD()
            if not _k32.ReadFile(self._h, addr + done, want, ctypes.byref(got), ctypes.byref(ov)):
                if ctypes.get_last_error() == ERROR_HANDLE_EOF:
                    break
                _fail("file.read_failed", position=format(pos, ","))
            done += got.value
            if got.value < want:
                break
        return done

    def pwrite(self, addr, n, offset):
        done = 0
        while done < n:
            want = min(IO_CHUNK, n - done)
            pos = offset + done
            ov = _OVERLAPPED(Offset=pos & 0xFFFFFFFF, OffsetHigh=pos >> 32)
            got = wintypes.DWORD()
            if not _k32.WriteFile(self._h, addr + done, want, ctypes.byref(got), ctypes.byref(ov)):
                _fail("file.write_failed", position=format(pos, ","))
            if got.value != want:
                raise FileError("file.short_write", position=format(pos, ","))
            done += got.value

    def set_size(self, size):
        v = ctypes.c_longlong(size)
        if not _k32.SetFileInformationByHandle(self._h, FILE_END_OF_FILE_INFO, ctypes.byref(v), 8):
            _fail("file.cannot_set_size")

    def flush(self):
        """Ask Windows and the drive to flush the whole write cache to disk."""
        if not _k32.FlushFileBuffers(self._h):
            _fail("file.cannot_flush")

    def close(self):
        if self._h:
            _k32.CloseHandle(self._h)
            self._h = None


def keep_awake(on):
    """Keep the system from sleeping while running (the screen may still turn off).
    The same thread must make both the on and the off call."""
    _k32.SetThreadExecutionState(0x80000001 if on else 0x80000000)


# ───────── New files, sparse files, cache purge and volume label ─────────

CREATE_NEW = 1
FILE_ATTRIBUTE_NORMAL = 0x80
FSCTL_SET_SPARSE = 0x000900C4

_k32.DeviceIoControl.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
                                 wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
_k32.DeviceIoControl.restype = wintypes.BOOL
_k32.GetVolumeInformationW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD, ctypes.c_void_p,
                                       ctypes.c_void_p, ctypes.c_void_p, wintypes.LPWSTR, wintypes.DWORD]
_k32.GetVolumeInformationW.restype = wintypes.BOOL


def reserve(path):
    """Create a brand new empty file (CREATE_NEW, so an existing file can never be overwritten).
    Returns False if a file with that name already exists; it is left untouched."""
    p = path if path.startswith("\\\\") else "\\\\?\\" + path.replace("/", "\\")
    h = _k32.CreateFileW(p, GENERIC_READ | GENERIC_WRITE, 0, None, CREATE_NEW, FILE_ATTRIBUTE_NORMAL, None)
    if h in (None, _INVALID):
        if ctypes.get_last_error() in (80, 183):
            return False
        _fail("file.cannot_create")
    _k32.CloseHandle(h)
    return True


def create_new(path):
    """Create a brand new empty file and open it for exclusive read and write. Fails if the file already exists."""
    if not reserve(path):
        raise FileError("file.already_exists")
    return RawFile(path, write=True)


def set_sparse(f, on=True):
    """Mark the file as sparse: writing a later position first then does not make Windows zero-fill everything before it.
    Returns False on file systems that do not support it (exFAT)."""
    flag, got = ctypes.c_ubyte(1 if on else 0), wintypes.DWORD()
    return bool(_k32.DeviceIoControl(f._h, FSCTL_SET_SPARSE, ctypes.byref(flag), 1, None, 0, ctypes.byref(got), None))


def purge_cache(path):
    """Flush the file's write cache to disk and make Windows drop its read cache for this file.

    How: open it unbuffered and exclusively; NTFS then discards that file's pages in the system cache.
    Another program (UnRAR) reading it afterwards gets the content from the drive, not the copy left in memory
    from when it was written.
    """
    f = RawFile(path, write=True)
    try:
        f.flush()
    finally:
        f.close()


def volume_label(root):
    """Volume label (the drive name shown in File Explorer). root is like "X:\\"; returns an empty string if unavailable."""
    buf = ctypes.create_unicode_buffer(261)
    return buf.value if _k32.GetVolumeInformationW(root, buf, 261, None, None, None, None, 0) else ""
