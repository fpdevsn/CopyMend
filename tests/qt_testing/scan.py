# SPDX-License-Identifier: GPL-3.0-or-later
"""
qt_testing.scan: forbidden widget scan (standard library only, no Qt needed)
================================================================
Scans the Python sources in a folder for Qt widgets that open separate popup windows
(QComboBox, QMenu, QCompleter, QToolTip, QMessageBox, QInputDialog, QFileDialog, QColorDialog, QFontDialog, ...)
and reports file name and line number. A program can turn it into its own automated test, so that none comes back
unnoticed:

    from qt_testing.scan import scan_forbidden
    found = scan_forbidden("gui", allow=["QFileDialog", "dialogs.py:QMessageBox"])
    assert not found, "\\n".join(str(f) for f in found)

Only identifiers in code are matched (using tokenize); mentions in comments and strings do not count.
allow: allow list, each entry may be
  "QFileDialog"              this name is allowed in every file
  "dialogs.py"               this whole file is not checked (matched against the end of the path)
  "dialogs.py:QFileDialog"   this name is allowed only in this file
"""
from __future__ import annotations

import io
import os
import tokenize
from dataclasses import dataclass
from typing import Iterable, List, Optional, Sequence

__all__ = ["FORBIDDEN", "Finding", "scan_forbidden", "scan_source"]

FORBIDDEN = (
    "QComboBox", "QFontComboBox", "QMenu", "QMenuBar", "QCompleter", "QToolTip", "QWhatsThis",
    "QMessageBox", "QInputDialog", "QFileDialog", "QColorDialog", "QFontDialog", "QProgressDialog",
    "QErrorMessage", "QWizard", "QPrintDialog", "QPageSetupDialog",
)
_SKIP_DIRS = {"__pycache__", ".git", ".venv", "venv", "env", "build", "dist", "node_modules", ".mypy_cache"}


@dataclass(frozen=True)
class Finding:
    path: str        # file path (relative to the scanned folder)
    line: int
    name: str
    text: str        # content of that line (stripped)

    def __str__(self) -> str:
        return f"{self.path}:{self.line}  {self.name}  | {self.text}"


def _norm(p: str) -> str:
    return p.replace("\\", "/")


def _allowed(rel: str, name: str, allow: Sequence[str]) -> bool:
    r = _norm(rel)
    for a in allow:
        a = _norm(a)
        if ":" in a and not (len(a) > 1 and a[1] == ":" and a.count(":") == 1):
            f, nm = a.rsplit(":", 1)
            if nm == name and (r == f or r.endswith("/" + f)):
                return True
        elif a == name:
            return True
        elif a.endswith(".py") and (r == a or r.endswith("/" + a)):
            return True
    return False


def scan_source(source: str, path: str = "<string>", names: Sequence[str] = FORBIDDEN,
                allow: Sequence[str] = ()) -> List[Finding]:
    """Scan a piece of source text"""
    wanted = set(names)
    out: List[Finding] = []
    lines = source.splitlines()
    try:
        toks = list(tokenize.generate_tokens(io.StringIO(source).readline))
    except (tokenize.TokenError, IndentationError, SyntaxError):
        toks = []
    for tok in toks:
        if tok.type == tokenize.NAME and tok.string in wanted and not _allowed(path, tok.string, allow):
            ln = tok.start[0]
            out.append(Finding(path, ln, tok.string, lines[ln - 1].strip() if 0 < ln <= len(lines) else ""))
    return out


def scan_forbidden(folder: str, allow: Iterable[str] = (), names: Sequence[str] = FORBIDDEN,
                   exclude_dirs: Optional[Iterable[str]] = None) -> List[Finding]:
    """
    Scan all .py files under folder (skipping __pycache__, venv, build and the like) and return the forbidden
    widgets found. folder may also be a single .py file. Files are read as UTF-8 only (unreadable ones are skipped).
    """
    allow = list(allow)
    skip = set(_SKIP_DIRS) | set(exclude_dirs or ())
    files: List[str] = []
    if os.path.isfile(folder):
        files = [folder]
        base = os.path.dirname(folder)
    else:
        base = folder
        for root, dirs, fnames in os.walk(folder):
            dirs[:] = sorted(d for d in dirs if d not in skip)
            files += [os.path.join(root, f) for f in sorted(fnames) if f.endswith(".py")]
    out: List[Finding] = []
    for fp in files:
        try:
            with open(fp, "r", encoding="utf-8") as fh:
                src = fh.read()
        except (OSError, UnicodeDecodeError):
            continue
        rel = os.path.relpath(fp, base)
        out += scan_source(src, rel, names, allow)
    return out
