# Design

This document is for people who read or change the code. Two rules come before everything else:

1. **Never damage good data.** What cannot be repaired stays byte for byte as it is.
2. **Never say "finished", "intact" or "you can delete" without having verified it.**

## Files

| File | Content |
|---|---|
| `engine/winfile.py` | Unbuffered Windows file access, creating files without overwriting, sparse files, volume labels |
| `engine/common.py` | Constants, the buffer pool, `Worker` (consumer thread), `read_resilient` (smaller reads around bad sectors), `write_all`, `Track` (what the UI shows), `Job` (base of every job, with a watchdog) |
| `engine/manifest.py` | The manifest format, reading and checking it, comparing versions, `Builder` (hashes while the source is read) |
| `engine/check.py` | `FileCheck`: reads a whole file and compares it with a manifest. Check, sync, repair and restore all use this one |
| `engine/sync.py` | Sync. Without targets it only creates a manifest |
| `engine/fill.py` | Shared by repair and restore: recognizes pieces, `Sources`, `_Writer`, `Filler` |
| `engine/repair.py`, `engine/restore.py` | Repair; restore and spot check |
| `engine/split.py` | Making pieces, the `.md5` file, the record of finished pieces, space estimates |
| `engine/rar.py` | Everything about RAR: reading headers, passwords, running the user's `Rar.exe` and `UnRAR.exe` |
| `engine/rescue.py`, `engine/paths.py` | The recovery kit, including the zip of the program; where settings, manifests and logs are kept |
| `i18n/` | `tr()` and one JSON file per language |
| `ui/` | The interface. `runner.py` runs jobs and passes questions on, `pages.py` has the pages, `guide.py` shows `docs/guide.*.md` in a window of its own, `blockmap.py` draws the maps, `selftest.py` is the self-test |
| `qtkit/`, `jobkit/` | Small general-purpose helpers for widgets and for files and processes |
| `recover.py` | Stand-alone recovery script. Standard library only; it imports nothing from this project |

`engine` never imports Qt. A test checks this.

## Rules and where they are enforced

| # | Rule | Where |
|---|---|---|
| 1 | Sources and files being checked are opened read-only | `winfile.RawFile` opens read-only by default. Existing files are opened for writing only in `sync._preflight` (a target, not when comparing only), `repair._work` (the file to repair) and `restore._open` (the `.partial`); besides that, the program reopens only temporary files that it has just made itself. `forbid_outputs` makes sure that no source is also an output, hard links included |
| 2 | What is written to an existing file has been verified and goes to the same offset | Sync: `TargetWorker.process` writes only after comparing at the same offset. Repair and restore: every write with content goes through `Filler.offer()`, which compares the hash with the manifest first. The only exception is rule 2a |
| 2a | Writing zeros never changes content | `fill._Writer._grow`: before writing far ahead, the blocks in between are read first. Zeros are written only where everything is already zero. Its only purpose is to make Windows allocate the space |
| 2b | A block that cannot be rebuilt stays as it is | Follows from 2 and 2a. Changing the length of a file needs the user's consent first |
| 3 | "Finished" and "intact" appear only after all verification has passed | `Worker.run`, `CheckResult.intact` (every block, the size, and BLAKE3 and MD5 of the whole file), `Job.ok()`, `Job.seal()` |
| 4 | An interrupted job can be continued or repeated | Sync compares again. Restore: `_Progress` keeps "written" apart from "read back". Split: a `.partial` is renamed only after verification |
| 5 | Buffers are always returned, except those stuck in a system call | `Pool` counts references; `Filler._take` is the only place where repair and restore borrow and return them |
| 6 | Memory use does not grow with the file | `Pool` is limited to 2 GiB. A manifest needs about 1 MB per TB |
| 7 | Passwords stay in memory, and an unencrypted RAR is never left behind | `PasswordBook`. The password goes to `Rar.exe` through an environment variable and to `UnRAR.exe` through standard input, never on the command line. Every RAR is opened again by a second route, and its first header must be an encryption header |
| 8 | A file that may not be ours is not touched without consent | `restore.partial_state`, `restore._same_file`, `split.Ledger.making`, `split.SplitJob._making`, `CloudList`, `rescue.md5_covers` |
| 9 | Repair never relies on an outdated check | `repair._usable`, then `check.unchanged` (reads the start, the end and all bad blocks again), then once more after opening the file exclusively |
| 9a | If it may be another version, nothing is repaired without consent | `CheckResult.version_doubt`: there is doubt unless the start or the end matches |
| 10 | A piece reported as deletable can really be deleted | `restore._candidates`, `_confirm`, `_prove`, `_can_delete`. All of this must hold: exactly one source of this run has this number in its name (files that cannot be read count too); that very file was read from start to end in this run and every block, its length and its number match the manifest (`PartFile.proved`; for a RAR, the extracted content counts, with nothing after it); and every block of the piece was read back from the new file in this run. A file that was not needed for filling is read in full before anything is said |
| 11 | Error messages on screen and in logs contain no file names or paths | All exceptions go through `common.error_text` |

If no user interface is attached, the answer to every question is "no".

## States and texts

The program never decides anything by looking at a text. States, phases and kinds of jobs are fixed English codes, errors carry a key and parameters (`CopyError.key`, `FileError.winerror`), and texts are only for display.

`tr(key, **params)` returns a `Text`: a string that remembers its key and parameters. `join()` puts whole sentences next to each other. One sentence is one key; sentences are never put together from fragments, because other languages need another word order. `count` selects the plural form.

The engine tests must also pass with every text replaced by meaningless characters: `tests/run_all.py --garbage`.

English is the base and the fallback. A missing key never stops the program.

## Manifest format 1

UTF-8 text, LF line ends, explained in the comments at the top of every manifest.

```
COPYMEND-MANIFEST 1
# comments that explain the format
type: file
created: 2026-01-10T20:15:00+00:00
size: 2000000000000
block_size: 33554432
part_size: 20401094656
blake3: <of the whole file>
md5: <of the whole file>
[parts]
<number> <offset> <length> <blake3> <md5>
[blocks]
<number> <blake3>
[end]
manifest_blake3: <of every byte before this line>
```

- The version ID is the first 8 characters of the whole file's BLAKE3.
- `block_size` is 32 MiB, the unit of checking and repairing. `part_size` is the size of a piece, always a multiple of the block size.
- A manifest whose format number or `type` is unknown was made by a newer version and is not used. `type` exists so that manifests for folders can be added later.

`engine/manifest.py` is the reference if this summary and the code differ.

## RAR

- Each piece is an independent RAR5 archive in store mode with encrypted headers, containing one file called `data.NNN`. That is why pieces extracted by any other tool can be used as sources.
- `Rar.exe` and `UnRAR.exe` must come from the same WinRAR folder and both be 7.23 or later.
- The password variable is `RARINISWITCHES`. With WinRAR 7.30, setting only `RAR` creates an archive that is **not encrypted, without any error**. This is why every archive is checked afterwards.
- UnRAR's exit code 12 can mean a wrong password or a read error. The program therefore verifies passwords itself with the check value in the header.

## Packaging

- `build.py` makes a folder with the exe and `_internal`, and `CopyMend_V1.0_win64.zip` from it. Nothing is unpacked when the program starts.
- `zip_program()` in `engine/rescue.py` makes the zip both for the release and for the recovery kit. The order of the files and their times are fixed, so both are the same byte for byte.
- Only the exe and `_internal` go into the zip, never the settings, manifests and logs next to the exe.
- The self-test of the packaged program opens the zip in the kit and compares every file with the running program.

## Known limits

- Before continuing a restore, at most 8 finished blocks are sampled. Other damage is found when pieces are about to be reported as deletable, or in the final full read. Nothing is called finished before that.
- RAR creates its own output file, so its name cannot be reserved in advance. If another program puts a file with the same name there at the same moment, RAR stops with code 13 and the file is left alone. If that file happens to be a valid RAR, or Cancel is pressed at the same moment, the two cases cannot be told apart.
- Files smaller than 64 MiB are sampled before a sync only if the target has zeros at the end that would be cut off. Otherwise only the size and the difference limit protect against a wrong choice.
- A block that can be read but differs from the manifest may be damaged, or it may be new content. The program cannot tell which, and the modification time proves nothing. It says so, and repairs only after the user has confirmed it.
- When the difference limit is exceeded, the differences found before that have already been written.
- `recover.py` asks Windows to drop a file from the cache before reading it back. If Windows refuses, the data may come from memory instead of the drive. The program itself reads without the cache.
- The tests end the process in the middle of a job. A real power failure has not been tested.

## Tests

```
python tests/run_all.py -j 4                 everything; add part of a file name to run only some
python tests/run_all.py --garbage engine...  with every text replaced by meaningless characters
python tests/run_all.py --no-winrar ...      as if WinRAR were not installed
python tests/run_all.py --patience 5 ...     longer time limits, for a slow computer
python tests/run_all.py --slow-drive 40 ...  as if all files were on one drive with 40 MiB/s
python tests/mutation.py                     removes safety checks one by one; each time a test must fail
python tests/test_random.py                  random damage and random batches; COPYMEND_SEED repeats a run
python tests/perf.py                         speed; run it alone
python tests/real_ui.py FOLDER               opens windows and clicks through the program
```

All tests use generated files. `tests/test_kill.py` ends the process in the middle of a job. `python tools/make_screenshots.py` draws the pictures in `docs/images`. `--no-pictures` leaves out drawing every page, which needs the fonts of a normal Windows installation.

## Releases

A tag such as `v1.0.0` starts `.github/workflows/release.yml`. It stops if the tag is not the version of the program, or if a test fails. The notes are the section of this version in `CHANGELOG.md`, taken out by `tools/release_notes.py`.
