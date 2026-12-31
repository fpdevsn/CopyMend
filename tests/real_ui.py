# SPDX-License-Identifier: GPL-3.0-or-later
"""Test with real windows: they appear on the screen and are clicked automatically, so start it only when nobody is
working on the computer. run_all.py does not run this one.

Mouse messages are sent with PostMessage to its own window (the user's cursor does not move), and dialogs are
also clicked with the mouse. Screenshots capture only its own window.
Usage: real_ui.py <folder for output screenshots> [language]
"""
import os
import shutil
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
from PySide6.QtCore import QEvent, QMimeData, QPoint, QPointF, Qt, QUrl      # noqa: E402
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QKeyEvent                              # noqa: E402

from qtkit.overlay import top_dialog                                         # noqa: E402
from qt_testing import realcheck as RC                                    # noqa: E402
from qt_testing.mouse import post_click                                   # noqa: E402
import i18n                                                                  # noqa: E402
from engine import split as S                                                # noqa: E402
from ui import look, pages, selftest                                         # noqa: E402

OUT = os.path.abspath(sys.argv[1])
os.makedirs(OUT, exist_ok=True)
D = os.path.join(ROOT, "test_tmp", "real")
shutil.rmtree(D, ignore_errors=True)
os.makedirs(D)
st = RC.session_state()
print("Desktop: " + st.describe())
if not st.visible:
    sys.exit(2)
i18n.use(sys.argv[2] if len(sys.argv) > 2 else i18n.BASE)
app = look.create_app()
wd = RC.Watchdog(60).start()
bad, shots = [], [0]


def pump(ms):
    end = time.time() + ms / 1000
    while True:
        app.processEvents()
        wd.beat()
        if time.time() >= end:
            return
        time.sleep(0.004)


def until(fn, what, limit=60):
    end = time.time() + limit
    while not fn():
        pump(10)
        assert time.time() < end, "took too long: " + what


def check(name, ok, more=""):
    print("  %s  %s%s" % ("passed" if ok else "FAILED", name, "" if ok else ": " + str(more)))
    if not ok:
        bad.append(name)


def click(w):
    """Like a person: scroll it into view first, then click the centre."""
    page = T.w.page()
    if page.isAncestorOf(w):
        page.scroll.ensureWidgetVisible(w, 0, 20)
        pump(60)
    assert w.isVisible() and w.isEnabled(), "cannot be clicked: " + (w.text() if hasattr(w, "text") else str(w))
    c = QPoint(w.width() // 2, w.height() // 2)
    top = w.window()
    hit = top.childAt(w.mapTo(top, c))
    assert hit is w or w.isAncestorOf(hit), "covered by another widget"
    post_click(w, c, pump, 120)


def shot(name):
    shots[0] += 1
    wd.step("screenshot " + name)
    T.w.repaint()
    pump(80)
    check("screenshot " + name, RC.print_window(T.w, os.path.join(OUT, "%02d_%s.png" % (shots[0], name))))


def nav(key):
    if T.w.side.isVisible():
        click(T.w.nav[key])
    else:
        T.w.go(key)
        pump(100)
    assert T.w.page() is T.w.pages[key], "the page did not change"


def drop(widget, paths):
    m = QMimeData()
    m.setUrls([QUrl.fromLocalFile(p) for p in paths])
    e = QDragEnterEvent(QPointF(5, 5).toPoint(), Qt.CopyAction, m, Qt.LeftButton, Qt.NoModifier)
    app.sendEvent(widget, e)
    check("files can be dropped here", e.isAccepted())
    e = QDropEvent(QPointF(5, 5), Qt.CopyAction, m, Qt.LeftButton, Qt.NoModifier, QEvent.Drop)
    app.sendEvent(widget, e)
    pump(150)


def dialog(fn, name, press):
    """fn opens a dialog (nested loop). Once it appears, take a screenshot and click press ('ok' or 'cancel')."""
    from PySide6.QtCore import QTimer
    got = []

    def look_for():
        d = top_dialog(T.w) or app.activeModalWidget()
        if d is None:
            if time.time() < end:
                QTimer.singleShot(50, look_for)
            return
        got.append(d)
        pump(250)
        shot("dialog_" + name)
        b = d.ok_button if press == "ok" else d.cancel_button
        post_click(b, QPoint(b.width() // 2, b.height() // 2), pump, 100)

    end = time.time() + 15
    QTimer.singleShot(150, look_for)
    fn()
    until(lambda: got and top_dialog(T.w) is None, "dialog " + name, 15)


def run_job(during=None, ok_dialog=None, cancel=False):
    got = []
    T.w.runner.ended.connect(got.append)
    pump(120)
    ok, why = T.w.page().ready()
    assert ok, "cannot start: " + why
    if ok_dialog:
        dialog(lambda: click(T.w.bar.go), ok_dialog, "ok")
    else:
        click(T.w.bar.go)
    if during or cancel:
        until(lambda: got or (T.w.runner.busy and T.w.runner.job.done > 0), "start", 30)
        pump(250)
        if during and not got:
            shot(during)
        if cancel and not got:
            click(T.w.bar.stop)
    until(lambda: got, "finish", 120)
    T.w.runner.ended.disconnect(got.append)
    pump(250)
    return got[0]


T = selftest._Tester(app, D)
pages.GiB = 64 * selftest.MB
T.w.hide()
del T.w.confirm_paths                                                     # restore the real dialog that actually appears
T.w.runner.ask = T.w.answer
T.w.setAttribute(Qt.WA_DontShowOnScreen, False)
T.w.show()
T.w.raise_()
pump(500)
G = 1024 * selftest.MB


def layout():
    for n, name in enumerate(RC.screens_in_test_order(), 1):
        s = RC.find_screen(name)
        for width in (1280, 600):
            wd.step("screen %d" % n)
            RC.place_on_screen(T.w, name, width, 1000, beat=wd.beat)
            pump(200)
            diff = RC.native_matches_qt(T.w)
            tag = "screen%d_%d%%_width%d" % (n, s.devicePixelRatio() * 100, T.w.width())
            check("window size matches the real pixels " + tag, not diff, diff)
            check("inside the screen " + tag, s.availableGeometry().adjusted(-8, -8, 8, 8).contains(T.w.geometry()), T.w.geometry())
            nav("sync")
            shot(tag)


def window_ops():
    big = max(app.screens(), key=lambda s: s.availableGeometry().width()).name()
    RC.place_on_screen(T.w, big, 1180, 620, beat=wd.beat)
    before = T.w.geometry()
    T.w.showMaximized()
    pump(500)
    diff = RC.native_matches_qt(T.w)
    check("complete when maximized", not diff, diff)
    shot("maximized")
    T.w.showNormal()
    pump(500)
    check("back to the old size", abs(T.w.width() - before.width()) <= 2 and abs(T.w.height() - before.height()) <= 2, T.w.geometry())
    T.w.showMinimized()
    pump(400)
    T.w.showNormal()
    pump(400)
    shot("minimized_and_back")


def all_pages():
    for cls in pages.PAGES:
        nav(cls.KEY)
        pump(200)
        shot("empty_" + cls.KEY)


def sync():
    T.write("source.bin", T.data)
    d = bytearray(T.data)
    d[70 * selftest.MB] ^= 1
    d[-1] ^= 1
    for n in ("second_copy.bin", "third_copy.bin"):
        T.write(n, d)
    nav("sync")
    p = T.w.pages["sync"]
    check("compare only is on at start", p.dry.isChecked())
    drop(p.src, [T.p("source.bin"), T.p("second_copy.bin"), T.p("third_copy.bin")])
    check("three files dropped, the first is the source", p.src.path() == T.p("source.bin") and len(p.dst.paths()) == 2, p.dst.paths())
    p.part.setValue(1)
    shot("sync_compare_only")
    j = run_job()
    check("compare only: differences found", j.conclusion.key == "sync.compare_different", j.conclusion)
    shot("sync_compare_result")
    click(p.dry)
    check("the switch reacts to the mouse", not p.dry.isChecked())
    dialog(lambda: click(T.w.bar.go), "sync_confirm_back", "cancel")
    check("Back does not start anything", not T.w.runner.busy)
    with open(T.p("second_copy.bin"), "rb") as f:
        check("Back leaves the file unchanged", f.read() == bytes(d))
    j = run_job("sync_running", "sync_confirm")
    check("sync finished", j.ok(), j.report())
    T.same("second_copy.bin")
    T.same("third_copy.bin")
    shot("sync_done")


def check_repair():
    T._hurt()
    nav("check")
    p = T.w.pages["check"]
    p.files.set_paths([T.p("source.bin"), T.p("second_copy.bin")])
    j = run_job("check_running")
    check("check finds the damaged block", [len(r.damaged) for r in j.results()] == [0, 1])
    shot("check_damaged")
    click(p.result.actions.flow.itemAt(0).widget())
    check("one click leads to the Repair page", T.w.page() is T.w.pages["repair"])
    shot("repair_filled_in")
    j = run_job(None, "repair_confirm")
    check("repair finished", j.ok(), j.report())
    T.same("second_copy.bin")
    shot("repair_done")


NAME = "backup_測試A1"                                                     # typed one character at a time, non-ASCII included
RAR = bool(T.w.tools.rar)
FILE = NAME + (".%03d.rar" if RAR else ".%03d")


def split_restore():
    nav("split")
    p = T.w.pages["split"]
    p.copy.set_path(T.p("second_copy.bin"))
    p.out.set_path(T._dir("cloud"))
    e = p.name
    e.setFocus()
    e.clear()
    for ch in NAME:
        app.sendEvent(e, QKeyEvent(QEvent.KeyPress, 0, Qt.NoModifier, ch))
        pump(20)
    check("the name can be typed", e.text() == NAME, e.text())
    if RAR:
        p.fmt.set_value(S.RAR, True)
        T._password(p.pw)
    else:
        print("  SKIPPED  RAR pieces: no usable WinRAR; direct split is used")
    pump(150)
    shot("split_filled_in")
    j = run_job("split_running")
    check("split finished", j.ok() and j.made == [1, 2, 3], j.report())
    shot("split_done")
    nav("restore")
    p = T.w.pages["restore"]
    p.mode.set_value("full", True)
    p.src.set_paths([T.p("cloud")])
    p.out.set_path(T.p("restored.bin"))
    j = run_job("restore_running")
    check("restore finished", j.ok(), j.report())
    T.same("restored.bin")
    check("the verification line is complete", j.tracks[0].verified == 1.0, j.tracks[0].verified)
    shot("restore_done")


def batches():
    """A .partial of unknown origin is asked about first; in batched restore, delete only what is reported deletable."""
    nav("restore")
    p = T.w.pages["restore"]
    part, away = T.p("restored2.bin.partial"), T.p(FILE % 3)
    with open(part, "wb") as f:
        f.write(b"my own file")
    p.out.set_path(T.p("restored2.bin"))
    pump(150)
    shot("restore_unknown_partial")
    dialog(lambda: click(T.w.bar.go), "unknown_partial_back", "cancel")
    until(lambda: not T.w.runner.busy, "stop", 30)
    with open(part, "rb") as f:
        check("Back leaves the .partial unchanged", f.read() == b"my own file")
    os.remove(part)
    os.rename(T.p("cloud", FILE % 3), away)
    p.out.set_path(T.p("restored2.bin"))
    pump(150)
    j = run_job(None, "pieces_missing")
    said = j.conclusion.find("restore.deletable")
    check("this batch: pieces 1 and 2 can be deleted", j.deletable == [1, 2] and said and said.params["pieces"].nums == (1, 2), j.report())
    shot("restore_batch_done")
    for n in j.deletable:
        os.remove(T.p("cloud", FILE % n))
    os.rename(away, T.p("cloud", FILE % 3))
    j = run_job()
    check("finished after the second batch", j.ok(), j.report())
    T.same("restored2.bin")
    shot("restore_batches_finished")


def cancel_close():
    with open(T.p("big.bin"), "wb") as f:                                   # big enough to leave time to act midway
        f.truncate(6 * G)
    nav("sync")
    s = T.w.pages["sync"]
    s.dst.set_paths([])
    s.src.set_path(T.p("big.bin"))
    s.part.setValue(100)
    j = run_job("manifest_running", cancel=True)
    check("cancelled: never says finished", j.cancelled and not j.ok(), j.conclusion)
    shot("cancelled")
    click(T.w.bar.go)
    until(lambda: T.w.runner.busy and T.w.runner.job.done > 0, "start again", 30)
    nav("check")
    shot("other_page_while_running")
    click(T.w.bar.back)
    check("back to the running page", T.w.page() is s)
    dialog(T.w.close, "close_keep_working", "cancel")
    check("Keep working does not close", T.w.isVisible() and T.w.runner.busy)
    dialog(T.w.close, "close_stop", "ok")
    until(lambda: not T.w.isVisible(), "close", 30)
    check("stopped and closed", not T.w.runner.busy)


def reopen():
    from engine import paths
    from ui.window import create_window
    g = T.w.geometry()
    T.w = create_window(paths.Store(T.p("program_data")))
    T.w.show()
    pump(500)
    check("reopens at the last position and size", (T.w.geometry().topLeft() - g.topLeft()).manhattanLength() <= 4
          and abs(T.w.width() - g.width()) <= 2, (g, T.w.geometry()))
    check("reopens with the latest manifest", T.w.model.man is not None)
    nav("check")
    shot("reopened")
    T.w.close()


for title, fn in (("Screens and widths", layout), ("Window operations", window_ops), ("Every page", all_pages), ("Sync", sync),
                  ("Check and repair", check_repair), ("Split and restore", split_restore), ("Restore in batches", batches),
                  ("Cancel and close", cancel_close), ("Reopen", reopen)):
    print(title)
    wd.step(title)
    try:
        fn()
    except Exception as e:                                                  # noqa: BLE001
        import traceback
        traceback.print_exc(file=sys.stdout)
        bad.append("%s: %s" % (title, e))
        if T.w.runner.busy:
            T.w.runner.cancel()
            until(lambda: not T.w.runner.busy, "stop", 60)
print("Result: %s, %d screenshots" % ("all passed" if not bad else "%d FAILED: %s" % (len(bad), bad), shots[0]))
wd.stop()
if T.w.isVisible() and not T.w.runner.busy:
    T.w.close()
shutil.rmtree(D, ignore_errors=True)
RC.hard_exit(1 if bad else 0)
