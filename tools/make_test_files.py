# SPDX-License-Identifier: GPL-3.0-or-later
"""Create fake files for a trial run, without touching any real data.

Usage: py -3 tools\make_test_files.py SOURCE_FOLDER TARGET_FOLDER1 [TARGET_FOLDER2 ...] [--gb 10]
Identical random files are written first, then the source's header, end and about 5 MB in the middle are changed,
to imitate a large file of which only small parts changed.
Stops if a file of the same name already exists; nothing is overwritten.
"""
import argparse
import os
import sys

MiB = 1024 * 1024


def main():
    a = argparse.ArgumentParser(description="Create fake files for trying out CopyMend.")
    a.add_argument("folders", nargs="+", help="source folder, then one or more target folders")
    a.add_argument("--gb", type=float, default=10, help="size of each file in GiB (default 10)")
    o = a.parse_args()
    if len(o.folders) < 2:
        sys.exit("Give one source folder and at least one target folder.")
    size = int(o.gb * 1024) * MiB
    paths = [os.path.join(d, "CopyMend_test_%s.bin" % ("source" if i == 0 else "target%d" % i)) for i, d in enumerate(o.folders)]
    for p in paths:
        if os.path.exists(p):
            sys.exit("This test file already exists; delete it first: " + p)
    files = [open(p, "xb") for p in paths]
    for i in range(size // MiB):
        block = os.urandom(MiB)
        for f in files:
            f.write(block)
        if i % 512 == 0:
            print("\r%d / %d MB" % (i, size // MiB), end="", flush=True)
    for f in files:
        f.close()
    with open(paths[0], "r+b") as f:
        for pos, n in ((0, 65536), (size // 2 + 12345, 5 * MiB), (size - 131072, 65536)):
            f.seek(pos)
            f.write(os.urandom(n))
    print("\rDone. Each target should differ from the source by about 7 to 9 MB:")
    print("\n".join(paths))


if __name__ == "__main__":
    main()
