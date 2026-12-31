# SPDX-License-Identifier: GPL-3.0-or-later
"""Recovery kit: updating it never loses .md5 entries already there, the guide texts use a safe cat pattern, and
manifests with the old help text can still be read. Blocks are shrunk to 1 MiB."""
import io
import os
import sys
import unittest
import zipfile
from unittest import mock

import small                                                # noqa: F401  must come first
from helpers import *                                       # noqa: F401,F403
from helpers import C, M, Case, i18n, manifest_of, read, rnd, run_tests, write
from small import B
from engine import paths, rescue

MAN = manifest_of(rnd(6 * B, 51), 2 * B)


class Rescue(Case):
    NAME = "kit"

    def put(self, d, name, text):
        p = write(self.p("new", name), text)
        self.done(rescue.RescueJob([d], [MAN.save(self.p("清單"))], [p]))

    def test_md5_is_not_lost(self):
        self.folder("new")
        d = self.folder("硬碟")
        box = os.path.join(d, rescue.FOLDER)
        a, b, c = ("%s *x.%03d\n" % (k * 32, n) for k, n in (("a", 1), ("b", 2), ("c", 3)))
        names = lambda: sorted(n for n in os.listdir(box) if n.endswith(".md5"))
        self.put(d, "x.md5", (a + b).encode())
        self.put(d, "x.md5", (a + b + c).encode())           # contains all the old entries: update in place
        self.assertEqual(names(), ["x.md5"])
        self.assertEqual(read(os.path.join(box, "x.md5")), (a + b + c).encode())
        self.put(d, "x.md5", c.encode())                    # old entries missing: use a new name, keep the old file
        self.assertEqual(names(), ["x.md5", "x_2.md5"])
        self.assertEqual(read(os.path.join(box, "x.md5")), (a + b + c).encode())
        self.put(d, "x.md5", c.encode())                    # content already there: no extra copy
        self.assertEqual(names(), ["x.md5", "x_2.md5"])
        changed = a.replace("a", "d") + b + c               # different MD5 for the same file: must not overwrite either
        self.put(d, "x.md5", changed.encode())
        self.assertEqual(read(os.path.join(box, "x.md5")), (a + b + c).encode())
        self.assertEqual(names(), ["x.md5", "x_2.md5"])      # x_2 only had c; the new one contains it: update in place
        self.assertEqual(read(os.path.join(box, "x_2.md5")), changed.encode())
        write(os.path.join(box, "x.md5"), b"# my note\n" + a.encode())      # has content we cannot parse: must not overwrite
        write(os.path.join(box, "x_2.md5"), b"\xff\xfe")
        self.put(d, "x.md5", (a + b + c).encode())
        self.assertEqual(names(), ["x.md5", "x_2.md5", "x_3.md5"])
        self.assertEqual(read(os.path.join(box, "x.md5")), b"# my note\n" + a.encode())

    def test_cat_pattern(self):
        for code in i18n.CODES:
            table = i18n.load(code)
            guide = "\n".join(table["guide." + x] for x in rescue._GUIDE_PARTS)
            for text in (guide, M.HELP):
                self.assertNotIn("data.*", text)
                self.assertIn("cat data.[0-9][0-9][0-9]", text)

    def test_guide_starts_in_english(self):
        """English for whoever finds the drive, then the language of the interface."""
        parts = len(rescue._GUIDE_PARTS)
        try:
            i18n.use("en")
            self.assertEqual(rescue.guide_text().count("copy /b"), 1)
            english = rescue.guide_text()
            i18n.use("zh-TW")
            both = rescue.guide_text()
        finally:
            i18n.use("en")
        self.assertTrue(both.startswith(english.rstrip()))
        self.assertEqual(both.count("copy /b"), 2)
        self.assertIn(i18n.load("zh-TW")["guide.cloud"], both)
        self.assertEqual(parts, len([k for k in i18n.load("en") if k.startswith("guide.")]))
        self.assertNotIn("{", both)

    def test_source_zip_holds_only_public_files(self):
        """The zip lists what goes in; manifests, logs and test files that lie around must never be added."""
        inside = zipfile.ZipFile(io.BytesIO(rescue.build_source_zip())).namelist()
        top = "%s_%s/" % (C.NAME, C.VERSION)
        for want in ("engine/rar.py", "engine/winfile.py", "recover.py", "main.py", "qtkit/theme.py", "tests/helpers.py",
                     "i18n/locales/en.json", "i18n/locales/ru.json", "LICENSE", "README.md", "requirements.txt"):
            self.assertIn(top + want, inside)
        for n in inside:
            self.assertTrue(n.startswith(top) and not n.lower().endswith((".exe", ".pyc", ".zip", ".log")), n)
            self.assertFalse(any(x in n.split("/") for x in (paths.MANIFESTS, paths.LOGS, paths.SETTINGS, "test_tmp", "build")), n)

    def test_source_zip_takes_only_listed_files_of_the_main_folder(self):
        """A private note next to the program must not end up in the exe, and no file of the project may be forgotten."""
        here = {n for n in os.listdir(rescue.paths.ROOT) if os.path.isfile(os.path.join(rescue.paths.ROOT, n))}
        there = {n for n in rescue.source_files() if os.path.basename(n) == n}
        self.assertEqual({n for n in here - there if not n.endswith((".exe", ".spec", ".zip"))}, set())
        self.assertFalse(rescue._README.fullmatch("README private notes.md"))
        note = os.path.join(rescue.paths.ROOT, "private note.md")
        write(note, b"private")
        try:
            self.assertNotIn("private note.md", rescue.source_files())
        finally:
            os.remove(note)

    def program(self, name, exe):
        """A made-up packaged program that has been in use: settings, manifests and logs are next to the exe."""
        inside = {exe: b"MZ exe", "_internal/base_library.zip": b"PK library", "_internal/PySide6/Qt6Core.dll": b"MZ" + rnd(5000, 3),
                  "_internal/licenses/GPL-3.0.txt": b"licence\n" * 400, "_internal/recover.py": b"script",
                  "_internal/" + rescue.SOURCE_ZIP: b"PK source"}
        private = {"settings.json": b"{}", "manifests/CopyMend_manifest_12345678_20260101.txt": b"private",
                   "manifests/backup.md5": b"private", "logs/20260101_000000_sync.txt": b"private", "my notes.txt": b"private"}
        for n, d in {**inside, **private}.items():
            p = self.p(name, *n.split("/"))
            os.makedirs(os.path.dirname(p), exist_ok=True)
            write(p, d)
        return {"%s/%s" % (rescue.PROGRAM, n if n != exe else rescue.EXE_NAME): d for n, d in inside.items()}

    def test_program_zip_holds_only_the_program(self):
        want = self.program("used", rescue.EXE_NAME)
        z = zipfile.ZipFile(io.BytesIO(rescue.zip_program(self.p("used", rescue.EXE_NAME), self.p("used", "_internal"))))
        self.assertEqual(z.namelist(), sorted(want))
        self.assertEqual({n: z.read(n) for n in z.namelist()}, want)

    def test_program_zip_is_always_the_same(self):
        """Other file times, another folder and another name of the exe: the same bytes, so it equals the release."""
        self.program("one", rescue.EXE_NAME)
        self.program("two", "renamed.exe")
        for base, _, names in os.walk(self.p("two")):
            for n in names:
                os.utime(os.path.join(base, n), (1.5e9, 1.5e9))
        a, b = (rescue.zip_program(self.p(d, e), self.p(d, "_internal")) for d, e in (("one", rescue.EXE_NAME), ("two", "renamed.exe")))
        self.assertTrue(a == b)

    def test_program_without_its_folder_is_refused(self):
        """An exe alone cannot start, so a zip with only the exe must never be made."""
        write(os.path.join(self.folder("alone"), "x.exe"), b"MZ")
        with self.assertRaises(OSError):
            rescue.zip_program(self.p("alone", "x.exe"), self.p("alone", "_internal"))

    def test_kit_of_the_packaged_program(self):
        """The kit gets the zip instead of the exe, and nothing private from next to the exe."""
        want = self.program("app", rescue.EXE_NAME)
        exe, internal, d = self.p("app", rescue.EXE_NAME), self.p("app", "_internal"), self.folder("drive")
        with mock.patch.object(paths, "FROZEN", True), mock.patch.object(sys, "executable", exe), \
                mock.patch.object(sys, "_MEIPASS", internal, create=True):
            self.done(rescue.RescueJob([d], [MAN.save(self.p("saved"))], []))
        box = os.path.join(d, rescue.FOLDER)
        names = os.listdir(box)
        self.assertEqual([n for n in names if n.endswith(".exe")], [])
        self.assertEqual(sorted(n for n in names if not n.startswith(paths.MANIFEST_PREFIX)),
                         sorted([rescue.GUIDE, rescue.SCRIPT, rescue.SOURCE_ZIP, rescue.PROGRAM_ZIP]))
        data = read(os.path.join(box, rescue.PROGRAM_ZIP))
        self.assertTrue(data == rescue.zip_program(exe, internal))
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            self.assertEqual({n: z.read(n) for n in z.namelist()}, want)

    def test_other_help_text_still_readable(self):
        """The explanations at the top may change between versions; the format stays readable."""
        orig, M.HELP = M.HELP, "# some other explanation\n# cat data.* > file\n"
        try:
            old = MAN.to_bytes()
        finally:
            M.HELP = orig
        self.assertTrue(M.parse(old).same_content(MAN))


assert unittest
if __name__ == "__main__":
    run_tests()
