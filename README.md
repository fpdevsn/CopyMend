# CopyMend

**Many backups of one huge file: update them in one run, find damage, and let them repair each other.**

English · [繁體中文](README.zh-TW.md)

![CopyMend](docs/images/sync.png)

CopyMend is a portable Windows app for keeping several backups of one huge file, such as an encrypted container (VeraCrypt, for example), a disk image, a fixed-size virtual disk or a big archive.

The app itself is available in six languages: English, Traditional Chinese, Simplified Chinese, Japanese, Korean and Russian. [Help with translations](CONTRIBUTING.md) is welcome.

## Why I made it

I have one very large file to archive for the long term, with copies on several hard drives and off-site. The trouble was that after even a small change, there were only two ways to update them:

- **Copy the whole file again.** A few dozen megabytes had changed, and terabytes had to be rewritten. Even when I passed it on like a relay, one copy to two and two to four, it still took ages.
- **Mount each copy and sync the files inside.** With many files, just scanning and comparing them is slow. Worse, once each copy has been written to separately, the checksums of the whole files no longer match. A few years later, there is no way to tell which copy has quietly gone bad.

So I made CopyMend. At first it had to do just one thing: **read the source once, write the parts that changed to every drive at the same time, and leave every copy exactly identical.**

With identical copies and a manifest holding the checksum of every block, the rest followed naturally: finding out what is damaged, letting the copies repair each other, and replacing only the pieces that changed in the cloud.

All of this was built for my own backups. I am sharing it for anyone with the same problem.

## What it does

| | |
|---|---|
| **Sync** | Reads the source once, compares up to 12 copies at the same time, and writes only the parts that differ. Then it reads every copy back to confirm the result. With only a source and no target, it just creates a manifest, which you can use later to check or update an off-site copy. |
| **Check** | Reads each copy in full, compares it with the manifest, and shows exactly which blocks are damaged. |
| **Repair** | Rebuilds damaged blocks from an intact copy or from pieces. Two copies damaged in different places can repair each other, so with several copies you usually do not need separate PAR2 files. |
| **Split** | Cuts the file into numbered pieces for cloud storage. After the file changes, you make and replace only the pieces that changed. Plain pieces can be joined with the free 7-Zip, without CopyMend or WinRAR. |
| **Restore** | Builds the full file from another copy or from the pieces. If the drive cannot hold all the pieces, work in batches; the program tells you which pieces you can delete only after reading the batch back. |

Everything is checked against a **manifest**, a plain text file that you can open and read. It holds only the size and the checksums of each block: no file names, no paths and no content.

## Download and quick start

Get `CopyMend_V1.0_win64.zip` from [Releases](../../releases). It needs 64-bit Windows 10 or 11.

1. **Extract the whole zip first**, then run `CopyMend_V1.0.exe` in the extracted folder. Keep the exe and the `_internal` folder next to it together. One does not work without the other.
2. Open **Sync**. Put the up-to-date file in the green box and the other copies in the orange boxes.
3. Run it. **Compare only** is on at every start, so nothing is changed. Check that the amount of difference looks right.
4. If it does, turn **Compare only** off, run it again, and check the direction in the confirmation window.
5. Once or twice a year, run **Check** on every copy.

Replacing pieces in the cloud, updating an off-site copy and recovering from a failed drive are all covered in the [user guide](docs/guide.en.md).

> **Warnings from SmartScreen and antivirus software**
>
> This is a new program without a code signature. It writes to large files and can create encrypted archives, so Windows SmartScreen may show a warning, and antivirus software may block it or report it as malware. Each release lists the SHA-256 of the zip; compare it first. If you are not sure, do not run the exe; run CopyMend [from source](#build-from-source) instead.

## Read this before you use it

**Sync and Repair change files in place.** The green box is only read. The orange boxes are written to.

- **Do not repair your only copy.** Use **Restore** to build a complete file on another drive first, then deal with the old one.
- **Close or unmount the file before you start.**
- **Mount read-only if you only want to look inside.** When an encrypted container or a virtual disk is mounted with write access, Windows may write its own records into it, even if you change nothing. The checksum of the whole file then changes, and a check reports that the copy differs from the manifest. The easiest way to avoid this is to keep every copy set to read-only. See the [guide](docs/guide.en.md#mounting-can-change-the-file).
- **After you change the file, sync first, then repair.** Repairing with an old manifest puts the old content back.
- **If you pick the wrong file:** CopyMend refuses to write if a target has a different size or looks like a different file. It also stops writing to a target when the differences exceed the limit you set, but differences found before that may already have been overwritten.

## Is it the right tool?

| You want to | Use |
|---|---|
| Keep copies of one huge file identical and repairable | CopyMend |
| Sync folders with many files | A folder sync tool such as FreeFileSync |
| Keep version history | A backup tool such as restic or BorgBackup |
| Repair a file when you have only one copy | PAR2, for example MultiPar |

Limits:

- All copies must have the same size, so files that grow, such as dynamic virtual disks, are not supported.
- Every sync reads the whole source and every target. It saves writing, not reading.
- The app itself is Windows only. The recovery script `recover.py` needs nothing but Python 3. It has been tested on Linux with plain pieces, but not yet on macOS.

## Will it still work in ten years?

What worries me most about long-term archiving is that computers will have changed ten years from now, and this program may no longer run. So I designed the **recovery kit**, which can be placed next to every copy. It contains:

- The same program as the download, and its complete source code.
- The manifests. Each one explains its own format at the top.
- A restore guide for people who have never used this program.
- `recover.py`, which rebuilds the file from plain pieces with nothing but Python 3. For RAR pieces it also needs UnRAR or 7-Zip.

Even if none of this works anymore, the copies are still ordinary files, and plain pieces can be joined with `copy /b`, `cat` or 7-Zip.

## Encrypted pieces and privacy

Plain pieces are not encrypted by CopyMend. If your file is not already encrypted and the pieces go to a cloud service, choose encrypted RAR pieces, which also get recovery records. This needs your own copy of WinRAR 7.23 or later, both to create the pieces and to read them back. Without WinRAR you can still extract the pieces with 7-Zip and restore from the result. The password is kept in memory only. If you lose it, the pieces cannot be opened.

CopyMend does not connect to the internet, does not write to the registry, and keeps its settings, manifests and logs in the same folder as the exe.

## Build from source

You need 64-bit Python 3.11 on Windows.

```
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python main.py
.venv\Scripts\python tests\run_all.py
```

To build the program folder and the zip:

```
.venv\Scripts\pip install -r requirements-build.txt
.venv\Scripts\python build.py
```

[docs/design.md](docs/design.md) describes the code and the rules it must never break.

## How it is made

I decide what it has to do, plan the features and test the results. The code is written by AI.

Because this program changes files that matter, it is tested hard: files are damaged at random, the program is killed in the middle of a job, and safety checks are removed on purpose to prove that a test then fails. All of these tests are in the [tests](tests) folder, and you can run them yourself.

Bug reports are welcome, and so are translation fixes: every language except Traditional Chinese was translated with AI. This is a personal project, so replies may take a while.

## Support

CopyMend is free. If it saved you a weekend of copying, you can buy me a coffee:

[![Support me on Ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/fpdevsn)

Donations do not unlock features or priority support.

## License

[GPL-3.0-or-later](LICENSE). You may use, study, share and change CopyMend. If you distribute it, changed or not, you must provide the source code under the same license.

It comes with no warranty, so test it first on copies you can afford to lose. Third-party licenses are in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
