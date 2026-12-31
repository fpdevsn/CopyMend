# SPDX-License-Identifier: GPL-3.0-or-later
"""
Atomic file saving: after a power cut, crash or forced kill in the middle of a write, the original file is still there.

How it works:
1. The content is first written to a temp file in the same folder, `<name>.<process ID>.<8 random characters>.jktmp`
   (optionally flushed to disk with fsync).
2. Then `os.replace` swaps it in at once (a rename within one disk is atomic: others see either the old file or the new one).
3. On Windows, replacing fails while the target is temporarily locked (antivirus scan, indexing service, the user has it
   open). It is retried after a short wait; the count and interval are configurable. If it still fails at the limit,
   `FileBusyError` is raised and the original file is untouched.
4. If any step fails (including Ctrl+C), the temp file is deleted and the error is raised.
5. If the process is killed during a write, the temp file stays behind (an orphan); it is cleaned up automatically the next
   time this file is read (only temp files following this package's naming, and only those whose owner process is gone
   or that have been there a long time).

This module uses only the standard library and can be used on its own.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import threading
import time
from typing import Any, Optional

from . import _fs, _proc
from ._fs import PathLike
from .errors import FileBusyError

__all__ = [
    "write_bytes", "write_text", "write_json", "read_bytes", "read_text", "read_json",
    "replace_with_retry", "clean_temp_files", "TEMP_SUFFIX", "DEFAULT_RETRIES", "DEFAULT_RETRY_DELAY",
]

TEMP_SUFFIX = ".jktmp"
DEFAULT_RETRIES = 30          # maximum extra attempts when replacing fails
DEFAULT_RETRY_DELAY = 0.1     # wait between attempts (seconds); about 3 seconds in total by default
STALE_AFTER = 3600.0          # temp files older than this (seconds) are orphans even if the owner process still runs

_RETRY_WINERRORS = {5, 32, 33, 1224}   # access denied, sharing violation, lock violation, user-mapped section open
_MAX_PREFIX = 200                      # characters of the original name kept in the temp name (255 limit per name)

_inflight: set = set()                 # temp files this process is writing (skipped when cleaning orphans)
_inflight_lock = threading.Lock()


def _prefix(name: str) -> str:
    return name if len(name) <= _MAX_PREFIX else name[:_MAX_PREFIX]


def _is_retryable(e: OSError) -> bool:
    if isinstance(e, PermissionError):
        return True
    return getattr(e, "winerror", None) in _RETRY_WINERRORS


def replace_with_retry(src: PathLike, dst: PathLike, *, retries: int = DEFAULT_RETRIES,
                       retry_delay: float = DEFAULT_RETRY_DELAY) -> None:
    """`os.replace(src, dst)`, retried while a file is temporarily locked.

    Raises `FileBusyError` if it still fails at the limit (src is not deleted).
    """
    s, d = _fs.lp(src), _fs.lp(dst)
    attempts = 0
    while True:
        attempts += 1
        try:
            os.replace(s, d)
            return
        except OSError as e:
            if not _is_retryable(e):
                raise
            if attempts > max(0, int(retries)):
                raise FileBusyError(_fs.plain(d), attempts) from e
            time.sleep(max(0.0, float(retry_delay)))


def write_bytes(path: PathLike, data: bytes, *, fsync: bool = True, retries: int = DEFAULT_RETRIES,
                retry_delay: float = DEFAULT_RETRY_DELAY, make_dirs: bool = True) -> None:
    """Write bytes atomically.

    Arguments:
      fsync: make sure the content is on disk before swapping it in (guards against power cuts; a bit slower).
             May be False if only a forced kill of the program matters.
      retries / retry_delay: how many retries, and how many seconds apart, while the target file is locked.
      make_dirs: create the parent folder if it does not exist.
    Errors: FileBusyError (retry limit reached); other OSError (disk full, no permission, path not found...) is raised as is.
    """
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise TypeError("data must be bytes")
    target = _fs.lp(path)
    folder, name = os.path.split(target)
    if make_dirs and folder and not os.path.isdir(folder):
        os.makedirs(folder, exist_ok=True)
    tmp = os.path.join(folder, f"{_prefix(name)}.{os.getpid()}.{secrets.token_hex(4)}{TEMP_SUFFIX}")
    key = os.path.normcase(tmp)
    with _inflight_lock:
        _inflight.add(key)
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
                     | getattr(os, "O_NOINHERIT", 0), 0o666)
        try:
            view = memoryview(data)
            while view:
                n = os.write(fd, view)
                view = view[n:]
            if fsync:
                os.fsync(fd)
        finally:
            os.close(fd)
        replace_with_retry(tmp, target, retries=retries, retry_delay=retry_delay)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise
    finally:
        with _inflight_lock:
            _inflight.discard(key)


def write_text(path: PathLike, text: str, *, encoding: str = "utf-8", **kwargs: Any) -> None:
    """Write text atomically (no newline translation: `\\n` is written as `\\n`). Other arguments as in `write_bytes`."""
    write_bytes(path, text.encode(encoding), **kwargs)


def write_json(path: PathLike, obj: Any, *, indent: Optional[int] = 2, ensure_ascii: bool = False,
               sort_keys: bool = False, **kwargs: Any) -> None:
    """Write JSON (UTF-8) atomically.

    Raises TypeError / ValueError if the object cannot be converted to JSON; the file is untouched.
    Other arguments as in `write_bytes`.
    """
    text = json.dumps(obj, ensure_ascii=ensure_ascii, indent=indent, sort_keys=sort_keys)
    write_bytes(path, text.encode("utf-8"), **kwargs)


def clean_temp_files(path: PathLike, *, stale_after: float = STALE_AFTER) -> int:
    """Delete the orphan temp files of the file `path`; return how many were deleted.

    Only files following this package's naming (`<name>.<process ID>.<8 random characters>.jktmp`) are handled.
    A file whose owner process is still running and that is younger than `stale_after` seconds is left alone
    (another process may be writing it).
    """
    target = _fs.lp(path)
    folder, name = os.path.split(target)
    pat = re.compile(re.escape(_prefix(name)) + r"\.(\d+)\.[0-9a-f]{8}" + re.escape(TEMP_SUFFIX) + r"$",
                     re.IGNORECASE if os.name == "nt" else 0)
    removed = 0
    me = os.getpid()
    now = time.time()
    try:
        entries = list(os.scandir(folder))
    except OSError:
        return 0
    for ent in entries:
        m = pat.match(ent.name)
        if not m:
            continue
        full = os.path.join(folder, ent.name)
        with _inflight_lock:
            if os.path.normcase(full) in _inflight:
                continue
        pid = int(m.group(1))
        try:
            age = now - ent.stat().st_mtime
        except OSError:
            continue
        if pid != me and _proc.pid_alive(pid) and age < stale_after:
            continue
        try:
            os.remove(full)
            removed += 1
        except OSError:
            pass
    return removed


def read_bytes(path: PathLike, *, clean_temp: bool = True) -> bytes:
    """Read a file; with `clean_temp=True` also delete its orphan temp files. Raises FileNotFoundError if it is missing."""
    if clean_temp:
        clean_temp_files(path)
    with open(_fs.lp(path), "rb") as f:
        return f.read()


def read_text(path: PathLike, *, encoding: str = "utf-8", clean_temp: bool = True) -> str:
    return read_bytes(path, clean_temp=clean_temp).decode(encoding)


def read_json(path: PathLike, *, clean_temp: bool = True) -> Any:
    """Read JSON (UTF-8, a leading BOM is allowed). Raises ValueError (json.JSONDecodeError) on invalid JSON."""
    return json.loads(read_bytes(path, clean_temp=clean_temp).decode("utf-8-sig"))
