# SPDX-License-Identifier: GPL-3.0-or-later
"""Repair: fill the bad blocks back into the damaged file from other copies or piece files."""
import os

from blake3 import blake3

from i18n import join, tr

from . import common as C
from . import winfile
from .check import CheckResult, FileCheck, doubt_text, look, unchanged
from .common import BLOCK, CopyError, Job, Track
from .fill import Filler, Sources


class RepairJob(Job):
    """Flow: check first (if needed) -> confirm dangerous cases -> fill block by block -> re-read and verify what was
    written -> full check.

    result: the result of an earlier check. Before using it, confirm the file has not changed (see _usable and _work);
    any difference means a new full check.
    self.result at the end can be handed to the next run to carry on; it exists only after running to completion, and is
    None after cancel, stop or error.
    """
    KIND = "repair"
    MANY_RATIO, MANY_MIN = 0.05, 32

    def __init__(self, man, target, sources, book, tools, result=None, confirm=None):
        super().__init__()
        self.man, self.target, self.source_paths = man, target, list(sources)
        self.book, self.tools, self.confirm = book, tools, confirm
        self.given = result
        self.result = None                  # known state so far; the next run can take it (Continue)
        self.tracks = [Track(tr("name.repair_target"), target, "write", man.nblocks)]
        self.fixed = []
        self.missing_parts = []             # which piece files are still missing (numbered from 1)
        self.locked_parts = []
        self.remaining = []

    # ── First find out what is bad ──
    def _usable(self, r):
        """Whether an existing check result can be considered. Only size and modification time are examined here; passing
        this still requires a confirming re-read (unchanged).

        An "intact" result is never reused. To call a file intact, it must really have been read end to end this time.
        """
        return (r is not None and r.path and C.same_path_key(r.path) == C.same_path_key(self.target)
                and r.man.blake3 == self.man.blake3 and not r.intact and r.stamp == C.file_stamp(self.target))

    def _first_look(self):
        """Work out which blocks are bad: use the existing result if confirmed unchanged, otherwise do a full check."""
        r = self.given if self._usable(self.given) else None
        stamp = C.file_stamp(self.target)
        f = winfile.RawFile(self.target)
        try:
            if r:
                self.phase = "confirming_result"
                same = unchanged(f, r, self, self.stopping)
                self.check_cancel()
                if same:
                    self.tracks[0].states = bytearray(r.states)
                    self.say(tr("repair.using_last_check"))
                    return r
            if self.given is not None and not (self.given.intact and self.given.stamp == stamp):
                self.say(tr("repair.checking_again"))
            self.begin("first_check", self.man.size)
            r = self._check(f)
        finally:
            self.io_since = None
            f.close()
        r.path, r.stamp = self.target, stamp
        return r

    def _check(self, f):
        states = self.tracks[0].states = bytearray(self.man.nblocks)
        self._checker = FileCheck(f, self.man, states, self.stopping, self)
        r = self._checker.run()
        self._checker = None
        if r is None:
            self.check_cancel()
            raise CopyError("check.not_finished")
        return r

    _checker = None

    def _tick(self):
        c = self._checker
        if c:
            self.done = c.done
            if self.phase == "full_check":
                self.tracks[0].verified = c.done / self.man.size

    def on_written(self, i):
        self.tracks[0].states[i] = C.FIXED
        self.fixed.append(i)
        self.done += self.man.block_len(i)

    def _guard_risks(self, r):
        """Ask the user first in dangerous cases; without explicit consent nothing is written."""
        n, doubt = len(r.damaged), r.version_doubt
        if doubt and not self.ask(
                "danger", tr("repair.ask.%s_title" % doubt),
                join([doubt_text(doubt),
                      tr("repair.ask.version", version=self.man.version, created=self.man.created_text())], "para")):
            raise CopyError("repair.refused_version")
        if n > self.MANY_MIN and n > self.man.nblocks * self.MANY_RATIO and not self.ask(
                "danger", tr("repair.ask.many_title"),
                join([tr("repair.ask.many", count=n, percent="%.1f" % (n * 100 / self.man.nblocks)),
                      tr("repair.ask.many_effect", version=self.man.version)], "para")):
            raise CopyError("repair.refused_many")
        if not r.size_ok and not self.ask(
                "danger", tr("repair.ask.length_title"),
                join([tr("repair.ask.length", now=C.commas(r.actual_size), want=C.commas(self.man.size)),
                      tr("repair.ask.shorten" if r.actual_size > self.man.size else "repair.ask.lengthen",
                         want=C.commas(self.man.size))], "para")):
            raise CopyError("repair.refused_length")

    # ── Main flow ──
    def _work(self):
        man = self.man
        if not os.path.isfile(self.target):
            raise CopyError("repair.no_target")
        keys = [C.same_path_key(p) for p in self.source_paths]
        if C.same_path_key(self.target) in keys:
            raise CopyError("repair.target_is_source")
        C.forbid_outputs(self.source_paths, [self.target])
        r = self._first_look()
        if r.intact:
            self.seal()
            self._success = True
            self.conclude(tr("repair.not_needed"), "ok")
            return
        need = set(r.damaged)
        if not need and r.size_ok:
            raise CopyError("repair.hash_only")
        if need and not self.source_paths:
            raise CopyError("repair.no_sources")
        self._guard_risks(r)
        sources = Sources(self, self.source_paths, man, self.book, self.tools, exclude=[self.target], outputs=[self.target])
        self.check_cancel()
        if need:
            sources.need_tool()
        need_parts = {man.part_of(i) for i in need}
        self.locked_parts = [p for p in sources.locked() if p.index is None or p.index in need_parts]

        f = winfile.RawFile(self.target, write=True)
        self.clocks = [self]
        final = None                                        # set only on full completion; goes to self.result last
        try:
            # The file may have been swapped since the check (while waiting for the user's answer, or with its
            # modification time preserved). Confirm once more after opening it exclusively, before touching it
            self.phase = "confirming_file"
            if C.file_stamp(self.target) != r.stamp or not unchanged(f, r, self, self.stopping, again=True):
                self.check_cancel()
                raise CopyError("repair.changed_since_check")
            self.check_cancel()
            if f.size() != man.size:
                f.set_size(man.size)
            self.check_cancel()
            self.begin("repairing", sum(man.block_len(i) for i in need))
            with Filler(self, man, f, need, self.tools, [os.path.dirname(os.path.abspath(self.target))], self._high(r)) as fl:
                fl.run(sources)
                fl.flush()
            self.check_cancel()
            self._verify_written(f)
            final = self._after(f, r, fl.need)
            self.remaining = final.damaged
            if self.remaining:
                self.seal()
                self.missing_parts = sorted({man.part_of(i) + 1 for i in self.remaining})
                self._explain_missing(fl)
            else:
                self.begin("full_check", man.size)
                self.detail = ""
                keep = self.tracks[0].states
                r2 = final = self._check(f)
                self.seal()
                for i in self.fixed:                        # keep the "fixed" colour on screen
                    if r2.states[i] == C.OK:
                        keep[i] = C.FIXED
                if r2.intact:
                    self.tracks[0].states = keep
                    self.tracks[0].verified = 1.0
                    self._success = True
                    self.conclude(tr("repair.done", count=len(self.fixed)), "ok")
                else:
                    self.remaining = r2.damaged
                    self.missing_parts = sorted({man.part_of(i) + 1 for i in self.remaining})
                    outside = sorted(set(self.remaining) - set(self.fixed))
                    self.conclude(join([
                        tr("repair.still_wrong"), r2.summary(),
                        tr("repair.outside", blocks=C.ranges_text(outside, 6, 10)) if outside else tr("repair.drive_suspect")]),
                        "bad")
        finally:
            self.io_since = None
            f.close()
        final.path, final.stamp = self.target, C.file_stamp(self.target)       # modification time settles only after closing
        self.result = final

    def _high(self, r):
        """The position from which space may not really be allocated yet (the file was just lengthened, or an earlier
        lengthening was interrupted). None = no such case.

        A block whose content is correct and not all zeros has certainly been written, so count from after the last such
        block. Estimating too early does no harm: before zero-filling, each whole block is read back to confirm it is all
        zeros (see fill._Writer._grow).
        """
        man, last = self.man, self.man.nblocks - 1
        zero = blake3(bytes(BLOCK)).digest()
        while last >= 0 and (r.states[last] != C.OK or man.blocks[last] == zero):
            last -= 1
        return (last + 1) * BLOCK if man.nblocks - 1 - last > 1 else None

    def _after(self, f, r, need):
        """State after the repair, which can be handed to the next run. Filled blocks are OK; other still-bad blocks were
        not touched, so their old record is kept.

        The exception is the part that was too short and has just been lengthened: blocks entirely past the old end are
        certainly all zeros, so their hash can be computed directly; those straddling the old end, or all zeros in the
        manifest, are read again to confirm.
        """
        man = self.man
        new = CheckResult(man, man.size, bytearray(r.states))
        for i in self.fixed:
            new.states[i] = C.OK
        buf, zeros = C.Buffer(), {}
        for i in sorted(need):
            n = man.block_len(i)
            if r.states[i] != C.MISSING:
                if i in r.digests:
                    new.digests[i] = r.digests[i]
                continue
            if n not in zeros:
                zeros[n] = blake3(bytes(n)).digest()
            if i * BLOCK >= r.actual_size and man.blocks[i] != zeros[n]:
                got = C.BAD, zeros[n]
            else:
                got = look(f, man, i, buf, self, self.stopping)
                self.check_cancel()
            new.states[i] = self.tracks[0].states[i] = got[0]
            if got[1]:
                new.digests[i] = got[1]
        return new

    def _verify_written(self, f):
        """Read the written blocks again, bypassing the cache, and verify them."""
        self.begin("verifying_repair", sum(self.man.block_len(i) for i in self.fixed))
        b = C.Buffer()
        for i in sorted(self.fixed):
            self.check_cancel()
            n = self.man.block_len(i)
            C.read_exact(f, b.addr, n, i * BLOCK, self)
            if blake3(b.view[:n]).digest() != self.man.blocks[i]:
                raise CopyError("verify.block_differs", block="%06d" % i)
            self.done += n

    def _explain_missing(self, fl):
        self.conclude(join([tr("repair.incomplete", count=len(self.remaining)), tr("repair.kept", count=len(self.fixed))]),
                      "warn")
        absent = [n for n in self.missing_parts if n - 1 not in fl.verdict]
        if absent:
            self.say(tr("repair.download", pieces=C.ranges_text(absent)))
        for why in ("damaged", "mismatch", "other_version", "wrong_password", "no_tool"):
            nums = [n for n in self.missing_parts if fl.verdict.get(n - 1) == why]
            if nums:
                self.say(tr("verdict_tip." + why, pieces=C.ranges_text(nums)))

    def _finish(self):
        t = self.tracks[0]
        if self.conclusion:
            t.say(self.conclusion, self.conclusion_level)
        elif self.fixed:
            t.say(tr("repair.track.unverified", count=len(self.fixed)), "warn")

    def _report_body(self):
        man = self.man
        drives = C.list_text(sorted({C.drive_tag(p) for p in self.source_paths}))
        out = [tr("report.manifest", version=man.version, created=man.created_text(), bytes=C.commas(man.size)),
               tr("report.repair_target", drive=C.drive_tag(self.target)),
               tr("report.sources", drives=drives) if drives else tr("report.no_sources"),
               tr("report.fixed_blocks", count=len(self.fixed), blocks=C.ranges_text(self.fixed, 6, 100)) if self.fixed else
               tr("report.fixed_none")]
        if self.remaining:
            out += [tr("report.missing_blocks", blocks=C.ranges_text(self.remaining, 6, 100)),
                    tr("report.missing_pieces", pieces=C.ranges_text(self.missing_parts))]
        r = self.result
        if self._success and r and r.blake3:
            out += [tr("hash.matches", name="BLAKE3", hash=r.blake3), tr("hash.matches", name="MD5", hash=r.md5)]
        return out
