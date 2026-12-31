# SPDX-License-Identifier: GPL-3.0-or-later
"""Check the tag of a release and write its notes: the section of this version in CHANGELOG.md, and nothing else.

Usage: python tools/release_notes.py TAG OUTPUT_FILE
A tag always has three numbers, such as v1.0.0. Exit code 1 if it is not the version of the program, or if CHANGELOG.md has
no section for this version.
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from engine.common import VERSION                           # noqa: E402


def number(version):
    """V1.0 -> 1.0.0"""
    return ".".join((version.strip("Vv").split(".") + ["0", "0"])[:3])


def notes(text, wanted):
    """The text below the heading of one version, up to the next version. None if there is none."""
    m = re.search(r"^## \[%s\][^\n]*\n(.*?)(?=^## \[|\Z)" % re.escape(wanted), text, re.M | re.S)
    return m[1].strip() + "\n" if m and m[1].strip() else None


def main(tag, out):
    wanted = number(VERSION)
    if tag != "v" + wanted:
        print("The tag is %s, but the version of the program is %s. The tag must be v%s." % (tag, VERSION, wanted))
        return 1
    with open(os.path.join(ROOT, "CHANGELOG.md"), encoding="utf-8") as f:
        text = notes(f.read(), wanted)
    if text is None:
        print("CHANGELOG.md has no section for %s." % wanted)
        return 1
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)
    print("Notes for v%s: %d lines" % (wanted, text.count("\n")))
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    sys.exit(main(*sys.argv[1:]))
