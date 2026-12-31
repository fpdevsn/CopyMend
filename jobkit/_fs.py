# SPDX-License-Identifier: GPL-3.0-or-later
"""
Small file path helpers (internal to the package).

- `lp(path)`: make the path absolute; on Windows, add the `\\\\?\\` prefix when the path is very long (240 characters or
  more), so paths over 260 characters can be accessed without enabling the system "long paths" setting.
- `same_path(a, b)`: whether two paths are the same one (ignoring case and slash direction).
"""
from __future__ import annotations

import os
from typing import Union

PathLike = Union[str, "os.PathLike[str]"]

_LONG = 240
_IS_WIN = os.name == "nt"


def lp(path: PathLike) -> str:
    """Absolute path; long Windows paths get the extended-length prefix."""
    p = os.fspath(path)
    if not isinstance(p, str):
        raise TypeError("The path must be text (str)")
    if _IS_WIN:
        if p.startswith("\\\\?\\"):
            return p
        p = os.path.abspath(p)
        if len(p) >= _LONG:
            if p.startswith("\\\\"):
                return "\\\\?\\UNC\\" + p[2:]
            return "\\\\?\\" + p
        return p
    return os.path.abspath(p)


def plain(path: PathLike) -> str:
    """Ordinary absolute path without the extended-length prefix (to show to, or return to, the caller)."""
    p = os.fspath(path)
    if _IS_WIN:
        if p.startswith("\\\\?\\UNC\\"):
            return "\\\\" + p[8:]
        if p.startswith("\\\\?\\"):
            return p[4:]
    return os.path.abspath(p)


def same_path(a: PathLike, b: PathLike) -> bool:
    return os.path.normcase(plain(a)) == os.path.normcase(plain(b))
