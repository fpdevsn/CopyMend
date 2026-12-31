# SPDX-License-Identifier: GPL-3.0-or-later
"""Manifest file: records the hash of every block of the file. The format is directly readable plain text, explained at
the top of the file."""
import datetime
import hashlib
import os
import re
import time

from blake3 import blake3

from i18n import plain, tr
from jobkit import atomic

from .common import BLOCK, GiB, CopyError, Worker, commas, error_text
from .paths import MANIFEST_PREFIX

FORMAT = "COPYMEND-MANIFEST"
MAGIC = FORMAT + " 1"
TYPE = "file"                           # the only kind this version understands; "folder" is planned
PART_DEFAULT = 19 * GiB
MAX_PARTS = 999

# English only: the file must read the same for everyone, whatever language it was made in
HELP = """\
# === What this file is ===
# A checksum list ("manifest") of one large file, made by CopyMend. It holds sizes and hashes only: no content,
# no file name and no path. You do not need CopyMend to use it; everything is explained here.
#
# The large file is seen in two sizes:
#   piece (part)  one file in the cloud, numbered from 001. part_size bytes each; the last one may be shorter.
#   block         used to locate damage, numbered from 000000. block_size bytes each; the last one may be shorter.
# Fields:
#   type          what the manifest describes; "file" is one large file
#   created       when the manifest was made (UTC)
#   size          size of the large file in bytes
#   block_size    size of a block; part_size is always a multiple of it
#   blake3, md5   hashes of the whole file, in hexadecimal
#   [parts]       one line each: number offset length BLAKE3 MD5
#                 (hashes of the original bytes of that piece, not of a .rar file)
#   [blocks]      one line each: number BLAKE3
#   manifest_blake3   BLAKE3 of every byte before that line; shows whether the manifest itself is damaged
#
# === How to restore the file without CopyMend ===
#   1. If the cloud files end in .rar: each one is a complete, separate archive. Extract all of them into one folder
#      with WinRAR or 7-Zip (the password is needed). This gives data.001, data.002, data.003 ...
#      If the cloud files end in .001, .002 ...: there is nothing to extract.
#   2. Join them in order. In the 7-Zip File Manager, select the .001 file and choose "Combine files" from the "File" menu.
#      (Do not extract the .001 file: 7-Zip may extract what is inside a ZIP, ISO or virtual disk instead of joining it.)
#      Or use the command line:
#        Windows:       copy /b data.001+data.002+data.003 output_file
#        macOS, Linux:  cat data.[0-9][0-9][0-9] > output_file
#   3. Check the result: "certutil -hashfile output_file MD5" must show the md5 value below.
#      A single piece can be checked against its MD5 in [parts].
"""

_NAME = re.compile(re.escape(MANIFEST_PREFIX) + r"([0-9a-f]{8})_(\d{4})(\d\d)(\d\d)(?:_(\d+))?\.txt", re.I)
_LAST = re.compile(rb"manifest_blake3: ([0-9a-f]{64})\n\Z")


def now_iso():
    """In UTC: a manifest is often stored in the cloud, and a local time would give away the time zone."""
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


class Manifest:
    """One manifest. parts: [(offset, length, BLAKE3, MD5)] (index 0 is part 001); blocks: [32-byte BLAKE3]."""

    def __init__(self, size, part_size, whole_b3, whole_md5, parts, blocks, created=None):
        self.size, self.block_size, self.part_size = size, BLOCK, part_size
        self.blake3, self.md5 = whole_b3, whole_md5
        self.parts, self.blocks = parts, blocks
        self.created = created or now_iso()

    # Basic information
    @property
    def version(self):
        """Version ID: the first 8 characters of the whole-file BLAKE3."""
        return self.blake3[:8]

    @property
    def nblocks(self):
        return len(self.blocks)

    @property
    def nparts(self):
        return len(self.parts)

    def block_len(self, i):
        return min(BLOCK, self.size - i * BLOCK)

    def part_of(self, i):
        """Which part block i belongs to (index, starting at 0)."""
        return i * BLOCK // self.part_size

    def part_blocks(self, p):
        """The blocks contained in part p."""
        off, n = self.parts[p][:2]
        return range(off // BLOCK, (off + n + BLOCK - 1) // BLOCK)

    def created_text(self):
        try:
            return datetime.datetime.fromisoformat(self.created).astimezone().strftime("%Y-%m-%d %H:%M")     # local time
        except (ValueError, OverflowError, OSError):
            return self.created

    # Save as text
    def to_bytes(self):
        out = [MAGIC, "\n", HELP,
               "type: %s\ncreated: %s\nsize: %d\nblock_size: %d\npart_size: %d\nblake3: %s\nmd5: %s\n[parts]\n"
               % (TYPE, self.created, self.size, self.block_size, self.part_size, self.blake3, self.md5)]
        out += ["%03d %d %d %s %s\n" % (i, off, n, b3, md5) for i, (off, n, b3, md5) in enumerate(self.parts, 1)]
        out.append("[blocks]\n")
        out += ["%06d %s\n" % (i, d.hex()) for i, d in enumerate(self.blocks)]
        out.append("[end]\n")
        body = "".join(out).encode("utf-8")
        return body + ("manifest_blake3: %s\n" % blake3(body).hexdigest()).encode("ascii")

    def save(self, folder):
        """Save into the folder and return the full path. An existing file with the same name and the same content
        (differing only in creation time still counts) is reused; otherwise another name is used, never overwriting."""
        base = "%s%s_%s" % (MANIFEST_PREFIX, self.version, time.strftime("%Y%m%d"))
        os.makedirs(folder, exist_ok=True)
        for k in range(1, 1000):
            path = os.path.join(folder, base + ("" if k == 1 else "_%d" % k) + ".txt")
            if os.path.exists(path):
                try:
                    old = load(path)
                except (CopyError, OSError):
                    continue
                if old.same_content(self):
                    return path
                continue
            atomic.write_bytes(path, self.to_bytes())
            return path
        raise CopyError("manifest.too_many_names")

    def same_content(self, other):
        return (self.size, self.part_size, self.blake3, self.md5, self.parts, self.blocks) == \
               (other.size, other.part_size, other.blake3, other.md5, other.parts, other.blocks)


def parse(data):
    """Read a manifest from bytes. Raises CopyError if even a single bit is wrong."""
    if not data.startswith(MAGIC.encode() + b"\n"):
        if re.match(FORMAT.encode() + rb" (?!0)\d+\r?\n", data):
            raise CopyError("manifest.newer")           # a later format may move anything, so nothing else is read
        if data.lstrip(b"\xef\xbb\xbf").startswith(FORMAT.encode()):
            raise CopyError("manifest.bad_start")
        raise CopyError("manifest.not_one")
    m = _LAST.search(data)
    if not m:
        raise CopyError("manifest.incomplete")
    if blake3(data[:m.start()]).hexdigest().encode() != m.group(1):
        raise CopyError("manifest.checksum")
    try:
        lines = [x for x in data[:m.start()].decode("utf-8").split("\n")[1:] if x and not x.startswith("#")]
        kind = next((x for x in lines if x.startswith("type: ")), "")
        if kind and kind != "type: " + TYPE:
            raise CopyError("manifest.newer")           # before the sections: another kind may not have the same ones
        ip, ib = lines.index("[parts]"), lines.index("[blocks]")
        if lines[-1] != "[end]":
            raise ValueError
        head = dict(x.split(": ", 1) for x in lines[:ip])
        if head["type"] != TYPE:
            raise CopyError("manifest.newer")
        size, block, part = int(head["size"]), int(head["block_size"]), int(head["part_size"])
        parts, blocks = [], []
        for k, x in enumerate(lines[ip + 1:ib], 1):
            no, off, n, b3, md5 = x.split(" ")
            if int(no) != k or len(b3) != 64 or len(md5) != 32:
                raise ValueError
            parts.append((int(off), int(n), b3, md5))
        for k, x in enumerate(lines[ib + 1:-1]):
            no, b3 = x.split(" ")
            if int(no) != k or len(b3) != 64:
                raise ValueError
            blocks.append(bytes.fromhex(b3))
        b3, md5, created = head["blake3"], head["md5"], head["created"]
        if len(b3) != 64 or len(md5) != 32:
            raise ValueError
    except (ValueError, KeyError, UnicodeDecodeError):
        raise CopyError("manifest.malformed") from None
    if block != BLOCK:
        raise CopyError("manifest.block_size", found=commas(block), supported=commas(BLOCK))
    if size <= 0 or part <= 0 or part % block:
        raise CopyError("manifest.bad_sizes")
    want = [(i * part, min(part, size - i * part)) for i in range((size + part - 1) // part)]
    if [p[:2] for p in parts] != want or len(blocks) != (size + block - 1) // block:
        raise CopyError("manifest.bad_counts")
    return Manifest(size, part, b3, md5, parts, blocks, created)


def load(path):
    """Read a manifest file."""
    try:
        if os.path.getsize(path) > 512 * 1024 * 1024:
            raise CopyError("manifest.not_one")
        with open(path, "rb") as f:
            return parse(f.read())
    except OSError as e:
        raise CopyError("manifest.unreadable", error=error_text(e)) from None


def file_label(path):
    """Menu entry for a manifest file, read from its name: version ID and date."""
    name = os.path.basename(path)
    m = _NAME.fullmatch(name)
    if not m:
        return plain(name)
    version, y, mo, d, n = m.groups()
    date = "-".join((y, mo, d)) + (" (%s)" % n if n else "")
    return tr("manifest.menu_item", version=version, date=date)


def check_part_size(size, part_size):
    """Whether the number of parts is within the limit; if not, say how large the part size must be at least."""
    if part_size <= 0 or part_size % BLOCK:
        raise CopyError("manifest.piece_size_multiple")
    if (size + part_size - 1) // part_size > MAX_PARTS:
        need = (size + MAX_PARTS * GiB - 1) // (MAX_PARTS * GiB)
        raise CopyError("manifest.too_many_pieces", pieces=(size + part_size - 1) // part_size, limit=MAX_PARTS, need=need)


def compare(old, new):
    """Numbers (starting at 1) of the parts that changed between two versions.
    Raises CopyError when they cannot be compared."""
    if old.size != new.size:
        raise CopyError("manifest.compare_size", old=commas(old.size), new=commas(new.size))
    if old.part_size != new.part_size:
        raise CopyError("manifest.compare_piece_size")
    return [i for i, (a, b) in enumerate(zip(old.parts, new.parts), 1) if a != b]


# ───────────────────────── Building a manifest (computed while reading the source) ─────────────────────────

class PartHashWorker(Worker):
    """A separate hash for each part. A part is a whole multiple of the block size, so each block lies entirely
    within one part."""

    def __init__(self, job, name, new, part_size):
        super().__init__(job, name)
        self.new, self.part_size = new, part_size
        self.h, self.digests = None, []

    def _close(self):
        if self.h:
            self.digests.append(self.h.hexdigest())
            self.h = None

    def process(self, b):
        if b.offset % self.part_size == 0:
            self._close()
            self.h = self.new()
        self.h.update(b.view[:b.length])

    def finish(self):
        self._close()
        return True


class BlockHashWorker(Worker):
    """BLAKE3 of each block."""

    def __init__(self, job):
        super().__init__(job, "block BLAKE3")
        self.digests = []

    def process(self, b):
        self.digests.append(blake3(b.view[:b.length]).digest())

    def finish(self):
        return True


class Builder:
    """A set of consumer threads that, having seen the whole file, can assemble the manifest."""

    def __init__(self, job, size, part_size):
        from .common import HashWorker
        check_part_size(size, part_size)
        self.size, self.part_size = size, part_size
        self.whole = HashWorker(job, "BLAKE3", blake3(max_threads=4))
        self.md5 = HashWorker(job, "MD5", hashlib.md5())
        self.part_b3 = PartHashWorker(job, "part BLAKE3", blake3, part_size)
        self.part_md5 = PartHashWorker(job, "part MD5", hashlib.md5, part_size)
        self.blocks = BlockHashWorker(job)
        self.workers = [self.whole, self.md5, self.part_b3, self.part_md5, self.blocks]

    def finished(self):
        return all(w.finished.is_set() for w in self.workers)

    def complete(self):
        return all(w.alive_ok and w.state == "done" and w.done_bytes == self.size for w in self.workers)

    def build(self):
        if not self.complete():
            raise CopyError("manifest.not_all_hashed")
        parts = [(i * self.part_size, min(self.part_size, self.size - i * self.part_size), b3, md5)
                 for i, (b3, md5) in enumerate(zip(self.part_b3.digests, self.part_md5.digests))]
        return Manifest(self.size, self.part_size, self.whole.digest, self.md5.digest, parts, self.blocks.digests)
