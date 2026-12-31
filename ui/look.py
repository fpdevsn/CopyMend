# SPDX-License-Identifier: GPL-3.0-or-later
"""Look: theme, colors with fixed meanings, application icon, QApplication setup.

Style: a dark disk-diagnostic instrument panel. Dark slate, almost square corners, thin borders, no shadows,
monospaced numbers.
Colors have fixed meanings throughout the program:
  green = source / intact, orange = will be written / corrected, red = damaged / failed, blue = verification progress,
  gray = not yet read
So the accent color of buttons and other ordinary widgets is a neutral steel gray that does not compete with these five.
"""
import struct

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QApplication

import i18n
from engine import common as C
from i18n import tr
from qtkit import theme as TH
from qtkit.appfilter import install_app_filter
from qtkit.icons import app_icon_from_pngs, register_icon
from qtkit.overlay import TEXTS
from qtkit.responsive import setup_high_dpi

GREEN, ORANGE, RED, BLUE, GRAY = "#3FA77F", "#E0973A", "#F0524A", "#4F9FE8", "#39424D"
LEVELS = {"ok": "#63C79E", "warn": "#EDB25C", "bad": "#FF7E74", "dim": "#97A4B2", "info": "#7DB8F0"}
STATE_COLORS = {C.UNREAD: GRAY, C.OK: GREEN, C.FIXED: ORANGE, C.DIFF: ORANGE, C.MISSING: RED, C.BAD: RED, C.UNREADABLE: RED}

THEME = TH.Theme(
    name="Slate", is_dark=True,
    bg="#14181D", surface1="#0F1317", surface2="#1B2027", surface3="#262D36",
    text="#DDE4EB", text_dim="#97A4B2", text_disabled="#5E6A77",
    border="#2C343E", border_strong="#465260",
    accent="#B9C8D6", on_accent="#11161B", focus="#E6EEF6",
    danger="#D9473F", on_danger="#FFFFFF", warning="#EDB25C", success="#63C79E", info="#7DB8F0",
    selection="#35506B", on_selection="#FFFFFF",
    scrim="#05070A", scrim_opacity=0.62,
    log_bg="#0F1317", log_text="#C9D3DC",
    ansi=("#262D36", "#FF7E74", "#63C79E", "#EDB25C", "#7DB8F0", "#C59BE8", "#6CC5CC", "#C9D3DC",
          "#5E6A77", "#FF9F97", "#8ADDB9", "#F6CB8B", "#A5CFF7", "#D9BCF2", "#97DDE2", "#FFFFFF"),
    ui_fonts=("Segoe UI",),                                 # set_language() puts in the right ones
    mono_fonts=("Cascadia Mono", "Consolas", "Courier New"),
    base_pt=10.0, title_scale=1.25, small_scale=0.9,
    radius_small=2, radius_large=3, border_width=1, button_style="outline", shadow=False,
    space=6, control_h=30, anim_ms=90,
)


FONTS = {
    "en": ("Segoe UI",), "ru": ("Segoe UI",),
    "zh-TW": ("Microsoft JhengHei UI", "Microsoft JhengHei", "Segoe UI"),
    "zh-CN": ("Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI"),
    "ja": ("Yu Gothic UI", "Meiryo UI", "Segoe UI"),
    "ko": ("Malgun Gothic", "Segoe UI"),
}


def set_language(code):
    """Switch the texts, the fonts and the style sheet. Windows already open keep their old texts; build new ones."""
    global THEME
    code = i18n.use(code)
    THEME = THEME.replace(ui_fonts=FONTS[code])
    for k in TEXTS:
        TEXTS[k] = tr("qtkit." + k)
    app = QApplication.instance()
    if app is not None:
        TH.set_theme(THEME)
        app.setPalette(TH.make_palette(THEME))
        app.setFont(TH.ui_font(THEME))
        app.setStyleSheet(TH.base_qss(THEME) + extra_qss(THEME))
    return code


def extra_qss(t):
    """This program's own styles, on top of the theme's general ones."""
    # Digits in the monospaced font; other scripts in the interface font of this language, not in whatever font Windows
    # would fall back to (that may show Chinese forms of characters in a Japanese or Korean sentence)
    mono = '%s","%s' % (TH.pick_family(t.mono_fonts), TH.pick_family(t.ui_fonts))
    box = lambda name, color, bg: (
        '#%s { background:%s; border:1px solid %s; border-left:4px solid %s; border-radius:%dpx; }\n'
        '#%s QLabel[boxTitle="1"] { color:%s; font-size:%.1fpt; font-weight:700; }\n'
        % (name, bg, TH.mix(t.border, color, 0.55), color, t.radius_large, name, TH.mix(color, "#FFFFFF", 0.18), t.base_pt * 1.1))
    return "".join([
        'QPushButton[qtkitKind="primary"] { background:%s; color:%s; }\n' % (t.accent, t.on_accent),
        'QPushButton[qtkitKind="primary"]:hover { background:%s; }\n' % TH.mix(t.accent, "#FFFFFF", 0.25),
        'QPushButton[qtkitKind="primary"]:disabled { background:%s; color:%s; border:1px solid %s; }\n'
        % (t.surface2, t.text_disabled, t.border),
        box("boxRead", GREEN, TH.mix(t.bg, GREEN, 0.07)), box("boxWrite", ORANGE, TH.mix(t.bg, ORANGE, 0.07)),
        box("boxPlain", t.border_strong, t.surface2),
        '#boxPlain QLabel[boxTitle="1"] { color:%s; }\n' % t.text,
        "#row { background:%s; border:1px solid %s; border-radius:%dpx; }\n" % (t.surface2, t.border, t.radius_large),
        "#side { background:%s; border:0; border-right:1px solid %s; }\n" % (t.surface1, t.border),
        "#bar { background:%s; border:0; border-top:1px solid %s; }\n" % (t.surface1, t.border),
        "#navTop { background:%s; border:0; border-bottom:1px solid %s; }\n" % (t.surface1, t.border),
        'QPushButton[nav="1"] { background:transparent; border:0; border-left:3px solid transparent; border-radius:0;'
        ' text-align:left; padding:7px 12px; font-size:%.1fpt; color:%s; }\n' % (t.base_pt * 1.08, t.text_dim),
        'QPushButton[nav="1"]:hover { background:%s; color:%s; }\n' % (t.surface2, t.text),
        'QPushButton[nav="1"]:checked { background:%s; color:%s; border-left:3px solid %s; font-weight:700; }\n'
        % (t.surface3, t.text, t.accent),
        'QPushButton[nav="1"]:focus { background:%s; color:%s; }\n' % (t.surface2, t.text),
        "#brand { font-family:\"%s\"; font-size:%.1fpt; font-weight:700; letter-spacing:1px; }\n" % (mono, t.base_pt * 1.15),
        "#head { font-size:%.1fpt; font-weight:700; }\n" % (t.base_pt * 1.12),
        '#mono, QLabel[mono="1"] { font-family:"%s"; }\n' % mono,
        '#percent { font-family:"%s"; font-size:%.1fpt; font-weight:700; }\n' % (mono, t.base_pt * 1.7),
        "QPushButton[small=\"1\"] { padding:3px 9px; min-height:16px; }\n",
    ])


# ───────────────────────── Icons (original, drawn in code) ─────────────────────────

def paint_app_icon(g, s):
    """A green bar on top (the source), an orange and gray bar below (the compared copy, one block being corrected),
    and a downward arrow between them."""
    g.setRenderHint(QPainter.Antialiasing, s >= 32)
    u = s / 16.0
    px = lambda v: round(v * u)
    rect = lambda x, y, w, h, c: g.fillRect(px(x), px(y), max(1, px(x + w) - px(x)), max(1, px(y + h) - px(y)), QColor(c))
    g.setPen(Qt.NoPen)
    g.setBrush(QColor("#1B2027"))
    g.drawRoundedRect(QRectF(0, 0, s, s), 2.2 * u, 2.2 * u)
    rect(2, 2.5, 12, 3, "#4FC296")
    for k, c in enumerate(("#5B6876", "#F0A23F", "#5B6876")):
        rect(2 + 4.25 * k, 10.5, 3.5, 3, c)
    rect(7.25, 5.5, 1.5, 2.5, "#DDE4EB")                    # arrow shaft
    for k in range(3):                                      # arrowhead (stacked bars, clear even when small)
        rect(5.25 + k, 7.2 + k * 0.85, 5.5 - 2 * k, 0.9, "#DDE4EB")


def icon_png(size):
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    g = QPainter(pm)
    paint_app_icon(g, size)
    g.end()
    data = QByteArray()
    buf = QBuffer(data)
    buf.open(QIODevice.WriteOnly)
    pm.save(buf, "PNG")
    return bytes(data)


ICON_SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)


def app_icon() -> QIcon:
    return app_icon_from_pngs({s: icon_png(s) for s in ICON_SIZES})


def write_ico(path):
    """For packaging: save the same icon as an .ico file (every size is a PNG)."""
    pngs = [(s, icon_png(s)) for s in ICON_SIZES]
    head, off = struct.pack("<HHH", 0, 1, len(pngs)), 6 + 16 * len(pngs)
    for s, d in pngs:
        head += struct.pack("<BBBBHHII", s % 256, s % 256, 0, 0, 1, 32, len(d), off)
        off += len(d)
    with open(path, "wb") as f:
        f.write(head + b"".join(d for _, d in pngs))


def _bars(kind):
    """Small navigation icons: different arrangements of a few bars, echoing the block map."""
    def fn(g, s, c):
        u = s / 16.0
        dim = QColor(c)
        dim.setAlphaF(0.4)
        r = lambda x, y, w, h, col=c: g.fillRect(QRectF(x * u, y * u, w * u, h * u), col)
        if kind == "sync":
            r(2, 2, 12, 3)
            r(2, 8, 12, 2.4, dim)
            r(2, 12, 12, 2.4, dim)
        elif kind == "check":
            for k, a in enumerate((1, 1, 0, 1)):
                r(2 + 3.2 * k, 3, 2.4, 10, c if a else dim)
        elif kind == "repair":
            r(2, 6, 4, 4.5, dim)
            r(6.5, 3, 3, 10)
            r(10, 6, 4, 4.5, dim)
        elif kind == "split":
            for k in range(3):
                r(2 + 4.4 * k, 3 + 2 * k, 3.4, 8)
        elif kind == "restore":
            r(2, 2, 3.4, 4, dim)
            r(6.3, 2, 3.4, 4, dim)
            r(10.6, 2, 3.4, 4, dim)
            r(2, 9, 12, 5)
        elif kind == "rescue":
            r(6.5, 2, 3, 12)
            r(2, 6.5, 12, 3)
        elif kind == "guide":                               # an open book
            r(2, 3, 5.4, 10, dim)
            r(8.6, 3, 5.4, 10, dim)
            for k in range(3):
                r(3.2, 4.8 + 2.4 * k, 3, 1.2)
                r(9.8, 4.8 + 2.4 * k, 3, 1.2)
        elif kind == "gear":
            for k in range(3):
                r(2, 3 + 4 * k, 12, 1.6, dim)
                r((9, 4, 8)[k], 2 + 4 * k, 3, 3.6)
    return fn


def _globe(g, s, c):
    """The language menu: a globe, understood without reading any language."""
    u = s / 16.0
    g.setRenderHint(QPainter.Antialiasing, True)
    g.setPen(QPen(QColor(c), 1.2 * u))
    g.setBrush(Qt.NoBrush)
    g.drawEllipse(QRectF(2 * u, 2 * u, 12 * u, 12 * u))
    g.drawEllipse(QRectF(5.2 * u, 2 * u, 5.6 * u, 12 * u))
    g.drawLine(QPointF(2 * u, 8 * u), QPointF(14 * u, 8 * u))


register_icon("nav_language", _globe, replace=True)
for _k in ("sync", "check", "repair", "split", "restore", "rescue", "gear", "guide"):
    register_icon("nav_" + _k, _bars(_k), replace=True)


def create_app(argv=("CopyMend",)):
    if QApplication.instance() is None:
        setup_high_dpi()
    app = QApplication.instance() or QApplication(list(argv))
    app.setStyle("Fusion")
    set_language(i18n.language())
    install_app_filter(tooltips=True, text_menus=True, block_other_menus=True, ime_off_non_text=True, ime_alnum_text=False)
    app.setWindowIcon(app_icon())
    return app
