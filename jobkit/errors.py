# SPDX-License-Identifier: GPL-3.0-or-later
"""
jobkit error types.

Error messages (`str(e)`) contain none of the user's content; the path is in the `path` attribute, and the caller
decides whether to show it.
"""
from __future__ import annotations


class JobkitError(Exception):
    """Base class of all ordinary jobkit errors."""


class FileBusyError(JobkitError):
    """Atomic save: the target stayed locked by another program (antivirus, indexing service, open by the user)
    and could not be replaced within the retry limit.

    The original file was not touched; the temp file has been deleted.
    Attributes: `path` (target file), `attempts` (total number of attempts).
    """

    def __init__(self, path: str, attempts: int):
        super().__init__(f"File locked by another program; could not be replaced after {attempts} attempts")
        self.path = path
        self.attempts = attempts
