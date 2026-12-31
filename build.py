# SPDX-License-Identifier: GPL-3.0-or-later
"""Package the program into a folder (the exe and _internal) and a zip of that folder, next to this script.

PyInstaller's folder mode was chosen: the program starts at once, runs from a read-only drive and unpacks nothing when it
starts. The zip is what gets released; the recovery kit makes the very same zip from the running program.

Usage: python build.py [OUTPUT_FOLDER]
"""
import hashlib
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
sys.dont_write_bytecode = True
os.environ["QT_QPA_PLATFORM"] = "offscreen"                 # only used to draw the icon; no window is opened
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

import i18n                                                 # noqa: E402
from engine import rescue                                   # noqa: E402
from engine.common import NAME, VERSION                     # noqa: E402

WORK = os.path.join(ROOT, "build")
NUMS = (tuple(int(x) for x in VERSION.strip("V").split(".")) + (0, 0, 0))[:4]
NUMBER = ".".join(map(str, NUMS[:3]))

VERSION_INFO = """VSVersionInfo(
  ffi=FixedFileInfo(filevers=%r, prodvers=%r, mask=0x3f, flags=0x0, OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
  kids=[StringFileInfo([StringTable('040904B0', [
      StringStruct('ProductName', '%s'), StringStruct('FileDescription', '%s'),
      StringStruct('LegalCopyright', 'Copyright (C) 2026 fpdevsn. GPL-3.0-or-later'),
      StringStruct('FileVersion', '%s'), StringStruct('ProductVersion', '%s'),
      StringStruct('OriginalFilename', '%s')])]),
    VarFileInfo([VarStruct('Translation', [0x0409, 1200])])])
""" % (NUMS, NUMS, NAME, NAME, NUMBER, NUMBER, rescue.EXE_NAME)

UNUSED = ["PySide6.QtNetwork", "PySide6.QtQml", "PySide6.QtQuick", "PySide6.QtOpenGL", "PySide6.QtSvg", "PySide6.QtPdf",
          "PySide6.QtDBus", "PySide6.QtTest", "tkinter", "unittest", "pydoc", "numpy", "setuptools", "pkg_resources", "ssl", "_ssl"]

# Qt files that PyInstaller adds but this program never loads. Everything is drawn by the CPU with Qt Widgets, icons are
# drawn by code, and there is no network access. Compared in lower case with the path inside the package.
DROP = ("opengl32sw.dll", "d3dcompiler_47.dll", "libegl.dll", "libglesv2.dll", "qt6network.dll", "qt6svg.dll", "qt6pdf.dll",
        "qt6opengl.dll", "qt6qml.dll", "qt6quick.dll", "qt6dbus.dll", "qt6virtualkeyboard.dll", "qt6qmlmodels.dll", "qt6qmlmeta.dll",
        "qt6qmlworkerscript.dll")
DROP_FOLDERS = ("/plugins/imageformats/", "/plugins/iconengines/", "/plugins/tls/", "/plugins/networkinformation/",
                "/plugins/generic/", "/plugins/platforminputcontexts/", "/translations/",
                "/api-ms-win-", "/ucrtbase.dll")            # parts of Windows 10 and 11; packed or not depending on the computer
KEEP_PLATFORMS = ("qwindows.dll", "qoffscreen.dll")         # the normal one, and one for tests without a screen

SPEC = """
a = Analysis([%(main)r], pathex=[%(root)r], datas=%(data)r, excludes=%(unused)r)
drop, folders, platforms = %(drop)r, %(folders)r, %(platforms)r


def keep(entry):
    n = "/" + entry[0].replace("\\\\", "/").lower()
    if "/plugins/platforms/" in n:
        return n.endswith(platforms)
    return not n.endswith(drop) and not any(x in n for x in folders)


a.binaries, a.datas = [x for x in a.binaries if keep(x)], [x for x in a.datas if keep(x)]
exe = EXE(PYZ(a.pure), a.scripts, exclude_binaries=True, name=%(name)r, icon=%(icon)r, version=%(version)r, console=False,
          upx=False)
COLLECT(exe, a.binaries, a.datas, name=%(name)r, upx=False)
"""


def data_files():
    """(file, folder inside the package): texts, licences, the user guide and what goes into the recovery kit."""
    out = [(os.path.join(ROOT, n), ".") for n in (rescue.SCRIPT, "LICENSE", "THIRD_PARTY_NOTICES.md")]
    out += [(os.path.join(i18n.FOLDER, c + ".json"), os.path.relpath(i18n.FOLDER, ROOT)) for c in i18n.CODES]
    from ui import guide
    names = [*guide.FILES, *guide.pictures()]                # the user guide, shown inside the program
    out += [(os.path.join(ROOT, guide.FOLDER, n), os.path.dirname(guide.FOLDER + "/" + n)) for n in names]
    folder = os.path.join(ROOT, "licenses")
    return out + [(os.path.join(folder, n), "licenses") for n in sorted(os.listdir(folder))]


def main(out_folder=ROOT):
    folder = os.path.join(os.path.abspath(out_folder), rescue.PROGRAM)
    out = [os.path.join(folder, n) for n in (rescue.EXE_NAME, rescue.INTERNAL)]
    zipped = os.path.join(os.path.dirname(folder), rescue.PROGRAM_ZIP)
    # A failed build must not leave older files that look new. Only what a build makes is removed: somebody may have used
    # the program in this folder, and then their manifests are next to the exe.
    for p in out + [zipped]:
        if os.path.isdir(p):
            shutil.rmtree(p)
        elif os.path.exists(p):
            os.remove(p)
    shutil.rmtree(WORK, ignore_errors=True)
    os.makedirs(WORK)
    ico, ver, src, spec = (os.path.join(WORK, n) for n in ("app.ico", "version.txt", rescue.SOURCE_ZIP, "app.spec"))
    from ui import look
    look.create_app()
    look.write_ico(ico)
    with open(ver, "w", encoding="utf-8") as f:
        f.write(VERSION_INFO)
    with open(src, "wb") as f:
        f.write(rescue.build_source_zip())
    with open(spec, "w", encoding="utf-8") as f:
        f.write(SPEC % dict(main=os.path.join(ROOT, "main.py"), root=ROOT, data=data_files() + [(src, ".")], unused=UNUSED, drop=DROP,
                            folders=DROP_FOLDERS, platforms=KEEP_PLATFORMS, name=rescue.PROGRAM, icon=ico, version=ver))
    made = os.path.join(WORK, "dist")
    r = subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--distpath", made,
                        "--workpath", WORK, "--log-level", "WARN", spec], cwd=ROOT)
    new = [os.path.join(made, rescue.PROGRAM, os.path.basename(p)) for p in out]
    if r.returncode or not os.path.isfile(new[0]) or not os.path.isdir(new[1]):
        shutil.rmtree(WORK, ignore_errors=True)
        print("The build FAILED")
        return 1
    os.makedirs(folder, exist_ok=True)
    for a, b in zip(new, out):
        shutil.move(a, b)
    shutil.rmtree(WORK, ignore_errors=True)
    data = rescue.zip_program(*out)
    with open(zipped, "wb") as f:
        f.write(data)
    print("Built %s: %s bytes, SHA-256 %s" % (rescue.PROGRAM_ZIP, format(len(data), ","), hashlib.sha256(data).hexdigest()))
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
