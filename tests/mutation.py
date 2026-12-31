# SPDX-License-Identifier: GPL-3.0-or-later
"""Mutation testing: remove one safeguard at a time (only in a copy in a temp folder) and confirm a test really fails.

Usage: python tests\\mutation.py [PART_OF_A_NAME ...]    Every item should be reported as caught.
"""
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

from limits import patient

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TEMP = os.path.join(ROOT, "test_tmp")
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ONLY = sys.argv[1:]                                         # parts of names; nothing = all

MUTANTS = [
    ("compare the hash before writing", "engine/fill.py",
     "and blake3(b.view[:b.length], max_threads=4).digest() == self.man.blocks[i])", "and True)",
     "test_check_repair.py", ["Repair.test_never_writes_bad_source_data", "Repair.test_next_source_when_same_block_bad"]),
    ("say done only after verifying (sync)", "engine/common.py",
     "not self.job.stopping() and self.finish() and self.alive_ok and not self.job.stopping():",
     "(self.finish() or True) and self.alive_ok:",
     "test_sync.py", ["Sync.test_14_cancel_in_verify", "Sync.test_15_cancel_in_full_check"]),
    ("say done only after verifying (repair)", "engine/repair.py", "                if r2.intact:", "                if True:",
     "test_check_repair.py", ["Repair.test_full_check_decides"]),
    ("refuse a target that is another file", "engine/sync.py", "            if n < len(spots) * self.MIN_SAME:", "            if False:",
     "test_sync.py", ["Sync.test_04_wrong_file_refused"]),
    ("cut off the tail only if it is all zeros", "engine/common.py", "    return not any(b.view[size - start:actual - start])", "    return True",
     "test_sync.py", ["Manifests.test_tail_not_zero_refused"]),
    # A drive that does not answer, and cancelling
    ("give up a drive that does not answer", "engine/common.py", "if s and now - s > self.IO_TIMEOUT:", "if False:",
     "test_sync.py", ["Sync.test_09_target_hangs"]),
    ("a drive that answers too late is not written to", "engine/sync.py", "return self.abandoned or self.job.fatal is not None",
     "return False", "test_repair_guards.py", ["AfterWatchdog.test_sync_target_no_resize_after_abandon"]),
    ("stop reading when cancelled", "engine/sync.py", "b = j.pool.get(j.stopping)", "b = j.pool.get(lambda: False)",
     "test_sync.py", ["Sync.test_12_cancel"]),
    # Filling, repair, restore and split safeguards
    ("read back before zero padding", "engine/fill.py", "blank = winfile.memequal(self._now.addr, self._zero.addr, n)", "blank = True",
     "test_repair_guards.py", ["Padding.test_bad_tail_block_is_not_zeroed", "Padding.test_truncated_file"]),
    ("reread before using a check result", "engine/repair.py", "same = unchanged(f, r, self, self.stopping)", "same = True",
     "test_repair_guards.py", ["KnownResult.test_changed_damage_is_checked_again"]),
    ("confirm again after opening for writing", "engine/repair.py", " or not unchanged(f, r, self, self.stopping, again=True):", ":",
     "test_repair_guards.py", ["KnownResult.test_swapped_before_open_same_time"]),
    ("confirm each batch by rereading", "engine/restore.py", "            if state == C.OK:\n                prog.checked.add(i)\n",
     "            if True:\n                prog.checked.add(i)\n",
     "test_restore_guards.py", ["BatchConfirm.test_lying_write_is_caught_in_the_same_batch"]),
    ("ask about an unknown .partial (restore)", "engine/restore.py", '    return ("other" if state == "other" else "ask"), prog',
     '    return ("other" if state == "other" else "resume"), prog', "test_restore_guards.py", ["UnknownPartial.test_unknown_partial_is_not_touched"]),
    ("ask about an unknown .partial (split)", "engine/split.py", 'if not self.ledger.making(fn + ".partial"):', "if False:",
     "test_split_records.py", ["SelfReview.test_unknown_partial_is_not_deleted"]),
    # Version check, re-reading and file ownership safeguards
    ("ask when both ends are unreadable too", "engine/check.py", 'return "other" if self.other_version else "unsure"',
     'return "other" if self.other_version else ""', "test_repair_guards.py",
     ["VersionDoubt.test_every_combination", "VersionDoubt.test_known_result_asks_too"]),
    ("reread before calling a piece deletable", "engine/restore.py", "                todo |= blocks\n", "                self._read_back |= blocks\n",
     "test_restore_guards.py", ["RereadBeforeDelete.test_damaged_after_it_was_confirmed",
                                "RereadBeforeDelete.test_cancel_in_the_middle"]),
    ("sample before resuming", "engine/restore.py", "                if self._same_file(f):", "                if True:",
     "test_restore_guards.py", ["ResumeSampling.test_replaced_by_another_file", "ResumeSampling.test_damaged_but_no_part_file"]),
    ("confirm unreadable blocks again too", "engine/check.py", "                continue\n            return False\n",
     "                continue\n            continue\n", "test_repair_guards.py", ["VersionDoubt.test_unreadable_block_becomes_readable"]),
    ("only a piece file that was read is deletable", "engine/restore.py", "for p in good if p.proved and self._sure(p.index)})",
     "for p in good if self._sure(p.index)})", "test_restore_guards.py",
     ["OnlyWhatWasRead.test_part_already_there_and_a_file_of_another_version", "OnlyWhatWasRead.test_unrelated_small_file",
      "OnlyWhatWasRead.test_right_file_without_a_number_and_a_wrong_one_with_it"]),
    ("sample before cutting off the end of a small file", "engine/sync.py", "self._sample(files if self.size >= 64 * MiB else longer)",
     "self._sample(files if self.size >= 64 * MiB else [])", "test_sync.py", ["SmallTail.test_another_file_is_not_cut"]),
    ("a number with several files is not deletable", "engine/restore.py", " and p.number not in sources.several]", "]",
     "test_restore_guards.py", ["SameNumber.test_one_of_them_is_wrong"]),
    ("do not delete a .partial of somebody else", "engine/split.py", "                if self._making:\n", "                if True:\n",
     "test_split_guards.py", ["OnlyOwnFiles.test_raw"]),
    # RAR safeguards
    ("no WinRAR: stop before creating anything", "engine/restore.py", "        sources.need_tool()\n", "",
     "test_rar.py", ["NoWinRar.test_restore_from_rar_only"]),
    ("a RAR that cannot be opened is not intact", "engine/restore.py", 'return tr("spot.no_tool"), "warn"',
     'return tr("spot.intact_rar"), "ok"', "test_rar.py", ["NoWinRar.test_spot_check_does_not_call_them_good"]),
    # Recovery kit
    ("only the program goes into its zip", "engine/rescue.py", "os.walk(internal, onerror=fail)", "os.walk(os.path.dirname(exe), onerror=fail)",
     "test_recovery_kit.py", ["Rescue.test_program_zip_holds_only_the_program", "Rescue.test_kit_of_the_packaged_program"]),
    ("the program zip has fixed times", "engine/rescue.py", "(1980, 1, 1, 0, 0, 0)", "zipfile.ZipInfo.from_file(p).date_time",
     "test_recovery_kit.py", ["Rescue.test_program_zip_is_always_the_same"]),
    ("no zip without _internal", "engine/rescue.py", "        raise e  ", "        return  ",
     "test_recovery_kit.py", ["Rescue.test_program_without_its_folder_is_refused"]),
    # A manifest of a newer version must not be used
    ("refuse another manifest type", "engine/manifest.py", 'if kind and kind != "type: " + TYPE:', "if False:",
     "test_manifest.py", ["T.test_newer_formats_are_refused_clearly"]),
]


def run(k):
    name, path, old, new, test, picks = MUTANTS[k]
    d = os.path.join(TEMP, "mutant%d" % k)
    shutil.rmtree(d, ignore_errors=True)
    for x in ("engine", "jobkit", "i18n", "tests"):
        shutil.copytree(os.path.join(ROOT, x), os.path.join(d, x), ignore=shutil.ignore_patterns("__pycache__", "test_tmp"))
    p = os.path.join(d, path)
    with open(p, encoding="utf-8") as f:
        s = f.read()
    assert s.count(old) == 1, (name, s.count(old))
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(s.replace(old, new))
    rows = []
    for t in picks:
        r = subprocess.run([sys.executable, os.path.join(d, "tests", test), t], capture_output=True, timeout=patient(200))
        out = (r.stdout + r.stderr).decode("utf-8", "replace")
        caught = r.returncode != 0 and "FAIL" in out and "ERROR" not in out
        why = next((x for x in out.splitlines() if x.startswith("AssertionError")), "")[:110]
        rows.append((caught, "%s | %s: %s  %s" % (name, t, "caught" if caught else "NOT CAUGHT!", why)))
    shutil.rmtree(d, ignore_errors=True)
    return rows


with ThreadPoolExecutor(6) as pool:
    rows = [x for r in pool.map(run, [k for k, m in enumerate(MUTANTS) if not ONLY or any(x in m[0] for x in ONLY)]) for x in r]
for _, text in rows:
    print(text)
sys.exit(0 if all(ok for ok, _ in rows) else 1)
