# SPDX-License-Identifier: GPL-3.0-or-later
"""Release: the tag must be the version of the program, and the notes contain only this version."""
import os
import shutil
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tools"), os.path.dirname(os.path.abspath(__file__))]
import limits                                               # noqa: E402
import release_notes as RN                                  # noqa: E402
from engine.common import VERSION                           # noqa: E402

TEXT = """# Changelog

Intro.

## [1.10.0] - 2027-01-01

Newer.

## [1.1.0] - 2026-06-01

First line.

### Added

- Something.

## [1.0.0] - 2026-01-01

Older.
"""


class Release(unittest.TestCase):
    def setUp(self):
        self.d = os.path.join(ROOT, "test_tmp", "release")
        shutil.rmtree(self.d, ignore_errors=True)
        os.makedirs(self.d)
        self.addCleanup(shutil.rmtree, self.d, True)

    def test_only_this_version(self):
        self.assertEqual(RN.notes(TEXT, "1.1.0"), "First line.\n\n### Added\n\n- Something.\n")
        self.assertEqual(RN.notes(TEXT, "1.0.0"), "Older.\n")
        self.assertIsNone(RN.notes(TEXT, "2.0.0"))
        self.assertIsNone(RN.notes("## [1.0.0] - x\n\n## [0.9.0]\n\nOld.\n", "1.0.0"))

    def test_tag(self):
        out = os.path.join(self.d, "notes.md")
        for tag in ("v1.0", "1.0.0", "V1.0.0", "v9.9.9", "v1.0.0-rc1", ""):
            self.assertEqual(RN.main(tag, out), 1, tag)
            self.assertFalse(os.path.exists(out))
        self.assertEqual(RN.main("v" + RN.number(VERSION), out), 0)
        with open(out, encoding="utf-8") as f:
            text = f.read()
        self.assertIn("### Added", text)
        self.assertNotIn("## [", text)

    def test_numbers(self):
        for version, want in (("V1.0", "1.0.0"), ("V1.2.3", "1.2.3"), ("V2", "2.0.0")):
            self.assertEqual(RN.number(version), want)


if __name__ == "__main__":
    limits.main()
