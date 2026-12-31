# SPDX-License-Identifier: GPL-3.0-or-later
"""Where the program keeps its own files: settings, manifests and records always sit next to the exe;
nothing is written to the registry or the user profile folder."""
import os
import sys
import time

from jobkit import atomic

from i18n import tr

from . import common as C
from .common import CopyError

FROZEN = bool(getattr(sys, "frozen", False))
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def app_dir():
    return os.path.dirname(os.path.abspath(sys.executable)) if FROZEN else ROOT


def resource(*names):
    """A file shipped with the program (in the _internal folder next to the exe once packaged)."""
    return os.path.join(getattr(sys, "_MEIPASS", ROOT) if FROZEN else ROOT, *names)


def writable(folder):
    p = os.path.join(folder, "_copymend_write_test_%d.tmp" % os.getpid())
    try:
        with open(p, "xb"):
            pass
        os.remove(p)
        return True
    except OSError:
        return False


MANIFESTS, LOGS, SETTINGS = "manifests", "logs", "settings.json"
MANIFEST_PREFIX = "CopyMend_manifest_"


class Store:
    """Storage location for settings, manifests and records. If the exe's folder is not writable, base is None and
    the UI asks the user to choose a folder."""
    # Only these are saved; no path lists, file names or passwords
    SAVED = ("lang", "rar", "part_gib", "recovery", "max_change_gib", "geometry")

    def __init__(self, base=None):
        folder = base or app_dir()
        self.base = folder if writable(folder) else None
        self.settings = {}
        if self.base:
            self._load()

    def _load(self):
        try:
            d = atomic.read_json(os.path.join(self.base, SETTINGS))
            self.settings = {k: d[k] for k in self.SAVED if k in d} if isinstance(d, dict) else {}
        except (OSError, ValueError):
            self.settings = {}

    def set_base(self, folder):
        if not writable(folder):
            raise CopyError("store.not_writable")
        self.base = folder

    def set(self, key, value):
        assert key in self.SAVED
        if self.settings.get(key) == value:
            return
        self.settings[key] = value
        if self.base:
            try:
                atomic.write_json(os.path.join(self.base, SETTINGS), self.settings)
            except C.ERRORS:
                pass

    @property
    def manifest_dir(self):
        return os.path.join(self.base, MANIFESTS) if self.base else None

    def manifests(self):
        """Manifest files in the manifest folder, newest first."""
        d = self.manifest_dir
        try:
            names = [n for n in os.listdir(d) if n.startswith(MANIFEST_PREFIX) and n.lower().endswith(".txt")]
        except (OSError, TypeError):
            return []
        return sorted((os.path.join(d, n) for n in names), key=os.path.getmtime, reverse=True)

    def write_record(self, job):
        """Save one record. Returns an error description, or an empty string on success."""
        if not self.base:
            return tr("store.log_nowhere")
        try:
            atomic.write_bytes(os.path.join(self.base, LOGS, time.strftime("%Y%m%d_%H%M%S_") + job.KIND + ".txt"),
                               job.report().encode("utf-8-sig"))
            return ""
        except C.ERRORS as e:
            return tr("store.log_failed", error=C.error_text(e))
