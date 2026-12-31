# SPDX-License-Identifier: GPL-3.0-or-later
"""Restore: build a complete new file from piece files or another copy. Also contains the download spot check.

Output goes to <output file>.partial; finished blocks are recorded in the progress file, so it can be done in batches.
While parts are still missing, each batch is read back from disk and confirmed after writing, and only confirmed piece
files are reported to the user as deletable.
When everything has arrived, the whole file is read again, and it gets its final name only if the whole-file BLAKE3 matches.
"""
import os
import random
import shutil
import time

from blake3 import blake3

from i18n import join, tr
from jobkit import atomic

from . import common as C
from . import winfile
from .check import FileCheck, look
from .common import BLOCK, GiB, CopyError, Job, Track
from .fill import OTHER_VERSION, Filler, Sources, number_in_name, read_piece, two_ways

SAVE_EVERY = 10             # seconds; how often the progress file is saved
SAMPLES = 8                 # most finished blocks to spot-check before resuming


def partial_path(out):
    return out + ".partial"


def progress_path(out):
    return out + ".progress.json"


class _Progress:
    """Progress file: which blocks have been written and flushed to disk. It holds only the manifest hash and block
    numbers, no file names or paths.

    done: written and flushed to disk. checked: later read back from disk with a matching hash; always a subset of done.
    Only what is in checked may be used to tell the user to delete piece files. A progress file without checked counts as
    nothing confirmed yet.
    """

    def __init__(self, path, man):
        self.path, self.man = path, man
        self.done, self.checked = set(), set()
        self.version = ""

    def load(self):
        """Returns "ok" / "other" (belongs to another version) / "none" (missing, or broken and unusable)."""
        try:
            d = atomic.read_json(self.path)
            whole, n = str(d["blake3"]), d["blocks"]
            done, checked = bytes.fromhex(d["done"]), bytes.fromhex(d.get("checked", ""))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return "none"
        if whole != self.man.blake3:
            self.version = whole[:8]
            return "other"
        size = (self.man.nblocks + 7) // 8
        if n != self.man.nblocks or len(done) != size or len(checked) not in (0, size):
            return "none"
        pick = lambda bits: {i for i in range(len(bits) * 8) if bits[i // 8] >> (i % 8) & 1 and i < n}
        self.done = pick(done)
        self.checked = pick(checked) & self.done
        return "ok"

    def save(self):
        def bits(items):
            b = bytearray((self.man.nblocks + 7) // 8)
            for i in items:
                b[i // 8] |= 1 << (i % 8)
            return b.hex()
        atomic.write_json(self.path, {"about": "CopyMend restore progress. Deleted automatically when the restore is complete.",
                                      "blake3": self.man.blake3,
                                      "blocks": self.man.nblocks, "done": bits(self.done), "checked": bits(self.checked)})


def partial_state(out, man):
    """Is there a half-restored file at the target, and can it be resumed? The engine and the UI share this one test;
    it only looks and changes nothing.

    Returns (state, progress). state: "none" nothing there / "resume" usable progress, carry straight on /
    "ask" cannot be sure this program left it, so ask first / "other" belongs to another version, refuse.
    """
    prog, part = _Progress(progress_path(out), man), partial_path(out)
    if not os.path.exists(part):
        return "none", prog                                 # a progress file on its own means nothing; ignore it
    state = prog.load()
    if state == "ok":
        try:
            if os.path.getsize(part) == man.size:
                return "resume", prog
        except OSError:
            pass
        prog.done, prog.checked = set(), set()
    return ("other" if state == "other" else "ask"), prog


class RestoreJob(Job):
    KIND = "restore"

    def __init__(self, man, sources, out, book, tools, confirm=None):
        super().__init__()
        self.man, self.source_paths, self.out = man, list(sources), out
        self.book, self.tools, self.confirm = book, tools, confirm
        self.tracks = [Track(tr("name.restored"), out, "new", man.nblocks)]
        self.missing_parts, self.locked_parts, self.remaining = [], [], []
        self.deletable = []                 # which parts' piece files can be deleted (numbered from 1)
        self.recovered = 0                  # blocks already finished before this run started
        self.new_blocks = []
        self._fresh = []                    # written but not yet flushed to disk, so not yet recorded as progress
        self._read_back = set()             # read back from disk and matched in this run; only these may justify "deletable"
        self._checker = None
        self._verdict = {}
        self._keep = False                  # True: piece files used but not all confirmed; on stopping, remind to keep them

    def on_written(self, i):
        self.tracks[0].states[i] = C.FIXED
        self.new_blocks.append(i)
        self._fresh.append(i)
        self.done += self.man.block_len(i)

    def _tick(self):
        c = self._checker
        if c:
            self.done = c.done
            if self.phase == "full_reread":
                self.tracks[0].verified = c.done / self.man.size

    def _check(self, f):
        states = bytearray(self.man.nblocks)
        self._checker = FileCheck(f, self.man, states, self.stopping, self)
        try:
            r = self._checker.run()
        finally:
            self._checker = None
        if r is None:
            self.check_cancel()
            raise CopyError("restore.reread_unfinished")
        self.tracks[0].verified = 1.0                       # the last timed update may fall short; the whole file was read
        return r

    def _open(self, sources):
        """Open or create the .partial and work out which blocks are already good. A file that cannot be shown to be our
        own is not touched at all without consent.

        Even with a usable progress file, spot-check first: the .partial may have been replaced by another file of the
        same size.
        """
        man, part = self.man, partial_path(self.out)
        state, self.progress = partial_state(self.out, man)
        if state == "other":
            raise CopyError("restore.partial_other_version", version=self.progress.version)
        if state == "none":
            return self._create(part)
        stamp = C.file_stamp(part)
        why = tr("restore.partial_no_progress")
        if state == "resume":
            self._keep = bool(sources.parts)
            f = self._exclusive(part, stamp)
            try:
                if self._same_file(f):
                    self.check_cancel()
                    self.sparse = winfile.set_sparse(f)
                    return f
            except BaseException:
                f.close()
                raise
            f.close()                                       # do not hold it while asking; the user may want to open it
            why = tr("restore.partial_all_wrong")
        if not self.ask(
                "danger", tr("restore.ask.partial_title"),
                join([join([tr("restore.ask.partial", bytes=C.commas(stamp[0]),
                               modified=time.strftime("%Y-%m-%d %H:%M", time.localtime(stamp[1] / 1e9))), why]),
                      tr("restore.ask.partial_effect", bytes=C.commas(man.size)),
                      tr("restore.ask.partial_yours")], "para")):
            raise CopyError("restore.partial_refused")
        f = self._exclusive(part, stamp)
        try:
            self.check_cancel()
            self.sparse = winfile.set_sparse(f)
            # whatever is in it, check it all again; only what matches counts as done
            self.say(tr("restore.partial_taken_over"))
            if f.size() != man.size:
                self.check_cancel()
                f.set_size(man.size)
            self.begin("checking_partial", man.size)
            r = self._check(f)
            self.progress.done = {i for i, s in enumerate(r.states) if s == C.OK}
            self.progress.checked = set(self.progress.done)
            self._read_back = set(self.progress.done)
            self.check_cancel()
            self.progress.save()
        except BaseException:
            f.close()
            raise
        return f

    def _exclusive(self, part, stamp):
        """Open the .partial exclusively and confirm it is in the same state as when it was just looked at."""
        f = winfile.RawFile(part, write=True)
        try:
            if C.file_stamp(part) != stamp:
                raise CopyError("restore.partial_just_changed")
        except BaseException:
            f.close()
            raise
        return f

    def _same_file(self, f):
        """Before resuming, spot-check some finished blocks (first, last, the rest at random). Read only; the .partial
        is not changed.

        Returns False = none of the sampled blocks match, so it is probably a different file. Some match and some do not:
        same file but damaged, and the mismatched ones lose their done mark.
        Blocks the manifest says are all zeros are not sampled: a brand-new empty file would match too and prove nothing.
        """
        man, prog = self.man, self.progress
        zero = {n: blake3(bytes(n)).digest() for n in {BLOCK, man.block_len(man.nblocks - 1)}}
        pick = [i for i in sorted(prog.done) if man.blocks[i] != zero[man.block_len(i)]]
        if len(pick) > SAMPLES:
            pick = sorted({pick[0], pick[-1], *random.sample(pick[1:-1], SAMPLES - 2)})
        self.begin("sampling_partial", sum(man.block_len(i) for i in pick))
        buf, bad = C.Buffer(), []
        for i in pick:
            state, _ = look(f, man, i, buf, self, self.stopping)
            self.check_cancel()
            if state == C.OK:
                self._read_back.add(i)
                prog.checked.add(i)
            else:
                bad.append(i)
            self.done += man.block_len(i)
        if bad and len(bad) == len(pick):
            prog.done, prog.checked = set(), set()          # memory only; without consent the progress file stays too
            return False
        if bad:
            prog.done.difference_update(bad)
            prog.checked.difference_update(bad)
            prog.save()
            self.say(tr("restore.sample_bad", pieces=C.ranges_text({man.part_of(i) + 1 for i in bad}), count=len(bad)))
        return True

    def _create(self, part):
        man = self.man
        free = shutil.disk_usage(os.path.dirname(os.path.abspath(part))).free
        if free < man.size:
            raise CopyError("restore.no_space", need=C.human(man.size), free=C.human(free))
        self.check_cancel()
        f = winfile.create_new(part)
        try:
            self.sparse = winfile.set_sparse(f)
            self.check_cancel()
            f.set_size(man.size)
            self.check_cancel()
            self.progress.save()
        except BaseException:
            f.close()
            try:
                os.remove(part)                             # new and empty; if left, it would be of unknown origin
            except OSError:
                pass
            raise
        return f

    def _save(self, fl, force=False):
        """Record these blocks as done only after making sure the data is flushed to disk."""
        if not force and time.monotonic() - self._saved < SAVE_EVERY:
            return
        if not fl.flush():                                  # drain and flush before counting, or last blocks are missed
            return
        self.check_cancel()                                 # flush may stall long; if stopped, leave the progress file
        n = len(self._fresh)
        self._saved = time.monotonic()
        if not n:
            return
        self.progress.done.update(self._fresh[:n])
        del self._fresh[:n]
        self.progress.save()

    def _work(self):
        man = self.man
        if os.path.exists(self.out):
            raise CopyError("restore.exists")
        folder = os.path.dirname(os.path.abspath(self.out))
        if not os.path.isdir(folder):
            raise CopyError("restore.no_folder")
        if not self.source_paths:
            raise CopyError("restore.no_sources")
        outputs = [self.out, partial_path(self.out), progress_path(self.out)]
        C.forbid_outputs(self.source_paths, outputs)
        sources = Sources(self, self.source_paths, man, self.book, self.tools, outputs=outputs)
        self.check_cancel()
        sources.need_tool()
        f = self._open(sources)
        self._saved = time.monotonic()
        self._keep = bool(sources.parts)
        try:
            done, checked = self.progress.done, self.progress.checked
            self.recovered = len(done)
            for i in done:
                self.tracks[0].states[i] = C.OK if i in checked else C.FIXED
            need = set(range(man.nblocks)) - done
            self.locked_parts = sources.locked()
            if need:
                self._fill(f, sources, need)
                self.check_cancel()
            if len(done) < man.nblocks:
                bad = self._confirm(f, sources)
                self._prove(sources)
                self._batch(sources, bad)
                return
            self.begin("full_reread", man.size)             # all arrived, so full read without confirming this batch first
            self.detail = ""
            r = self._check(f)
            if not r.intact:
                self._failed(r)
                return
            if self.sparse:
                winfile.set_sparse(f, False)                # fully written; make it a normal file, failure is harmless
        finally:
            self.io_since = None
            f.close()
        self.seal()                                         # cancel works up to here; after the rename it is finished
        C.retry_busy(lambda: os.rename(partial_path(self.out), self.out))
        self._success = True
        try:
            os.remove(progress_path(self.out))              # only after rename; a lone progress file is ignored later
        except FileNotFoundError:
            pass
        except OSError:
            self.say(tr("restore.progress_left"))
        self.conclude(tr("restore.done", version=man.version), "ok")

    def _fill(self, f, sources, need):
        man = self.man
        have = set(range(man.nparts)) if sources.copies else sources.have()
        lack = sorted({man.part_of(i) for i in need} - have)
        if lack and not sources.copies:
            nums = C.ranges_text([p + 1 for p in lack])
            self.say(tr("restore.lacking", pieces=nums, count=len(lack)))
            if len(lack) < man.nparts and not self.ask(
                    "info", tr("restore.ask.lacking_title"),
                    join([tr("restore.lacking", pieces=nums, count=len(lack)), tr("restore.ask.lacking_effect")], "para"),
                    default=True):
                raise CopyError("restore.not_started")
        # File systems without sparse files (exFAT): zero-fill sequentially ourselves before jumping ahead,
        # so the system does not fill a huge range at once and stop responding
        high = None if self.sparse else (max(self.progress.done) + 1) * BLOCK if self.progress.done else 0
        self.begin("restoring", sum(man.block_len(i) for i in need))
        with Filler(self, man, f, need, self.tools, [os.path.dirname(os.path.abspath(self.out))], high) as fl:
            fl.on_progress = lambda: self._save(fl)         # save progress periodically, without waiting for a whole source
            fl.run(sources)
            if not self.stopping():
                self._save(fl, force=True)
        self._verdict = fl.verdict

    # ── Batches: read back and confirm this batch ──
    def _confirm(self, f, sources):
        """Read the written but unconfirmed blocks back from disk (bypassing the system cache). Returns the blocks whose
        content is wrong.

        This must happen before asking the user to delete piece files: if a bad write were found only at the end, the
        piece files would already be gone.
        Blocks confirmed earlier cannot simply be trusted either, since the .partial may have gone bad since: for parts
        about to be listed as deletable, blocks not yet read in this run are read again too.
        Parts whose piece files were not supplied this time will not be reported as deletable, so need no re-read.
        """
        man, prog, bad = self.man, self.progress, []
        todo = prog.done - prog.checked
        for p in self._candidates(sources)[0]:
            blocks = set(man.part_blocks(p.index))
            if blocks <= prog.done:                         # an incomplete part is never listed anyway
                todo |= blocks
        todo = sorted(todo - self._read_back)
        if not todo:
            return bad
        self.begin("confirming_batch", sum(man.block_len(i) for i in todo))
        self.detail = ""
        buf = C.Buffer()
        for i in todo:
            state, _ = look(f, man, i, buf, self, self.stopping)
            self.check_cancel()
            if state == C.OK:
                prog.checked.add(i)
                self._read_back.add(i)
            else:
                prog.done.discard(i)                        # remove the done mark so it is redone next time
                prog.checked.discard(i)
                bad.append(i)
                prog.save()                                 # record now, so a cancel or crash cannot leave it trusted
            self.tracks[0].states[i] = state
            self.done += man.block_len(i)
            if time.monotonic() - self._saved >= SAVE_EVERY:
                prog.save()
                self._saved = time.monotonic()
        prog.save()
        return bad

    def _sure(self, k):
        """Every block of part k was read back from the new file in this run and matched the manifest."""
        return (self.progress.checked & self._read_back).issuperset(self.man.part_blocks(k))

    def _prove(self, sources):
        """Read the piece files that would be listed as deletable but were not read completely while filling.

        A part that was already there needs nothing from its piece file, so that file was never opened: it may just as well
        belong to another version, or be something else that happens to be called .001. What is not read is not listed.
        """
        man = self.man
        good = [p for p in self._candidates(sources)[0] if self._sure(p.index)]
        known, todo = {p.index for p in good if p.proved}, []
        for p in good:                                      # the same file may have been given twice
            if p.index not in known:
                known.add(p.index)
                todo.append(p)
        if todo:
            self.begin("reading_pieces", sum(man.parts[p.index][1] for p in todo))
        base = self.done

        def seen(i, state):
            self.done += man.block_len(i)
            return state != C.OK
        for p in todo:
            self.check_cancel()
            self.detail = tr("detail.checking", piece=p.label)
            try:
                stamp = C.file_stamp(p.path)
                if read_piece(self, man, self.tools, p, seen).intact:
                    p.proved = stamp
                else:
                    self.say(tr("restore.piece_differs", piece=p.label))
            except C.ERRORS as e:
                self.check_cancel()
                self.say(tr("fill.piece_interrupted", piece=p.label, error=C.error_text(e)))
            base += man.parts[p.index][1]
            self.done = base
        self.detail = ""
        for p in good:                                      # replaced by another file since it was read
            self.io_since = time.monotonic()
            try:
                if p.proved and C.file_stamp(p.path) != p.proved:
                    p.proved = None
            except OSError:
                p.proved = None
            finally:
                self.io_since = None
        self.check_cancel()

    def _batch(self, sources, bad):
        """This batch's conclusion. What is still missing, which piece files can be deleted, which to keep and redo."""
        man, number = self.man, lambda items: sorted({man.part_of(i) + 1 for i in items})
        self.remaining = sorted(set(range(man.nblocks)) - self.progress.done)
        self.missing_parts = number(self.remaining)
        self.seal()
        for p, why in sorted(self._verdict.items()):
            if p + 1 in self.missing_parts:
                self.say(tr("verdict_tip." + why, pieces="%03d" % (p + 1)))
        # One finding per line: bad parts and deletable parts must not share a line, or the wrong files may get deleted
        lines = [tr("restore.batch", done=len(self.progress.done), total=man.nblocks,
                    pieces=C.ranges_text(self.missing_parts, limit=12))]
        self.brief = tr("restore.brief")
        if bad:
            self.say(tr("restore.reread_bad", pieces=C.ranges_text(number(bad)), count=len(bad)))
            lines.insert(0, tr("restore.written_wrong", pieces=C.ranges_text(number(bad))))
            self.brief = tr("restore.brief_bad")
        self.deletable, others = self._can_delete(sources)
        several = sorted(n for n in sources.several if n <= man.nparts) if not sources.copies else []
        if several:
            lines.append(tr("restore.several_files", pieces=C.ranges_text(several, limit=man.nparts)))
        blocked = [p for p in sources.no_tool() if p.index is None or p.number in self.missing_parts]
        if blocked:
            lines.append(two_ways(len(blocked)))
        if self.deletable:
            lines.append(join([tr("restore.deletable", pieces=C.ranges_text(self.deletable, limit=man.nparts)),
                               tr("restore.keep_others") if others else ""]))
        self.conclude(join(lines, "line"), "bad" if bad else "warn")

    def _candidates(self, sources):
        """Returns (piece files that may be listed as deletable if everything else is confirmed, piece files whose name has
        another number than the content). Looks only at names and numbers: what is in the files is up to _prove(), and what
        is in the .partial up to _confirm().

        The user deletes files by the number in the name, so that number must agree with the content, and there must be
        only one file with that number: after the first one is used the second is never read, so whether it is good or
        bad is unknown. Deletion is not mentioned when a copy was used.
        """
        if sources.copies:
            return [], []
        ready = [p for p in sources.parts
                 if p.status == "ready" and p.index is not None and self._verdict.get(p.index) != OTHER_VERSION]
        return ([p for p in ready if p.named == p.number and p.number not in sources.several],
                [p for p in ready if p.named != p.number])

    def _can_delete(self, sources):
        """Returns (part numbers that can be deleted, whether this run's sources include piece files that must not be).
        Better to claim too little than too much.

        Both sides must have been read in this run and match the manifest: every block of the part in the new file, and the
        piece file itself from start to end.
        """
        if sources.copies:
            return [], False
        good, odd = self._candidates(sources)
        good = sorted({p.number for p in good if p.proved and self._sure(p.index)})
        odd = sum(self._sure(p.index) for p in odd)
        if odd:
            self.say(tr("restore.odd_names", count=odd))
        others = any(p.named not in good for p in sources.parts) or not sources.numbers.issubset(good)
        return good, bool(sources.unreadable) or others

    def _failed(self, r):
        """The full read did not pass."""
        man, prog, bad = self.man, self.progress, r.damaged
        prog.done = {i for i, s in enumerate(r.states) if s == C.OK}        # bad ones lose the done mark and get redone
        prog.checked = set(prog.done)
        prog.save()
        self.remaining = bad
        self.missing_parts = sorted({man.part_of(i) + 1 for i in bad})
        for i, s in enumerate(r.states):
            self.tracks[0].states[i] = s
        if bad:
            self.conclude(join([tr("restore.full_read_bad", count=len(bad)),
                                tr("restore.full_read_need", pieces=C.ranges_text(self.missing_parts, limit=12))]), "bad")
        else:
            self.conclude(tr("restore.hash_only"), "bad")

    def stop_note(self):
        return tr("restore.keep_pieces") if self._keep and not self._success else ""

    sparse = True

    def _finish(self):
        text = self.conclusion or (tr("restore.track.paused") if self.new_blocks else "")
        if self.remaining:                                  # full text is in the conclusion; this row fits only the gist
            text = tr("restore.track.progress", done=self.man.nblocks - len(self.remaining), total=self.man.nblocks)
        self.tracks[0].say(text, self.conclusion_level)

    def _report_body(self):
        man = self.man
        out = [tr("report.manifest", version=man.version, created=man.created_text(), bytes=C.commas(man.size)),
               tr("report.sources", drives=C.list_text(sorted({C.drive_tag(p) for p in self.source_paths}))),
               tr("report.output", drive=C.drive_tag(self.out)),
               tr("report.restored", written=len(self.new_blocks), before=self.recovered, total=man.nblocks)]
        if self.missing_parts:
            out.append(tr("report.missing_pieces", pieces=C.ranges_text(self.missing_parts)))
        if self._success:
            out += [tr("hash.matches", name="BLAKE3", hash=man.blake3), tr("hash.matches", name="MD5", hash=man.md5)]
        return out


class SpotCheckJob(Job):
    """Download spot check: does not restore, only checks whether the piece files are intact, listing results per part.

    "All intact" may be claimed only if every one found was really read from start to end and its length and content match.
    """
    KIND = "verify"

    def __init__(self, man, sources, book, tools):
        super().__init__()
        self.man, self.source_paths = man, list(sources)
        self.book, self.tools = book, tools
        self.tracks = [Track(tr("name.piece_positions"), self.source_paths[0] if self.source_paths else "", "read", man.nblocks)]
        self.rows = []                      # (number text, result text, level)
        self.locked_parts = []

    def _work(self):
        man = self.man
        src = Sources(self, self.source_paths, man, self.book, self.tools, spot=True)
        self.check_cancel()
        parts = src.parts
        self.locked_parts = src.locked()
        rest, others = [], src.unrelated
        for p in src.unreadable:
            rest.append((p, tr("spot.unreadable")))
        for p in src.copies:                                # not piece files; list those picked directly, count the rest
            if p in src.given:
                rest.append((p, tr("spot.not_a_piece")))
            else:
                others += 1
        if not parts and not rest:
            raise CopyError("spot.none_found")
        self.begin("spot_checking", sum(man.parts[p.index][1] for p in parts if p.index is not None))
        good = 0
        for p in parts:
            self.check_cancel()
            self.detail = tr("detail.checking", piece=p.label)
            text, level = self._one(p)
            self.check_cancel()
            good += level == "ok"
            self.rows.append((p.label, text, level))
        for p, text in rest:
            n = number_in_name(p)
            self.rows.append((tr("name.piece", piece="%03d" % n) if n and n <= man.nparts else tr("name.file_unknown"),
                              text, "bad"))
        n = len(self.rows)
        self._success = good == n
        said = [tr("spot.all_intact", count=good)] if self._success else \
            [tr("spot.some_bad", count=n - good), tr("spot.some_good", count=good)]
        if src.no_tool():
            said.append(two_ways(len(src.no_tool())))
        if others:
            said.append(tr("spot.others", count=others))
        self.conclude(join(said), "ok" if self._success else "bad")

    def _one(self, p):
        man = self.man
        if p.status == "no_tool":
            if p.index is not None:
                self.done += man.parts[p.index][1]
            return tr("spot.no_tool"), "warn"
        if p.status == "password":
            return tr("spot.wrong_password"), "warn"
        if p.status == "damaged" or p.index is None:
            return tr("spot.header_damaged"), "bad"
        rar, length = p.kind == "rar", man.parts[p.index][1]

        def seen(i, state):
            self.tracks[0].states[i] = state
            self.done += man.block_len(i)
        try:
            r = read_piece(self, man, self.tools, p, seen)
        except OSError as e:
            return tr("spot.interrupted", error=C.error_text(e)), "bad"
        if r.size is not None:
            self.done += length
            return tr("spot.wrong_length", want=C.commas(length), now=C.commas(r.size)), "bad"
        if r.more:
            return tr("spot.too_long"), "bad"
        dead = sum(s == C.UNREADABLE for s in r.states.values())
        bad = sum(s != C.OK for s in r.states.values())
        if not bad:
            if r.rc:                                        # only a RAR has an exit code
                return tr("spot.rar_tail_damaged"), "warn"
            return tr("spot.intact_rar" if rar else "spot.intact_raw"), "ok"
        if rar and r.rc == 0:
            return tr("spot.other_version"), "warn"
        said = tr("spot.bad_blocks", count=bad, total=len(r.states))
        if dead:
            return join([said, tr("spot.dead_blocks", count=dead)]), "bad"
        return join([said, tr("spot.maybe_incomplete" if rar else "spot.maybe_other_version")]), "bad"

    def _finish(self):
        self.tracks[0].say(self.conclusion, self.conclusion_level)

    def _report_body(self):
        man = self.man
        return [tr("report.manifest", version=man.version, created=man.created_text(), bytes=C.commas(man.size)),
                tr("report.sources", drives=C.list_text(sorted({C.drive_tag(p) for p in self.source_paths}))), ""] + \
               [tr("report.row", name=a, text=b) for a, b, _ in self.rows]


assert GiB % BLOCK == 0
