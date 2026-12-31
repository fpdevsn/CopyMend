# SPDX-License-Identifier: GPL-3.0-or-later
"""The user guide inside the program: a window of its own that shows docs/guide.*.md, also while a job is running.

The Markdown files in docs/ are the only place where the text is maintained. Qt reads the Markdown; this file adds a table of
contents, the colors of the theme and links to headings, which Qt's Markdown does not have. Everything is read from the
program's own files. A link to a website is opened by the browser, and only after a click.
"""
import re

from PySide6.QtCore import QRect, QSize, Qt, QUrl
from PySide6.QtGui import QFont, QImage, QKeySequence, QShortcut, QTextBlockFormat, QTextCharFormat, QTextCursor, QTextDocument, \
    QTextFormat, QTextLength, QTextTable
from PySide6.QtWidgets import QTextBrowser, QVBoxLayout, QWidget

import i18n
from engine import paths
from i18n import tr
from qtkit import theme as TH
from qtkit.responsive import fit_rect_to_screens
from qtkit.window import titlebar_follow_theme

from . import look

FOLDER = "docs"
CHINESE, ENGLISH = "guide.zh-TW.md", "guide.en.md"
FILES = {CHINESE: "zh-TW", ENGLISH: "en"}                   # file: language of its text
HEADING = re.compile(r"^(#{1,6}) +(.+?) *$")
PICTURE = re.compile(r"!\[[^\]]*\]\(([^)\s]+)\)")


def file_for(language):
    return CHINESE if language.startswith("zh") else ENGLISH


def pictures():
    """The pictures that the guides show, as paths below FOLDER: these must be packed together with the guides."""
    out = set()
    for name in FILES:
        with open(paths.resource(FOLDER, name), encoding="utf-8") as f:
            out.update(PICTURE.findall(f.read()))
    return sorted(out)


def slug(text):
    """The name that GitHub gives to a heading, so that the same links work here and there."""
    return re.sub(r"[^\w\- ]", "", text.strip().lower()).replace(" ", "-")


def with_contents(text, title):
    """The Markdown text with a table of contents above the first line across the page."""
    items, fenced = [], False
    for line in text.splitlines():
        fenced ^= line.startswith("```")
        m = None if fenced else HEADING.match(line)
        if m and len(m[1]) in (2, 3):
            items.append("%s- [%s](#%s)" % ("  " * (len(m[1]) - 2), m[2], slug(m[2])))
    head, rule, rest = text.partition("\n---\n")
    return "%s\n**%s**\n\n%s\n%s%s" % (head, title, "\n".join(items), rule, rest) if items else text


class GuideView(QTextBrowser):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setOpenLinks(False)
        self.setFrameShape(QTextBrowser.NoFrame)
        self.headings, self.images, self.missing = {}, {}, []

    def loadResource(self, kind, url):                      # noqa: N802
        """Only pictures that were loaded by load(); nothing else is ever fetched."""
        return None

    def load(self, name):
        with open(paths.resource(FOLDER, name), encoding="utf-8") as f:
            text = f.read()
        self.headings, self.images, self.missing = {}, {}, []
        self.setMarkdown(with_contents(text, i18n.tr_in(FILES[name], "help.contents")))
        self._style()
        self._fit_images()
        self.moveCursor(QTextCursor.Start)
        self.verticalScrollBar().setValue(0)

    # ── Style ──
    def _style(self):
        """The colors and distances of the theme. Sizes of headings stay relative to the font of the interface."""
        t, doc = look.THEME, self.document()
        doc.setDocumentMargin(4 * t.space)
        mono = [TH.pick_family(t.mono_fonts), TH.pick_family(t.ui_fonts)]
        in_table = set()
        for frame in doc.rootFrame().childFrames():
            if isinstance(frame, QTextTable):
                in_table.update(self._table(frame, t))
        cursor, block = QTextCursor(doc), doc.begin()
        while block.isValid():
            f, level = QTextBlockFormat(block.blockFormat()), block.blockFormat().headingLevel()
            fence = f.hasProperty(QTextFormat.BlockCodeFence)
            pieces = self._pieces(block)
            if not any(form.isImageFormat() for _, _, form in pieces):       # it would add a third of the picture's height
                f.setLineHeight(135, QTextBlockFormat.ProportionalHeight.value)
            if level:
                self._remember(block)
                f.setTopMargin((0, 0, 5, 3)[min(level, 3)] * t.space)
                f.setBottomMargin(1.5 * t.space)
            elif block.blockNumber() not in in_table:
                f.setTopMargin(0)
                f.setBottomMargin((0.5 if block.textList() else 1.5) * t.space)
            if f.hasProperty(QTextFormat.BlockQuoteLevel):
                f.setLeftMargin(3 * t.space)
                f.setRightMargin(3 * t.space)
                f.setBackground(TH.qcolor(t.surface3))
            if fence:
                f.setBackground(TH.qcolor(t.surface3))
                f.setNonBreakableLines(False)
            cursor.setPosition(block.position())
            cursor.setBlockFormat(f)
            for at, length, form in pieces:
                self._style_piece(cursor, at, length, form, mono, fence, t)
            block = block.next()

    @staticmethod
    def _pieces(block):
        """(position, length, format) of every run of text, read before anything is changed."""
        out, it = [], block.begin()
        while not it.atEnd():
            x = it.fragment()
            out.append((x.position(), x.length(), x.charFormat()))
            it += 1
        return out

    def _style_piece(self, cursor, at, length, form, mono, fence, t):
        new = QTextCharFormat()
        if form.isImageFormat():
            self._remember_image(at, form.toImageFormat())
            return
        if form.isAnchor():
            new.setForeground(TH.qcolor(t.info))
            new.setFontUnderline(False)
        elif form.fontFixedPitch() or fence:
            new.setFontFamilies(mono)
            new.setBackground(TH.qcolor(t.surface3))
        elif form.fontWeight() > QFont.Normal:
            new.setForeground(TH.qcolor(TH.mix(t.text, "#FFFFFF", 0.5)))
        else:
            return
        cursor.setPosition(at)
        cursor.setPosition(at + length, QTextCursor.KeepAnchor)
        cursor.mergeCharFormat(new)

    @staticmethod
    def _table(table, t):
        """Style one table and return the numbers of the blocks in it."""
        f = table.format()
        f.setBorder(1)
        f.setBorderCollapse(True)
        f.setBorderBrush(TH.qcolor(t.border_strong))
        f.setCellPadding(t.space)
        f.setCellSpacing(0)
        f.setTopMargin(t.space)
        f.setBottomMargin(2 * t.space)
        f.setWidth(QTextLength(QTextLength.PercentageLength, 100))
        table.setFormat(f)
        out = []
        for row in range(table.rows()):
            for column in range(table.columns()):
                cell = table.cellAt(row, column)
                if row == 0:
                    look_of = cell.format()
                    look_of.setBackground(TH.qcolor(t.surface3))
                    cell.setFormat(look_of)
                out += range(cell.firstCursorPosition().blockNumber(), cell.lastCursorPosition().blockNumber() + 1)
        return out

    # ── Pictures ──
    def _remember_image(self, at, form):
        name = form.name()
        picture = QImage(paths.resource(FOLDER, *name.split("/")))
        if picture.isNull():
            self.missing.append(name)
        else:
            self.images[at] = (name, picture)

    def _fit_images(self):
        """Never wider than the window, and drawn from the original every time so that they stay sharp."""
        ratio, doc = self.devicePixelRatioF(), self.document()
        room = max(120, self.viewport().width() - 2 * int(doc.documentMargin()) - 2)
        for at, (name, picture) in self.images.items():
            width = min(room, 760, picture.width())
            size = QSize(width, round(picture.height() * width / picture.width()))
            small = picture.scaled(size * ratio, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
            small.setDevicePixelRatio(ratio)
            doc.addResource(QTextDocument.ImageResource.value, QUrl(name), small)
            cursor = QTextCursor(doc)
            cursor.setPosition(at)
            cursor.setPosition(at + 1, QTextCursor.KeepAnchor)
            f = cursor.charFormat().toImageFormat()
            f.setWidth(size.width())
            f.setHeight(size.height())
            cursor.setCharFormat(f)
        # Qt lays out a long text bit by bit. A change in the middle of that leaves the rest without lines: start again
        doc.markContentsDirty(0, doc.characterCount())

    def lay_out(self):
        """Finish the layout of the whole text now. Returns its layout."""
        layout = self.document().documentLayout()
        layout.blockBoundingRect(self.document().lastBlock())
        return layout

    def resizeEvent(self, e):
        super().resizeEvent(e)
        if self.images and e.size().width() != e.oldSize().width():
            self._fit_images()

    # ── Links ──
    def _remember(self, block):
        name, n = slug(block.text()), 0
        while (name if not n else "%s-%d" % (name, n)) in self.headings:
            n += 1
        self.headings[name if not n else "%s-%d" % (name, n)] = block.position()

    def links(self):
        """Every address that something in the text links to."""
        out, block = set(), self.document().begin()
        while block.isValid():
            out.update(form.anchorHref() for _, _, form in self._pieces(block) if form.isAnchor())
            block = block.next()
        return sorted(out)

    def go_to(self, name):
        """Put a heading at the top of the window. False if there is no such heading."""
        at = self.headings.get(name)
        if at is None:
            return False
        top = self.lay_out().blockBoundingRect(self.document().findBlock(at)).top()
        self.verticalScrollBar().setValue(int(top) - look.THEME.space)
        return True


class GuideWindow(QWidget):
    def __init__(self, open_url, language=None):
        """open_url(address) opens a website; it is called only after a click."""
        super().__init__()
        self.open_url, self.name = open_url, None
        self.setWindowTitle(tr("help.open"))
        self.view = GuideView()
        self.view.anchorClicked.connect(self.follow)
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.addWidget(self.view)
        self.setMinimumSize(360, 300)
        self.setGeometry(fit_rect_to_screens(QRect(140, 90, 900, 760)))
        QShortcut(QKeySequence(Qt.Key_Escape), self, self.close)
        self.show_file(file_for(language or i18n.language()))

    def show_file(self, name):
        try:
            self.view.load(name)
        except OSError:
            self.view.setPlainText(tr("help.missing"))
            self.view.headings, self.view.images, self.view.missing = {}, {}, [name]
        self.name = name

    def follow(self, url):
        """A link was clicked: a heading, the other language, or a website. Anything else is ignored."""
        file, name = url.path(), url.fragment(QUrl.FullyDecoded)
        if url.scheme() in ("http", "https"):
            self.open_url(url.toString())
        elif not url.scheme() and (not file or file in FILES):
            if file and file != self.name:
                self.show_file(file)
            if name:
                self.view.go_to(name)

    def problems(self):
        """What a reader would find broken: missing files and pictures, text that is not shown, links that lead nowhere."""
        out = list(self.view.missing)
        if self.isVisible():
            layout, block = self.view.lay_out(), self.view.document().begin()
            while block.isValid():
                if block.text() and layout.blockBoundingRect(block).height() < 1:
                    out.append("not shown: " + block.text())
                block = block.next()
        for link in self.view.links():
            url = QUrl(link)
            if url.scheme() in ("http", "https"):
                continue
            file, name = url.path(), url.fragment(QUrl.FullyDecoded)
            if url.scheme() or (file and file not in FILES) or (name and not file and name not in self.view.headings):
                out.append(link)
        return out

    def showEvent(self, e):
        super().showEvent(e)
        titlebar_follow_theme(self)
