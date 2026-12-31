# Third-party notices

CopyMend itself is `Copyright (C) 2026 fpdevsn`, licensed under [GPL-3.0-or-later](LICENSE).

`CopyMend_V1.0_win64.zip` also contains the components below. Their full license texts are in the [licenses](licenses) folder and can be read in the program under Settings. Versions were taken from the build itself.

| Component | Version | What it is used for | License | License text | Source code |
|---|---|---|---|---|---|
| Qt (Core, Gui, Widgets, Windows platform and style plugins) | 6.12.0 | User interface | LGPL-3.0-only | [LGPL-3.0](licenses/LGPL-3.0.txt), [GPL-3.0](licenses/GPL-3.0.txt) | https://download.qt.io/official_releases/qt/6.12/6.12.0/ |
| Third-party code inside Qt (zlib, PCRE2, FreeType, HarfBuzz, libpng and others) | as listed | Part of Qt | Various permissive licenses | [Qt-third-party](licenses/Qt-third-party.txt) | Part of the Qt source code |
| PySide6 (Essentials) | 6.12.0 | Python bindings for Qt | LGPL-3.0-only | [LGPL-3.0](licenses/LGPL-3.0.txt), [GPL-3.0](licenses/GPL-3.0.txt) | https://code.qt.io/cgit/pyside/pyside-setup.git/tag/?h=v6.12.0 |
| Shiboken6 | 6.12.0 | Python bindings for Qt | LGPL-3.0-only | [LGPL-3.0](licenses/LGPL-3.0.txt), [GPL-3.0](licenses/GPL-3.0.txt) | https://code.qt.io/cgit/pyside/pyside-setup.git/tag/?h=v6.12.0 |
| Python | 3.11.9 | Runs the program | PSF-2.0 | [Python-3.11](licenses/Python-3.11.txt) | https://github.com/python/cpython/tree/v3.11.9 |
| Third-party code inside Python (expat, libffi, zlib and others) | as listed | Part of Python | Various permissive licenses | [Python-third-party](licenses/Python-third-party.txt) | Part of the Python source code |
| bzip2 | 1.0.8 | Part of Python | bzip2-1.0.6 | [bzip2](licenses/bzip2.txt) | https://github.com/python/cpython-source-deps/tree/bzip2-1.0.8 |
| liblzma (XZ Utils) | 5.2.5 | Part of Python | Public domain | [xz-liblzma](licenses/xz-liblzma.txt) | https://github.com/python/cpython-source-deps/tree/xz-5.2.5 |
| OpenSSL (libcrypto) | 3.0.13 | MD5 and SHA functions of Python | Apache-2.0 | [OpenSSL-Apache-2.0](licenses/OpenSSL-Apache-2.0.txt) | https://github.com/openssl/openssl/tree/openssl-3.0.13 |
| blake3 (Python package) | 1.0.12 | BLAKE3 checksums | CC0-1.0 OR Apache-2.0 | [blake3](licenses/blake3.txt) | https://github.com/oconnor663/blake3-py/tree/1.0.12 |
| PyInstaller bootloader and run-time hooks | 6.22.3 | Starts the program | GPL-2.0-or-later with the bootloader exception; run-time hooks Apache-2.0 | [PyInstaller](licenses/PyInstaller.txt) | https://github.com/pyinstaller/pyinstaller/tree/v6.22.3 |
| Microsoft Visual C++ and Universal C runtime | as shipped with Python and Qt | Needed by the components above | Microsoft redistributable components | https://visualstudio.microsoft.com/license-terms/ | Not open source; distributed as permitted by Microsoft |

## Rust crates inside blake3

The blake3 package is a compiled Rust module. These crates are available under the Apache License 2.0, whose text is in [OpenSSL-Apache-2.0](licenses/OpenSSL-Apache-2.0.txt), among other licenses:

arrayvec 0.7.9, blake3 1.8.9, cfg-if 1.0.5, constant_time_eq 0.6.2, cpufeatures 0.3.1, crossbeam-deque 0.8.8, crossbeam-epoch 0.9.21, crossbeam-utils 0.8.23, either 1.19.0, hex 0.4.3, libc 0.2.191, memmap2 0.9.12, once_cell 1.21.4, portable-atomic 1.15.0, pyo3 0.30.1, pyo3-ffi 0.30.1, rayon 1.12.0, rayon-core 1.13.0. Their source code is on https://crates.io/.

## Your rights under the LGPL

Qt, PySide6 and Shiboken6 are used unmodified, as separate libraries. You may replace them with your own modified versions: put compatible library files in place of the ones in the `_internal` folder next to the exe, or install your version in the environment and follow "Build from source" in the [README](README.md) to run or build the program. All of CopyMend's source code is available for this. You may also study how the program works with your version, including by reverse engineering, to debug such changes.

## Not included

WinRAR is not part of CopyMend. If you installed it yourself, CopyMend can use its `Rar.exe` and `UnRAR.exe`, under the license you have for WinRAR. Fonts are not included either; the program uses those of Windows.
