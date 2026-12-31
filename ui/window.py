# SPDX-License-Identifier: GPL-3.0-or-later
"""Main window: page switching, the progress and Start button at the bottom, state shared by the pages."""
import os

from PySide6.QtCore import QRect, QSize, Qt, QTimer
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import (QButtonGroup, QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel, QPushButton, QSizePolicy,
                               QStackedWidget, QVBoxLayout, QWidget)

import i18n
from engine import common as C
from engine import paths
from engine import rar as R
from i18n import join, tr
from qtkit import theme as TH
from qtkit.icons import multi_icon
from qtkit.overlay import ConfirmDialog, confirm, inform, show_menu
from qtkit.responsive import Breakpoints, ResponsiveController, ScreenWatcher, fit_rect_to_screens
from qtkit.widgets import ElideLabel, Segmented, ThinProgress
from qtkit.window import set_app_title, titlebar_follow_theme

from . import look
from .guide import GuideWindow
from .pages import PAGES, PathsDialog, SettingsPage
from .parts import Bus, ManifestModel, button, label, paint_level
from .runner import Runner

NAME, VERSION = C.NAME, C.VERSION


def page_name(key):
    return tr("page." + key)


def sentences(text):
    """The single sentences of a joined text, in order."""
    return [y for p in text.parts for y in sentences(p)] if getattr(text, "parts", ()) else [text]


class StatusLine(ElideLabel):
    """The line at the bottom. It shows a verdict in full or, if there is no room, only a pointer to the full result.
    A part of it would mislead: "1 file is intact" without "2 files are damaged", or a sentence that lost its "not"."""
    verdict = None

    def setText(self, text):                                # noqa: N802
        self.verdict = None
        super().setText(text)

    def set_verdict(self, text):
        self.verdict = text
        self._choose()

    def _choose(self):
        shown = join(sentences(self.verdict))               # in one line
        if self.fontMetrics().horizontalAdvance(shown) > self.width() - 4:
            shown = tr("bar.see_result")
        if shown != self.full_text():
            super().setText(shown)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.verdict is not None:
            self._choose()


class Bar(QFrame):
    """Bottom bar: progress and conclusion, plus the current page's Start button. Always visible."""

    def __init__(self, win):
        super().__init__()
        self.setObjectName("bar")
        self.win = win
        h = QHBoxLayout(self)
        h.setContentsMargins(12, 8, 12, 8)
        h.setSpacing(12)
        self.percent = label("", name="percent")
        self.percent.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.percent.setFixedWidth(self.percent.fontMetrics().horizontalAdvance("100.0%") * 2)
        v = QVBoxLayout()
        v.setSpacing(4)
        self.text = StatusLine("")
        self.progress = ThinProgress()
        self.stats = ElideLabel("")
        self.stats.setObjectName("mono")
        for w in (self.text, self.progress, self.stats):
            v.addWidget(w)
        self.go = button("", win.start, "primary")
        self.stop = button(tr("button.cancel"), win.cancel)
        self.back = button("", win.show_running)
        h.addWidget(self.percent)
        h.addLayout(v, 1)
        for b in (self.back, self.stop, self.go):
            b.setMinimumHeight(38)
            h.addWidget(b)
        self.go.setMinimumWidth(116)

    def refresh(self):
        r, page = self.win.runner, self.win.page()
        busy = r.busy
        self.percent.setVisible(busy)
        self.progress.setVisible(busy)
        self.stats.setVisible(busy)
        self.stop.setVisible(busy)
        self.back.setVisible(busy and page is not r.page)
        self.go.setVisible(not busy and bool(page.start_text()))
        if busy:
            self.back.setText(tr("bar.back_to", page=page_name(r.page.KEY)))
            return
        ok, why = page.ready()
        self.go.setText(page.start_text())
        self.go.setEnabled(ok)
        if page.final:
            self.text.set_verdict(page.final[0])
        else:
            self.text.setText(why)
        paint_level(self.text, page.final[1] if page.final else "dim")

    def tick(self, job):
        p = min(1.0, job.done / job.total) if job.total else 0.0
        self.percent.setText("%.1f%%" % (int(p * 1000) / 10))   # round down: never 100% before done
        self.progress.set_value(p)
        self.progress.set_indeterminate(not job.total)
        self.text.setText(tr("bar.cancelling") if job.cancelled else join(
            [tr("bar.doing", kind=tr("kind." + job.KIND), phase=tr("phase." + job.phase)), job.detail], "gap"))
        paint_level(self.text, "warn" if job.cancelled else "info")
        self.stats.setText(self.win.runner.stats() or tr("bar.estimating"))
        self.stop.setEnabled(not job.cancelled)


class MainWindow(QWidget):
    def __init__(self, store=None, tools=None, book=None):
        super().__init__()
        self.store = store or paths.Store()
        self.book, self.bus = book or R.PasswordBook(), Bus()
        self.model = ManifestModel(self.store)
        self.tools = tools or self._make_tools(self.store.settings.get("rar") or None)
        self.runner = Runner(self.answer)
        self._closing, self.guide = False, None

        self.side = QFrame()
        self.side.setObjectName("side")

        sv = QVBoxLayout(self.side)
        sv.setContentsMargins(0, 12, 0, 10)
        sv.setSpacing(2)
        brand = label(NAME, name="brand")
        brand.setContentsMargins(15, 0, 0, 8)
        sv.addWidget(brand)
        self.top = QFrame()
        self.top.setObjectName("navTop")
        tv = QVBoxLayout(self.top)
        tv.setContentsMargins(12, 8, 12, 8)
        self.stack = QStackedWidget()
        self.pages, self.nav, group = {}, {}, QButtonGroup(self)
        for k, cls in enumerate(PAGES):
            if k == 5:
                sv.addStretch(1)            # five main functions above, recovery kit and settings below
            p = cls(self)
            p.state.connect(self._page_state)
            self.pages[cls.KEY] = p
            self.stack.addWidget(p)
            b = QPushButton(page_name(cls.KEY))
            b.setProperty("nav", "1")
            b.setCheckable(True)
            b.setIcon(multi_icon("nav_" + cls.KEY, 17, look.THEME.text))
            b.setIconSize(QSize(17, 17))
            b.clicked.connect(lambda _=False, key=cls.KEY: self.go(key))
            group.addButton(b)
            self.nav[cls.KEY] = b
            sv.addWidget(b)
        self.help = self._side_button(tr("help.open"), "guide")
        self.help.clicked.connect(lambda _=False: self.show_guide())
        sv.addWidget(self.help)
        self.lang = self._language_button()                 # always at the bottom, so it can be found in any language
        sv.addWidget(self.lang)
        self.side.setFixedWidth(self._side_width(brand))
        self.seg = Segmented([(c.KEY, page_name(c.KEY)) for c in PAGES])
        self.seg.changed.connect(self.go)
        self.lang_top = self._language_button()             # the narrow layout has no sidebar
        self.lang_top.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        tv.addWidget(self.seg)
        tv.addWidget(self.lang_top, 0, Qt.AlignRight)
        tv.setSpacing(4)
        self.bar = Bar(self)
        right = QVBoxLayout()
        right.setSpacing(0)
        for w in (self.top, self.stack, self.bar):
            right.addWidget(w, 1 if w is self.stack else 0)
        h = QHBoxLayout(self)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        h.addWidget(self.side)
        h.addLayout(right, 1)

        self.runner.started.connect(self._started)
        self.runner.ticked.connect(self._ticked)
        self.runner.ended.connect(self._ended)
        self.go("sync")
        self.model.load_newest()
        self.setMinimumSize(420, 420)
        self.resize(1180, 760)
        self._place()
        self.ctrl = ResponsiveController(self, Breakpoints(900, 760, 900))
        self.ctrl.register(self)
        self.watch = ScreenWatcher(self)

    @staticmethod
    def _side_button(text, icon):
        """A button that looks like the entries of the sidebar but opens something instead of switching pages."""
        b = QPushButton(text)
        b.setProperty("nav", "1")
        b.setIcon(multi_icon("nav_" + icon, 17, look.THEME.text))
        b.setIconSize(QSize(17, 17))
        return b

    # ── User guide ──
    def show_guide(self):
        """Open the guide in a window of its own, or bring it to the front. It can stay open while a job is running."""
        if self.guide is None:
            self.guide = GuideWindow(SettingsPage.open_url)
            if self.testAttribute(Qt.WA_DontShowOnScreen):
                self.guide.setAttribute(Qt.WA_DontShowOnScreen, True)
        if self.guide.isMinimized():
            self.guide.showNormal()
        self.guide.show()
        self.guide.raise_()
        self.guide.activateWindow()
        return self.guide

    def close_guide(self):
        """The guide never outlives the main window: the program would keep running without one."""
        guide, self.guide = self.guide, None
        if guide is not None:
            guide.close()
            guide.deleteLater()

    # ── Language ──
    def _language_button(self):
        b = self._side_button(dict(i18n.LANGUAGES)[i18n.language()], "language")
        b.setAccessibleName("Language")     # always English: must be found by someone who is in the wrong language
        b.clicked.connect(lambda _=False, x=b: self.language_menu(x))
        return b

    def _side_width(self, brand):
        """Wide enough for the longest entry in this language, also when it is selected and therefore bold."""
        f = TH.ui_font(look.THEME, 1.08, True)
        text = max(QFontMetrics(f).horizontalAdvance(b.text()) for b in [*self.nav.values(), self.help, self.lang])
        return max(158, text + 17 + 46, brand.sizeHint().width() + 15)

    def language_menu(self, anchor):
        if not self.runner.busy:
            show_menu(anchor, [(name, lambda c=code: self.switch_language(c)) for code, name in i18n.LANGUAGES])

    def switch_language(self, code):
        """Rebuild the window in another language at once. What was filled in, the passwords and the manifest move over;
        nothing can be running, because the menu is disabled then."""
        if self.runner.busy or code == i18n.language():
            return None
        key, zoomed, area = self.page().KEY, self.isMaximized(), self.geometry()
        self.store.set("lang", look.set_language(code))
        w = create_window(self.store, None, self.book)
        w.confirm_paths = self.__dict__.get("confirm_paths", w.confirm_paths)
        for k, p in w.pages.items():
            p.carry(self.pages[k])
        if self.model.path:
            w.model.use(self.model.man, self.model.path) if self.model.man else w.model.load(self.model.path)
        for p in w.pages.values():
            p.update_info()                                 # the bottom bar asks the page at once, before its timer runs
        w.go(key)
        w.setGeometry(area)
        if self.isVisible():
            if self.testAttribute(Qt.WA_DontShowOnScreen):
                w.setAttribute(Qt.WA_DontShowOnScreen, True)
            w.showMaximized() if zoomed else w.show()       # shown before the old one goes, so the program never has none
        if self.guide is not None and self.guide.isVisible():
            w.show_guide().setGeometry(self.guide.geometry())
            w.activateWindow()
        self.close_guide()
        self.hide()
        self.deleteLater()
        return w

    # ── Window ──
    def _place(self):
        g = self.store.settings.get("geometry")
        if isinstance(g, list) and len(g) == 4 and all(isinstance(x, int) for x in g):
            self.setGeometry(fit_rect_to_screens(QRect(*g)))
        else:
            self.setGeometry(fit_rect_to_screens(QRect(60, 60, 1180, 760)))

    def apply_layout(self, mode):
        self.side.setVisible(mode.is_wide)
        self.top.setVisible(not mode.is_wide)
        for p in self.pages.values():
            p.apply_layout(mode)

    def showEvent(self, e):
        super().showEvent(e)
        titlebar_follow_theme(self)

    def after_show(self):
        """Done after the window appears: if the folder next to the exe is not writable, ask the user where to keep
        manifests and logs."""
        if not self.store.base:
            self.need_store(tr("store.ask_at_start"))

    def closeEvent(self, e):
        if self.runner.busy:
            e.ignore()
            if not self._closing and confirm(self, tr("close.title"), join([tr("close.ask"), tr("close.safe")], "para"),
                                             tr("close.stop"), tr("close.keep"), True):
                self._closing = True
                self.runner.cancel()
                if not self.runner.busy:                    # the job finished while we were asking
                    QTimer.singleShot(0, self.close)
            return
        if not self.isMaximized():
            g = self.geometry()
            self.store.set("geometry", [g.x(), g.y(), g.width(), g.height()])
        self.book.clear()
        self.close_guide()
        e.accept()

    # ── Pages ──
    def page(self):
        return self.stack.currentWidget()

    def go(self, key):
        self.stack.setCurrentWidget(self.pages[key])
        self.nav[key].setChecked(True)
        self.seg.set_value(key)
        self.pages[key].update_soon()
        self.bar.refresh()

    def _page_state(self):
        if self.sender() is self.page() and not self.runner.busy:
            self.bar.refresh()

    def show_running(self):
        if self.runner.busy:
            self.go(self.runner.page.KEY)

    def go_repair(self, result, sources):
        self.pages["repair"].fill(result, sources)
        self.go("repair")

    # ── Jobs ──
    def start(self):
        if self.runner.busy:
            return
        page = self.page()
        page.update_info()
        ok, why = page.ready()
        self.bar.refresh()
        if not ok:
            return
        job = page.make()
        if job is not None:
            self.runner.start(job, page)

    def cancel(self):
        self.runner.cancel()

    def _started(self, job):
        self.runner.page.begin(job)
        self._lock_language(True)
        for p in self.pages.values():       # other pages stay viewable, but only one job runs at a time
            p.update_soon()
        self.bar.refresh()
        self.bar.tick(job)

    def _lock_language(self, on):
        for b in (self.lang, self.lang_top, self.pages["gear"].lang):
            b.setEnabled(not on)

    def _ticked(self, job):
        self.runner.page.tick(job)
        self.bar.tick(job)

    def _ended(self, job):
        page = self.runner.page
        page.end(job, self.store.write_record(job))
        self._lock_language(False)
        self.bar.refresh()
        if self._closing:
            QTimer.singleShot(0, self.close)

    # ── Prompts ──
    def answer(self, kind, title, text):
        """A question from the engine. For dangerous actions the default button is Back."""
        ok = {"danger": tr("button.understood"), "info": tr("button.do_available")}.get(kind) or tr("button.continue")
        return confirm(self, title, text, ok, tr("button.back"), kind == "danger")

    def confirm_paths(self, title, text, groups, ok_text, danger=False):
        d = PathsDialog(self, title, text, groups, ok_text, danger)
        ok = d.exec() == QDialog.Accepted
        d.deleteLater()
        return ok

    # ── Storage location and tools ──
    def pick_base(self):
        p = QFileDialog.getExistingDirectory(self, tr("store.pick"))
        if not p:
            return False
        try:
            self.store.set_base(os.path.normpath(p))
        except C.CopyError as e:
            inform(self, tr("store.cannot_use"), e.text)
            return False
        self.model.load_newest()
        self.page().refresh()
        return True

    def need_store(self, text=""):
        if self.store.base:
            return True
        return confirm(self, tr("store.ask_title"), text or tr("store.ask"), tr("row.pick_folder"), tr("store.later")) \
            and self.pick_base()

    @staticmethod
    def _make_tools(rar=None):
        return R.RarTools(rar)

    def set_rar(self, path):
        self.tools = self._make_tools(path or None)
        self.store.set("rar", path)

    def note_copies(self, files):
        """Remember the folders of the copies used this session, for the recovery kit page to list.
        In memory only, never saved."""
        for p in files:
            self.pages["rescue"].add_place(os.path.dirname(os.path.abspath(p)))


current = None                              # the window in use; a language change replaces it


def create_window(store=None, tools=None, book=None):
    global current
    w = current = MainWindow(store, tools, book)
    set_app_title(w, NAME, VERSION)
    return w


def choose_language(store):
    """The saved language, or on the first start the one Windows is displayed in."""
    code = store.settings.get("lang")
    return i18n.use(code if code in i18n.CODES else i18n.detect())


assert QLabel and ConfirmDialog
