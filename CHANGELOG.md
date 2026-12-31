# Changelog

This file follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses [Semantic Versioning](https://semver.org/).

## [1.0.0] - 2026-12-31

First public release.

### Added

- **Sync**: reads the source once, compares up to 12 copies at the same time and writes only the parts that differ, then reads every copy back.
- **Check**: reads copies in full against a manifest and shows which blocks are damaged.
- **Repair**: rebuilds damaged blocks from other copies or from pieces. Blocks that cannot be rebuilt are left unchanged.
- **Split**: cuts a file into numbered pieces, plain or as encrypted RAR (needs your own WinRAR 7.23 or later). Can make only the pieces that changed.
- **Restore**: builds the complete file from a copy or from pieces, in batches if needed, and checks pieces without restoring.
- **Recovery kit**: puts the program (the same zip as the download), its source code, the manifests, a guide and a stand-alone recovery script next to every copy.
- The download is a zip with the program folder. Extract all of it, then run the exe; nothing is installed.
- A plain text manifest format that explains itself.
- User interface in English, Traditional Chinese, Simplified Chinese, Japanese, Korean and Russian.
- The user guide is inside the program, in a window that can stay open while a job is running (English and Traditional Chinese).
- "Compare only" is on at every start, so the first run never changes a file.
