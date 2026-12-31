# SPDX-License-Identifier: GPL-3.0-or-later
"""Manifest: cross-checked against an independent algorithm, various lengths, any changed bit is rejected, and
comparing two versions."""
import os
import random
import unittest

from helpers import *                                       # noqa: F401,F403
from helpers import C, M, MB, Case, blake3, i18n, manifest_of, rnd, run_tests, write
from engine.sync import SyncJob


class T(Case):
    NAME = "manifest"

    def test_lengths_against_simple_algorithm(self):
        for size in (1, 4095, 4097, 32 * MB - 1, 32 * MB, 32 * MB + 1, 64 * MB - 1, 64 * MB, 64 * MB + 1, 128 * MB + 7,
                     160 * MB + 4096):
            data = rnd(size, size)
            write(self.p("c"), data)
            j = self.done(SyncJob(self.p("c"), [], self.p("清單"), part_size=64 * MB))
            m, want = M.load(j.manifest_path), manifest_of(data, 64 * MB)
            self.assertTrue(m.same_content(want), size)
            self.assertEqual(sum(m.block_len(i) for i in range(m.nblocks)), size)
            self.assertEqual([i for p in range(m.nparts) for i in m.part_blocks(p)], list(range(m.nblocks)))
            self.assertTrue(all(m.part_of(i) == p for p in range(m.nparts) for i in m.part_blocks(p)))

    def refused(self, key, data):
        with self.assertRaises(C.CopyError) as e:
            M.parse(data)
        self.assertEqual(e.exception.key, key)

    def test_every_bit_flip_rejected(self):
        data = manifest_of(rnd(70 * MB, 3), 64 * MB).to_bytes()
        M.parse(data)
        r = random.Random(1)
        tail = len(data) - 200                              # every bit of the checksum line; sample the rest
        spots = [(i, b) for i in range(tail, len(data)) for b in range(8)]
        spots += [(r.randrange(tail), r.randrange(8)) for _ in range(6000)]
        for i, b in spots:
            bad = bytearray(data)
            bad[i] ^= 1 << b
            with self.assertRaises(C.CopyError, msg="offset %d bit %d" % (i, b)):
                M.parse(bytes(bad))
        for bad in (data[:-1], data + b"\n", data[:-100], b"", b"abc", data.replace(b"\n", b"\r\n")):
            with self.assertRaises(C.CopyError):
                M.parse(bad)

    def test_inconsistent_numbers_rejected(self):
        """Reject it too when the checksum is right but the block or part counts do not fit the size."""
        m = manifest_of(rnd(70 * MB, 3), 64 * MB)
        m.size += 40 * MB
        self.refused("manifest.bad_counts", m.to_bytes())
        m = manifest_of(rnd(70 * MB, 3), 64 * MB)
        m.blocks.append(b"\0" * 32)
        self.refused("manifest.bad_counts", m.to_bytes())

    def test_no_name_or_path_inside(self):
        text = manifest_of(rnd(1000, 1), 64 * MB).to_bytes().decode()
        self.assertNotIn(self.d, text)
        self.assertNotIn("\r", text)
        self.assertTrue(text.startswith("COPYMEND-MANIFEST 1\n#"))
        self.assertTrue(text.isascii(), "a manifest must read the same for everyone")
        self.assertIn("\ntype: file\n", text)

    def signed(self, change):
        """A manifest with some bytes changed and a correct checksum."""
        body = change(manifest_of(rnd(70 * MB, 3), 64 * MB).to_bytes().rsplit(b"manifest_blake3: ", 1)[0])
        return body + b"manifest_blake3: " + blake3(body).hexdigest().encode() + b"\n"

    def test_newer_formats_are_refused_clearly(self):
        self.assertEqual(M.parse(self.signed(lambda d: d)).nparts, 2)
        head, kind = b"COPYMEND-MANIFEST 1\n", b"type: file\n"
        for change in (lambda d: d.replace(head, b"COPYMEND-MANIFEST 2\n"), lambda d: d.replace(head, b"COPYMEND-MANIFEST 12\n"),
                       lambda d: d.replace(kind, b"type: folder\n"),
                       lambda d: d.replace(kind, b"type: folder\n").replace(b"[blocks]", b"[files]")):
            self.refused("manifest.newer", self.signed(change))
        # a later format may keep its checksum elsewhere: the first line alone is enough
        self.refused("manifest.newer", b"COPYMEND-MANIFEST 2\nanything at all\n")
        for change, key in ((lambda d: d.replace(head, b"COPYMEND-MANIFEST 01\n"), "manifest.bad_start"),
                            (lambda d: d.replace(head, b"COPYMEND-MANIFEST x\n"), "manifest.bad_start"),
                            (lambda d: d.replace(head, b"OTHERAPP-MANIFEST 1\n"), "manifest.not_one"),
                            (lambda d: d.replace(kind, b""), "manifest.malformed")):
            self.refused(key, self.signed(change))
        # without a correct checksum, a changed type line means damage, not a newer version
        self.refused("manifest.checksum", manifest_of(rnd(1000, 1), 64 * MB).to_bytes().replace(kind, b"type: fila\n"))

    def test_menu_label(self):
        self.says(M.file_label("x\\CopyMend_manifest_0123abcd_20260805.txt"), "manifest.menu_item", version="0123abcd",
                  date="2026-08-05")
        self.says(M.file_label("CopyMend_manifest_0123abcd_20260805_2.txt"), "manifest.menu_item", date="2026-08-05 (2)")
        self.assertEqual(M.file_label("x\\renamed.txt"), "renamed.txt")

    def test_large_manifest_size(self):
        """A 6 TB manifest with about 179,000 lines can be written and read."""
        n = 6 * 10 ** 12
        blocks = [os.urandom(32)] * ((n + C.BLOCK - 1) // C.BLOCK)
        ps = M.PART_DEFAULT
        parts = [(i, min(ps, n - i), "a" * 64, "b" * 32) for i in range(0, n, ps)]
        data = M.Manifest(n, ps, "c" * 64, "d" * 32, parts, blocks).to_bytes()
        m = M.parse(data)
        self.assertEqual((m.nparts, m.nblocks), (295, 178814))

    def test_compare(self):
        a = bytearray(rnd(200 * MB, 7))
        old = manifest_of(bytes(a), 64 * MB)
        a[0] ^= 1
        a[130 * MB] ^= 1
        a[-1] ^= 1
        self.assertEqual(M.compare(old, manifest_of(bytes(a), 64 * MB)), [1, 3, 4])
        self.assertEqual(M.compare(old, old), [])
        for other, key in ((manifest_of(bytes(a), 96 * MB), "manifest.compare_piece_size"),
                           (manifest_of(bytes(a[:-1]), 64 * MB), "manifest.compare_size")):
            with self.assertRaises(C.CopyError) as e:
                M.compare(old, other)
            self.assertEqual(e.exception.key, key)

    def test_ranges(self):
        for text in ("1-3、7, 5 ~ 6", "1\uff0d3\uff0c7\uff0c5\u301c6", "\uff11\u20133; 7; 5\uff5e6", "1\u20143\uff1b5\u22126 7"):
            self.assertEqual(C.parse_ranges(text, 9), [1, 2, 3, 5, 6, 7], text)
        self.assertEqual(C.parse_ranges("", 3), [1, 2, 3])
        self.assertEqual(C.ranges_text([1, 2, 3, 7]).nums, (1, 2, 3, 7))
        self.says(C.ranges_text(range(1, 30, 2), limit=4), "range.more", count=11)
        for code, want in (("en", "001\u2013003, 007"), ("zh-TW", "001～003、007")):
            table = i18n.load(code)
            self.assertEqual(table["range.separator"].join((table["range.span"].format(first="001", last="003"), "007")), want)
        for bad in ("0", "4-2", "10", "a", "1-"):
            with self.assertRaises(C.CopyError, msg=bad):
                C.parse_ranges(bad, 9)


assert unittest
if __name__ == "__main__":
    run_tests()
