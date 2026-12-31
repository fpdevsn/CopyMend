#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""CopyMend recovery script: merges piece files back into the original large file when the CopyMend program is not available.

Uses only what is built into Python, and runs on Windows, macOS and Linux (Python 3.6 or later).

Usage (either way):
    python recover.py
        Enter the items one by one as prompted.
    python recover.py MANIFEST PIECE_FOLDER OUTPUT_FILE
        Give them directly.

What it does:
  1. Reads the manifest to learn how big the file is, where each part goes and each part's MD5.
  2. Looks for piece files in the folder. It recognises both kinds:
       name.001.rar   encrypted RAR, each one independent. Extracted with unrar or 7z; you enter the password at run time.
       name.001       raw content, split directly.
  3. Checks each part's MD5, writes it to its place in "<output file>.partial", then reads it back from disk to confirm.
  4. When everything has arrived, reads the whole file again to check its MD5, and renames it only if it matches.

It can be done in batches: put in some of the piece files and run once, delete only the files it reports as safe to delete,
then put in the next batch and run again.
Parts that are already correct are skipped automatically. Piece files are only read, never modified.
"""
import getpass
import hashlib
import os
import re
import shutil
import subprocess
import sys

CHUNK = 8 * 1024 * 1024


class Problem(Exception):
    """A problem to tell the user about."""


# ───────────────────────── Reading the manifest ─────────────────────────

def read_manifest(path):
    """Returns (file size, whole-file MD5, [(offset, length, MD5), ...]).

    The manifest is plain text: lines starting with "#" are comments; under [parts] each line is
    "number offset length BLAKE3 MD5".
    Python has no built-in BLAKE3, so only MD5 is used here; whether the manifest itself is broken is judged by whether
    the numbers, offsets and lengths are continuous.
    """
    with open(path, "rb") as f:
        lines = f.read().decode("utf-8-sig").splitlines()
    first = re.match(r"^COPYMEND-MANIFEST (\d+)$", lines[0]) if lines else None
    if not first:
        raise Problem("This is not a CopyMend manifest.")
    newer = "This manifest was made by a newer version of CopyMend. Use the recover.py that came with that version."
    if first.group(1) != "1":
        raise Problem(newer)
    head, parts, section = {}, [], ""
    for line in lines[1:]:
        if not line or line.startswith("#"):
            continue
        if line.startswith("["):
            section = line
        elif section == "" and ": " in line:
            k, v = line.split(": ", 1)
            head[k] = v
            if k == "type" and v != "file":
                raise Problem(newer)
        elif section == "[parts]":
            no, off, length, _blake3, md5 = line.split(" ")
            if int(no) != len(parts) + 1 or not re.match(r"^[0-9a-f]{32}$", md5):
                raise Problem("The [parts] section of the manifest is wrong. The manifest may be damaged.")
            parts.append((int(off), int(length), md5))
    if "type" not in head or not head.get("size", "").isdigit() or "md5" not in head:
        raise Problem("The manifest is incomplete. It may be damaged.")
    size, pos = int(head["size"]), 0
    for off, length, _ in parts:
        if off != pos or length <= 0:
            raise Problem("The piece positions in the manifest do not follow each other. The manifest may be damaged.")
        pos += length
    if pos != size or section != "[end]":
        raise Problem("The manifest is incomplete. It may be damaged.")
    return size, head["md5"], parts


# ───────────────────────── Extracting RAR ─────────────────────────

def find_tool():
    """Find unrar or 7z: first next to this script, then on the system. Returns (kind, path), or (None, None) if none."""
    here = os.path.dirname(os.path.abspath(__file__))
    if os.name == "nt":
        for name in ("UnRAR.exe", "unrar.exe"):
            p = os.path.join(here, name)
            if os.path.isfile(p):
                return "unrar", p
        for env in ("ProgramFiles", "ProgramFiles(x86)"):
            for sub, kind in ((("WinRAR", "UnRAR.exe"), "unrar"), (("7-Zip", "7z.exe"), "7z")):
                p = os.path.join(os.environ.get(env, ""), *sub)
                if os.path.isfile(p):
                    return kind, p
    else:
        p = os.path.join(here, "unrar")
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return "unrar", p
    for name, kind in (("unrar", "unrar"), ("rar", "unrar"), ("7zz", "7z"), ("7z", "7z")):
        p = shutil.which(name)
        if p:
            return kind, p
    return None, None


class Rar:
    """Extracts RAR content to standard output with an external tool. The password is passed on standard input, so it
    never appears on the command line."""

    def __init__(self):
        self.kind, self.exe = find_tool()
        self.password = None

    def need(self):
        if not self.exe:
            raise Problem("The piece files are RAR files, but neither unrar nor 7z was found.\n"
                          "  Windows: install WinRAR or 7-Zip.\n"
                          "  macOS:   brew install --cask rar\n"
                          "  Linux:   sudo apt install unrar\n"
                          "Or extract every RAR yourself into one folder (this gives data.001, data.002, ...)\n"
                          "and run this script again with that folder.")
        if self.password is None:
            self.password = getpass.getpass("RAR password (not shown while typing): ") if sys.stdin.isatty() \
                else sys.stdin.readline().rstrip("\r\n")

    def _start(self, args):
        env = {k: v for k, v in os.environ.items() if k.upper() not in ("RAR", "RARINISWITCHES")}
        p = subprocess.Popen([self.exe] + args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, env=env)
        try:
            p.stdin.write((self.password + "\n").encode("utf-8"))
            p.stdin.close()
        except OSError:
            pass
        return p

    def inner_number(self, path):
        """The name inside the RAR has the form data.037, so the part number is known even if the file was renamed."""
        args = ["lb", "--", path] if self.kind == "unrar" else ["l", "-slt", "-ba", "--", path]
        p = self._start(args)
        text = p.stdout.read().decode("utf-8", "replace")
        p.stdout.close()
        p.wait()
        m = re.search(r"\bdata\.(\d{3})\b", text)
        return int(m.group(1)) if m else None

    def stream(self, path):
        return self._start(["p", "-inul", "--", path] if self.kind == "unrar" else ["x", "-so", "-bd", "--", path])


# ───────────────────────── Main flow ─────────────────────────

def find_parts(folder, count, rar):
    """Returns {number: [(kind, path), ...]}."""
    found = {}
    for name in sorted(os.listdir(folder)):
        path = os.path.join(folder, name)
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "rb") as f:
                is_rar = f.read(7) == b"Rar!\x1a\x07\x01"
        except OSError:                                 # in use, a bad sector or no permission: the other files still count
            print("  Cannot be read, skipped: %s" % name)
            continue
        if is_rar:
            rar.need()
            hint = re.search(r"\.(\d{3})(?!\d)[^.]*\.rar$", name, re.I)
            no, kind = rar.inner_number(path) or (int(hint.group(1)) if hint else None), "rar"
        else:
            hint = re.search(r"\.(\d{3})$", name)
            no, kind = int(hint.group(1)) if hint else None, "raw"
        if no and 1 <= no <= count:
            found.setdefault(no, []).append((kind, path))
        elif is_rar:
            print("  Cannot be opened or recognised (wrong password, or a damaged file): %s" % name)
    return found


def look_region(f, off, length, md5):
    """Look at this region of the output file. Returns (whether it is already correct, whether it has non-zero content)."""
    f.seek(off)
    h, left, used, zero = hashlib.md5(), length, False, bytes(CHUNK)
    while left:
        d = f.read(min(CHUNK, left))
        if not d:
            return False, used
        used = used or d != zero[:len(d)]
        h.update(d)
        left -= len(d)
    return h.hexdigest() == md5, used


def forget_cache(path):
    """Try to make the system drop its cache of this file, so the following re-read really comes from disk.
    If that is not possible it does not matter; the content is not affected."""
    try:
        if os.name == "nt":                             # opening uncached and closing makes Windows drop this file's cache
            import ctypes
            from ctypes import wintypes
            k = ctypes.WinDLL("kernel32", use_last_error=True)
            k.CreateFileW.restype = wintypes.HANDLE
            k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                                      wintypes.DWORD, wintypes.HANDLE]
            k.CloseHandle.argtypes = [wintypes.HANDLE]
            h = k.CreateFileW(path, 0x80000000, 3, None, 3, 0x20000000, None)
            if h not in (None, wintypes.HANDLE(-1).value):
                k.CloseHandle(h)
        elif hasattr(os, "posix_fadvise"):
            with open(path, "rb") as f:
                os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
    except Exception:                                   # best effort only
        pass


def open_uncached(path):
    f = open(path, "rb")
    try:
        import fcntl
        if hasattr(fcntl, "F_NOCACHE"):                 # macOS: reads of this file bypass the cache
            fcntl.fcntl(f.fileno(), fcntl.F_NOCACHE, 1)
    except Exception:                                   # Windows has no fcntl; best effort
        pass
    return f


def confirm_part(partial, off, length, md5):
    """After writing a part, reopen the file and read it back from disk to check.
    Only if this passes may the piece file be called safe to delete."""
    forget_cache(partial)
    with open_uncached(partial) as f:
        return look_region(f, off, length, md5)[0]


def part_md5_ok(kind, path, length, md5, rar):
    """Read only, no writing: first make sure this piece file is correct."""
    proc = rar.stream(path) if kind == "rar" else None
    src = proc.stdout if proc else open(path, "rb")
    h, left = hashlib.md5(), length
    try:
        while left:
            d = src.read(min(CHUNK, left))
            if not d:
                break
            h.update(d)
            left -= len(d)
        extra = src.read(1)
    finally:
        src.close()
        if proc:
            proc.wait()
    return left == 0 and not extra and h.hexdigest() == md5


def copy_part(kind, path, out, off, length, md5, rar):
    """Write a part to its place while computing its MD5. Returns whether it is correct.

    Only for a region that is still empty: a wrong write there does no harm, since only a correct MD5 counts and it will
    be overwritten later.
    If a region already has content, first confirm with part_md5_ok that the piece file is correct before calling this.
    """
    proc = rar.stream(path) if kind == "rar" else None
    src = proc.stdout if proc else open(path, "rb")
    h, left = hashlib.md5(), length
    out.seek(off)
    try:
        while left:
            d = src.read(min(CHUNK, left))
            if not d:
                break
            h.update(d)
            out.write(d)
            left -= len(d)
        extra = src.read(1)
    finally:
        src.close()
        if proc:
            proc.wait()
    return left == 0 and not extra and h.hexdigest() == md5


def main(argv):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")        # print ? for characters the console cannot show, do not abort
    ask = lambda text: input(text).strip().strip('"')
    manifest = argv[1] if len(argv) > 1 else ask("Manifest file (CopyMend_manifest_....txt): ")
    folder = argv[2] if len(argv) > 2 else ask("Folder that holds the piece files: ")
    output = argv[3] if len(argv) > 3 else ask("Name for the restored file, with its path: ")
    if os.path.exists(output):
        raise Problem("The output file already exists and will not be overwritten. Choose another name.")
    size, whole, parts = read_manifest(manifest)
    print("The file is %s bytes, in %d pieces." % (format(size, ","), len(parts)))

    # First see what is in the .partial. Read only; nothing has been written yet
    partial = output + ".partial"
    state = {}                                          # number -> (already correct, has content)
    if os.path.exists(partial):
        print("There is a partly restored file. Checking what is in it first ...")
        forget_cache(partial)
        with open_uncached(partial) as f:
            for no, (off, length, md5) in enumerate(parts, 1):
                state[no] = look_region(f, off, length, md5)
        now = os.path.getsize(partial)
        if now and not any(good for good, _ in state.values()):
            print("\nWARNING: %s\nalready exists (%s bytes), but nothing in it matches the manifest. It may not be a partly\n"
                  "restored file at all. If you continue, its content will be overwritten and cannot be recovered."
                  % (partial, format(now, ",")))
            try:
                answer = ask("Overwrite it? Type y to continue; anything else stops: ")
            except EOFError:
                answer = ""
            if answer.lower() != "y":
                raise Problem("Stopped. That file was not changed. Choose another output name, or move it away first.")

    rar = Rar()
    found = find_parts(folder, len(parts), rar)
    print("Found piece files for %d of the pieces." % len(found))
    if not os.path.exists(partial):
        open(partial, "xb").close()
    missing = []
    for no, (off, length, md5) in enumerate(parts, 1):
        good, used = state.get(no, (False, False))
        if good:
            print("Piece %03d: already done earlier" % no)
            continue
        for kind, path in found.get(no, []):
            # If this region already has content, overwrite it only after confirming the piece file is correct: it may
            # hold correct parts that the main program restored before stopping half way
            if used and not part_md5_ok(kind, path, length, md5, rar):
                print("Piece %03d: wrong content (damaged, from another version, or a wrong password)" % no)
                continue
            with open(partial, "r+b") as out:
                right = copy_part(kind, path, out, off, length, md5, rar)
                out.flush()
                os.fsync(out.fileno())
            if not right:
                print("Piece %03d: wrong content (damaged, from another version, or a wrong password)" % no)
                continue
            if confirm_part(partial, off, length, md5):
                # Name the file actually used and confirmed this time: several files may carry the same number, and the
                # external number may differ from the content
                print("Piece %03d: written, read back and confirmed. This file can be deleted: %s" % (no, os.path.basename(path)))
                break
            print("Piece %03d: what was read back from the drive is wrong. Keep the piece file and run this again. "
                  "The drive may be unreliable." % no)
        else:
            missing.append(no)
    if missing:
        print("\nStill missing: %s" % ", ".join("%03d" % n for n in missing))
        print("Put the missing piece files into the folder and run this again in the same way. It continues from here.")
        return 1

    print("All pieces are there. Reading the whole file again to check it ...")
    h = hashlib.md5()
    forget_cache(partial)
    with open_uncached(partial) as f:
        left = size
        while left:
            d = f.read(min(CHUNK, left))
            if not d:
                break
            h.update(d)
            left -= len(d)
    if left or h.hexdigest() != whole:
        raise Problem("The MD5 of the whole file does not match the manifest. NOT complete. Keep the piece files and run this again.")
    if os.path.getsize(partial) != size:                # truncate the extra tail only after the check has matched
        with open(partial, "r+b") as f:
            f.truncate(size)
    os.rename(partial, output)
    print("Restore complete. The MD5 of the whole file matches the manifest: %s" % whole)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except Problem as e:
        print("\n" + str(e))
        sys.exit(2)
    except KeyboardInterrupt:
        print("\nInterrupted. Run this again to continue.")
        sys.exit(3)
