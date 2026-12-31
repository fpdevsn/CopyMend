# SPDX-License-Identifier: GPL-3.0-or-later
"""Recovery kit: put the program, source code, manifests, instructions and recovery script next to every copy.

WinRAR and UnRAR are not in the kit: they are the user's own software, and the guide says where to get them.
"""
import hashlib
import io
import os
import re
import sys
import zipfile

import i18n
from i18n import join, tr
from jobkit import atomic

from . import common as C
from . import paths
from .common import NAME, VERSION, CopyError, Job
from .split import MD5_LINE

FOLDER = "CopyMend_Recovery_Kit"
SOURCE_ZIP = "%s_%s_source.zip" % (NAME, VERSION)
PROGRAM = "%s_%s" % (NAME, VERSION)            # the folder at the top of the program zip
EXE_NAME = PROGRAM + ".exe"
INTERNAL = "_internal"                          # PyInstaller's folder next to the exe; the exe cannot start without it
PROGRAM_ZIP = PROGRAM + "_win64.zip"
SCRIPT = "recover.py"
GUIDE = "RESTORE_GUIDE.txt"

# What goes into the source zip is listed, not guessed: a working folder may also hold somebody's manifests or records
_SOURCE_DIRS = ("engine", "ui", "qtkit", "jobkit", "i18n", "tests", "tools", "docs", "licenses", ".github")
_SOURCE_EXT = (".py", ".txt", ".md", ".json", ".yml", ".png")
_SOURCE_ROOT = ("LICENSE", ".gitignore", ".gitattributes", "main.py", "build.py", "recover.py", "requirements.txt",
                "requirements-build.txt", "CHANGELOG.md", "CONTRIBUTING.md", "SECURITY.md", "THIRD_PARTY_NOTICES.md")
_README = re.compile(r"README(\.[A-Za-z-]+)?\.md")
_SKIP_DIRS = {"__pycache__", "test_tmp"}
_GUIDE_PARTS = ("title", "intro", "need", "method_program", "method_tools", "method_script", "cloud", "files")

def guide_text():
    """RESTORE_GUIDE.txt: English first, so that anybody can read it, then the language the program is set to."""
    codes = [i18n.BASE] + ([i18n.language()] if i18n.language() != i18n.BASE else [])
    return ("\n\n\n" + "=" * 78 + "\n\n\n").join(
        "\n\n".join(i18n.tr_in(code, "guide." + x, program=PROGRAM_ZIP, exe=EXE_NAME, zip=SOURCE_ZIP, script=SCRIPT) for x in _GUIDE_PARTS)
        for code in codes) + "\n"


def md5_covers(new, old):
    """Whether the new .md5 contains every entry of the old one with the same values. If any line of the old file cannot
    be understood, treat it as not contained, so it must not be overwritten."""
    def items(data):
        rows = [MD5_LINE.fullmatch(x) for x in data.decode("utf-8-sig", "replace").splitlines() if x.strip()]
        return {(m.group(2), m.group(1).lower()) for m in rows if m}, all(rows)
    before, clean = items(old)
    return clean and before <= items(new)[0]


def source_files():
    """The files that make up the source code, as paths relative to the program folder."""
    out = [n for n in sorted(os.listdir(paths.ROOT))
           if os.path.isfile(os.path.join(paths.ROOT, n)) and (n in _SOURCE_ROOT or _README.fullmatch(n))]
    for d in _SOURCE_DIRS:
        for base, dirs, names in os.walk(os.path.join(paths.ROOT, d)):
            dirs[:] = sorted(x for x in dirs if x not in _SKIP_DIRS)
            out += [os.path.relpath(os.path.join(base, n), paths.ROOT) for n in sorted(names) if n.lower().endswith(_SOURCE_EXT)]
    return out


def build_source_zip():
    """Pack the current source code into a zip (bytes). Used by the packaging script and in a development environment;
    the exe ships a ready-made one."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for n in source_files():
            z.write(os.path.join(paths.ROOT, n), os.path.join("%s_%s" % (NAME, VERSION), n))
    return buf.getvalue()


def source_zip():
    p = paths.resource(SOURCE_ZIP)
    if os.path.isfile(p):
        with open(p, "rb") as f:
            return f.read()
    return build_source_zip()


def program_files(exe, internal):
    """{name in the zip: file} of the packaged program: the exe and everything in _internal. Whatever else lies next to the
    exe (settings, manifests, logs) belongs to the user and is never included."""
    def fail(e):
        raise e                                             # os.walk would silently skip a folder it cannot read
    out = {"%s/%s" % (PROGRAM, EXE_NAME): exe}
    for base, _, names in os.walk(internal, onerror=fail):
        for n in names:
            p = os.path.join(base, n)
            out["/".join([PROGRAM, INTERNAL] + os.path.relpath(p, internal).split(os.sep))] = p
    return out


def zip_program(exe, internal, step=lambda: None):
    """The packaged program as a zip (bytes). build.py makes the release with it and the recovery kit its own copy, so order
    and times are fixed: the same files always give the same bytes, and the kit can be compared with the release.

    step is called before each file; it may raise to stop.
    """
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, p in sorted(program_files(exe, internal).items()):
            step()
            info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.compress_type, info.create_system = zipfile.ZIP_DEFLATED, 0
            with open(p, "rb") as f:
                z.writestr(info, f.read())
    return buf.getvalue()


class RescueJob(Job):
    """folders: the folders to put the recovery kit in (the kit is the FOLDER subfolder of each). Only its own files are
    added or updated; other manifests are kept."""
    KIND = "kit"

    def __init__(self, folders, manifest_paths, md5_paths):
        super().__init__()
        self.folders = list(folders)
        self.manifest_paths, self.md5_paths = list(manifest_paths), list(md5_paths)
        self.rows = []

    def _read(self, p):
        with open(p, "rb") as f:
            return f.read()

    def _work(self):
        if not self.folders:
            raise CopyError("kit.no_places")
        if not self.manifest_paths:
            raise CopyError("kit.no_manifest")
        files = {GUIDE: guide_text().replace("\n", "\r\n").encode("utf-8-sig"), SCRIPT: self._read(paths.resource(SCRIPT)),
                 SOURCE_ZIP: source_zip()}
        if paths.FROZEN:
            files[PROGRAM_ZIP] = zip_program(sys.executable, paths.resource(), self.check_cancel)
        else:
            self.say(tr("kit.no_exe"))
        for p in self.manifest_paths + self.md5_paths:
            files[os.path.basename(p)] = self._read(p)
        self.begin("making_kit", len(self.folders) * sum(map(len, files.values())))
        good = 0
        for folder in self.folders:
            tag = C.drive_tag(folder)
            try:
                if not os.path.isdir(folder):
                    raise CopyError("kit.folder_missing")
                for name, data in files.items():
                    self.check_cancel()
                    self._put(os.path.join(folder, FOLDER, name), data)
                    self.done += len(data)
                self.rows.append((tag, tr("state.done"), "ok"))
                good += 1
            except C.ERRORS as e:
                self.check_cancel()
                self.rows.append((tag, tr("kit.place_failed", error=C.error_text(e)), "bad"))
        self._success = good == len(self.folders)
        self.conclude(tr("kit.done", count=good) if self._success else
                      join([tr("kit.n_failed", count=len(self.folders) - good), tr("kit.n_done", count=good)]),
                      "ok" if self._success else "bad")

    def _put(self, path, data):
        """Write, then read back and compare. Identical content is not rewritten; a manifest with the same name but
        different content is saved under another name, not overwritten.

        The same for .md5: it is updated in place only if the new one contains every entry of the old one with the same
        values; otherwise it gets another name and the old one is kept.
        """
        stem, ext = os.path.splitext(path)
        k = 1
        while os.path.exists(path):
            old = self._read(path)
            if old == data:
                return
            if ext.lower() == ".md5":
                if md5_covers(data, old):
                    break
            elif not os.path.basename(path).startswith(paths.MANIFEST_PREFIX):
                break
            k += 1
            path = "%s_%d%s" % (stem, k, ext)
        atomic.write_bytes(path, data)
        if hashlib.sha256(self._read(path)).digest() != hashlib.sha256(data).digest():
            raise CopyError("kit.read_back_differs")

    def _report_body(self):
        return [tr("report.row", name=a, text=b) for a, b, _ in self.rows]
