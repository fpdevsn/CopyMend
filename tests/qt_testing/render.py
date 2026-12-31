# SPDX-License-Identifier: GPL-3.0-or-later
"""
qt_testing.render: offscreen rendering (real Windows platform and real fonts; nothing appears on the user's screen)
================================================================
How:
  - The window gets WA_DontShowOnScreen and screenshots use the widget's own grab() (the screen is not captured,
    so the user can keep using the computer)
  - Chosen scaling: QT_SCALE_FACTOR = target scale / current primary screen scale, set before creating
    QApplication (prepare_scale)
    One new process per scale (run_targets starts them for you)
    Do not use QT_ENABLE_HIGHDPI_SCALING=0 (style padding grows with the real DPI but text does not, so the
    picture is completely distorted)
    Do not verify layout on the offscreen platform (no fonts, so every text width is wrong)
  - Target sizes are client area sizes: TARGETS has three built-in screen setups (customisable)

Writing a render script (one process per target size):
    import sys
    from qt_testing.render import RenderSession
    S = RenderSession.from_argv(sys.argv)        # argv[1] = target name, argv[2] = output folder
    from qtkit import theme; theme.set_theme(my_theme)
    win = MyMainWindow(); S.show(win)
    S.shot(win, "01_home")                       # screenshot and layout check (includes an open in-window dialog)
    S.finish()                                   # print the layout check summary and exit (exit code 1 on problems)
Driver (e.g. automated tests):
    from qt_testing.render import run_targets
    results = run_targets("render_home.py", "output_folder")
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

__all__ = ["Target", "TARGETS", "target", "primary_scale", "prepare_scale", "show_offscreen", "pump", "grab",
           "hard_exit", "RenderSession", "TargetResult", "run_targets", "SUMMARY_RE"]


@dataclass(frozen=True)
class Target:
    name: str
    width: int       # client area logical width
    height: int      # client area logical height
    scale: float     # screen scaling (1.75 = 175%)


TARGETS: Tuple[Target, ...] = (
    Target("1280x660@300", 1280, 660, 3.0),     # wide but short, strongly scaled
    Target("640x1040@175", 640, 1040, 1.75),    # portrait
    Target("600x1180@100", 600, 1180, 1.0),     # narrow, not scaled
)
SUMMARY_RE = re.compile(r"==== layout check (\S+): (\d+) pictures, (\d+) problems ====")


def target(name: str, targets: Sequence[Target] = TARGETS) -> Target:
    for t in targets:
        if t.name == name:
            return t
    m = re.match(r"^(\d+)x(\d+)@(\d+)$", name)
    if m:
        return Target(name, int(m.group(1)), int(m.group(2)), int(m.group(3)) / 100.0)
    raise KeyError(f"unknown target size: {name} (write WIDTHxHEIGHT@PERCENT, for example 640x1040@175)")


def primary_scale() -> float:
    """Current primary screen scale (1.0 = 100%); leaves the process DPI setting alone (only this thread is
    switched temporarily)"""
    if sys.platform != "win32":
        return 1.0
    try:
        import ctypes
        from ctypes import wintypes

        u32 = ctypes.windll.user32
        sh = ctypes.windll.shcore
        u32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        u32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        old = u32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))      # temporarily PER_MONITOR_AWARE_V2
        try:
            u32.MonitorFromPoint.restype = ctypes.c_void_p
            u32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
            mon = u32.MonitorFromPoint(wintypes.POINT(0, 0), 1)            # MONITOR_DEFAULTTOPRIMARY
            sh.GetDpiForMonitor.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.POINTER(ctypes.c_uint),
                                            ctypes.POINTER(ctypes.c_uint)]
            sh.GetDpiForMonitor.restype = ctypes.c_long
            dx, dy = ctypes.c_uint(96), ctypes.c_uint(96)
            if sh.GetDpiForMonitor(ctypes.c_void_p(mon), 0, ctypes.byref(dx), ctypes.byref(dy)) == 0:
                return max(1.0, dx.value / 96.0)
        finally:
            if old:
                u32.SetThreadDpiAwarenessContext(ctypes.c_void_p(old))
    except Exception:
        pass
    return 1.0


def prepare_scale(scale: float) -> float:
    """Call before creating QApplication: real Windows platform, scaled to scale. Returns the current primary scale"""
    sys_scale = primary_scale()
    os.environ.pop("QT_QPA_PLATFORM", None)
    os.environ.pop("QT_ENABLE_HIGHDPI_SCALING", None)
    os.environ["QT_SCALE_FACTOR"] = repr(float(scale) / sys_scale)
    return sys_scale


def pump(ms: int = 40, rounds: int = 4) -> None:
    from PySide6.QtCore import QCoreApplication
    from PySide6.QtTest import QTest

    app = QCoreApplication.instance()
    for _ in range(rounds):
        if app is not None:
            app.processEvents()
        QTest.qWait(ms)


def show_offscreen(win, width: int, height: int) -> None:
    """Show the window at the given logical size (WA_DontShowOnScreen: it does not appear on screen)"""
    from PySide6.QtCore import Qt

    win.setAttribute(Qt.WA_DontShowOnScreen, True)
    win.resize(width, height)
    win.show()
    pump()
    if win.width() != width or win.height() != height:
        win.resize(width, height)
        pump()


def grab(widget, path) -> str:
    """Save a PNG using the widget's own grab() (the screen is not captured); creates missing folders"""
    pump(30, 3)
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    widget.grab().save(str(p), "PNG")
    return str(p)


def hard_exit(code: int) -> None:
    """
    End this process at once with exit code guaranteed to be code. Windows uses TerminateProcess:
    os._exit still lets DLLs clean up, and after many windows with background threads it sometimes ends with
    0xC0000005 and is mistaken for a failure.
    """
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:
        pass
    if sys.platform == "win32":
        try:
            import ctypes

            k32 = ctypes.windll.kernel32
            k32.GetCurrentProcess.restype = ctypes.c_void_p
            k32.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
            k32.TerminateProcess(k32.GetCurrentProcess(), int(code) & 0xFFFFFFFF)
        except Exception:
            pass
    os._exit(code)


class RenderSession:
    """
    Common flow of one render script (one target size): set scaling, create QApplication, screenshot and check
    layout one by one, then print a summary.
    app_factory: function creating the QApplication (default QApplication([name])); passing the program's own
    create_app keeps fonts and event filters the same.
    """

    def __init__(self, target_obj: Target, out_dir, app_factory=None, prefix: str = ""):
        self.target = target_obj
        self.out = Path(out_dir) / target_obj.name
        self.prefix = prefix
        self.n_shots = 0
        self.problems: List[str] = []
        self.notes: List[str] = []
        self.sys_scale = prepare_scale(target_obj.scale)
        if app_factory is None:
            from PySide6.QtWidgets import QApplication

            self.app = QApplication.instance() or QApplication(["qtkit-render"])
        else:
            self.app = app_factory()
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    @classmethod
    def from_argv(cls, argv: Sequence[str], targets: Sequence[Target] = TARGETS, app_factory=None,
                  default_out: Optional[str] = None) -> "RenderSession":
        if len(argv) < 2:
            raise SystemExit("usage: <script> <target size> <output folder>")
        out = argv[2] if len(argv) > 2 else (default_out or ".")
        return cls(target(argv[1], targets), out, app_factory)

    @property
    def width(self) -> int:
        return self.target.width

    @property
    def height(self) -> int:
        return self.target.height

    def show(self, win) -> None:
        show_offscreen(win, self.target.width, self.target.height)
        dpr = win.devicePixelRatioF()
        if abs(dpr - self.target.scale) > 0.02:
            self.notes.append(f"wrong scale: wanted {self.target.scale}, got {dpr:.3f}")
            print(f"  [note] {self.target.name}: window scale {dpr:.3f} instead of {self.target.scale}", flush=True)

    def shot(self, win, state: str, check: bool = True, ignore: Sequence = (), root=None) -> List[str]:
        """Save a screenshot as <out>/<target>/<prefix><state>.png; check also runs the layout check
        (root defaults to the topmost in-window dialog, else the whole window)"""
        from .layoutcheck import layout_problems

        pump()
        self.n_shots += 1
        grab(win, self.out / f"{self.prefix}{state}.png")
        if not check:
            return []
        if root is None:
            try:
                from qtkit.overlay import top_dialog

                dlg = top_dialog(win)
            except Exception:
                dlg = None
            root = dlg if dlg is not None else win
        probs = layout_problems(root, ignore)
        for p in probs:
            print(f"  [layout] {self.target.name} | {state} | {p}", flush=True)
        self.problems += [f"{state} | {p}" for p in probs]
        return probs

    def finish(self) -> None:
        print(f"==== layout check {self.target.name}: {self.n_shots} pictures, {len(self.problems)} problems ====", flush=True)
        hard_exit(1 if self.problems else 0)


@dataclass
class TargetResult:
    target: Target
    ok: bool
    shots: int
    problems: List[str]
    output: str
    returncode: int


def run_targets(script, out_dir, targets: Sequence[Target] = TARGETS, timeout: float = 300.0,
                python: Optional[str] = None, extra_args: Sequence[str] = (), env: Optional[dict] = None,
                cwd: Optional[str] = None) -> List[TargetResult]:
    """Run the render script in one process per target size (arguments: <target name> <output folder> [extra_args]),
    each with a time limit"""
    out_dir = str(Path(out_dir))
    e = dict(os.environ if env is None else env)
    e.update(PYTHONUTF8="1", PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1", PYTHONDONTWRITEBYTECODE="1")
    e.pop("QT_QPA_PLATFORM", None)
    e.pop("QT_SCALE_FACTOR", None)
    results: List[TargetResult] = []
    for t in targets:
        try:
            cp = subprocess.run([python or sys.executable, "-B", str(script), t.name, out_dir, *extra_args],
                                cwd=cwd, env=e, capture_output=True, timeout=timeout)
            text = cp.stdout.decode("utf-8", "replace") + "\n" + cp.stderr.decode("utf-8", "replace")
            rc = cp.returncode
        except subprocess.TimeoutExpired as ex:
            text = (ex.stdout or b"").decode("utf-8", "replace") + "\n(timed out)"
            rc = -1
        m = SUMMARY_RE.search(text)
        probs = [ln.strip() for ln in text.splitlines() if "[layout]" in ln]
        shots = int(m.group(2)) if m else 0
        ok = bool(m) and rc == 0 and int(m.group(3)) == 0 and shots > 0
        results.append(TargetResult(t, ok, shots, probs, text, rc))
    return results
