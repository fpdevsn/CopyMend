# SPDX-License-Identifier: GPL-3.0-or-later
"""
qtkit.theme: the theme (the single source of appearance)
================================================================
Every widget of the package takes colors, fonts, corner radius, borders, density, shadows and animation time from the
"current theme"; no color, font or size is hard-coded in the widgets.

  Theme            the theme (dataclass, keyword arguments only; a missing or malformed field raises ThemeError)
  set_theme(t)     set the current theme; package widgets already created update at once (to switch dark/light at run time)
  current_theme()  the current theme; raises ThemeMissingError if none is set (real programs must set a theme first)
  testing_theme()  neutral theme for tests only (real programs must not use it)
  rgba / qcolor / mix              color math
  ui_font / mono_font / ui_family / mono_family   fonts (the first installed one in the theme's fallback order)
  make_palette(t)  build a QPalette from the theme (the program decides whether to apply it application-wide)
  base_qss(t)      build the style sheet for ordinary widgets (buttons, inputs, scroll bars...) (the program decides)
  button_qss(t, selector, kind)   button style for a selector, following the theme's button style (solid/outline/tint)

This module sets no application-wide style sheet, writes no files and prints nothing.
"""
from __future__ import annotations

import dataclasses
import re
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Sequence, Tuple

__all__ = [
    "Theme", "ThemeError", "ThemeMissingError", "BUTTON_STYLES", "COLOR_FIELDS",
    "set_theme", "current_theme", "has_theme", "clear_theme", "testing_theme",
    "add_theme_listener", "remove_theme_listener",
    "rgba", "qcolor", "mix", "is_color",
    "ui_family", "mono_family", "ui_font", "mono_font", "pick_family",
    "make_palette", "base_qss", "button_qss", "radius", "repolish",
    "surface_color", "paint_shadow", "paint_surface",
]


class ThemeError(ValueError):
    """A theme field is missing or has a bad format"""


class ThemeMissingError(RuntimeError):
    """A package widget was used before any theme was set"""


BUTTON_STYLES = ("solid", "outline", "tint")
_MISSING = object()
_HEX = re.compile(r"^#(?:[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")

COLOR_FIELDS = (
    "bg", "surface1", "surface2", "surface3",
    "text", "text_dim", "text_disabled",
    "border", "border_strong",
    "accent", "on_accent", "focus",
    "danger", "on_danger", "warning", "success", "info",
    "selection", "on_selection", "scrim",
)
_OPTIONAL_COLOR_FIELDS = ("accent_hover", "shadow_color", "log_bg", "log_text")


def _req():
    return field(default=_MISSING)


@dataclass(frozen=True, kw_only=True)
class Theme:
    """
    A theme. All keyword arguments, for example Theme(name="My theme", is_dark=True, bg="#101418", ...).
    Colors are always written "#RRGGBB" (or "#AARRGGBB" with alpha).
    """

    name: str = _req()
    is_dark: bool = _req()
    # ── Colors ──
    bg: str = _req()               # window background
    surface1: str = _req()         # first surface level (panels, input boxes)
    surface2: str = _req()         # second surface level (cards, dialogs)
    surface3: str = _req()         # third surface level (floating panels, menus, tooltips, normal buttons)
    text: str = _req()
    text_dim: str = _req()         # secondary text
    text_disabled: str = _req()    # disabled text
    border: str = _req()
    border_strong: str = _req()    # more visible border (input boxes, outline buttons)
    accent: str = _req()           # accent color (primary buttons, selected segment, switches)
    on_accent: str = _req()        # text on the accent color
    focus: str = _req()            # keyboard focus frame
    danger: str = _req()
    on_danger: str = _req()        # text on the danger color (solid danger buttons)
    warning: str = _req()
    success: str = _req()
    info: str = _req()
    selection: str = _req()        # selection background for lists and text
    on_selection: str = _req()
    scrim: str = _req()            # color of the mask under dialogs (opacity is set separately by scrim_opacity)
    scrim_opacity: float = 0.5
    accent_hover: Optional[str] = None     # accent color on mouse hover; None = derived from accent
    shadow_color: Optional[str] = None     # shadow color; None = black
    log_bg: Optional[str] = None           # log area background; None = surface1
    log_text: Optional[str] = None         # default log text color; None = text
    ansi: Tuple[str, ...] = _req()         # 16 ANSI colors: black red green yellow blue magenta cyan white, then 8 bright
    # ── Fonts ──
    ui_fonts: Tuple[str, ...] = _req()     # fallback order of UI fonts (the first one installed is used)
    mono_fonts: Tuple[str, ...] = _req()   # fallback order of monospace fonts
    base_pt: float = _req()                # base font size (pt)
    title_scale: float = _req()            # title size = base x scale
    small_scale: float = 0.88              # small text = base x scale
    # ── Shape ──
    radius_small: int = _req()             # radius of buttons, inputs, drop-downs (huge = pill, capped at half height)
    radius_large: int = _req()             # corner radius of cards, dialogs, floating panels
    border_width: int = _req()             # border thickness (0 = no border)
    button_style: str = _req()             # "solid" / "outline" / "tint"
    shadow: bool = _req()                  # whether cards, dialogs and floating panels have a shadow
    # ── Density ──
    space: int = _req()                    # spacing unit (logical px); widget padding and gaps are multiples of it
    control_h: int = _req()                # control height (buttons, inputs, drop-downs, list rows)
    # ── Animation ──
    anim_ms: int = _req()                  # duration of switch animations (ms); 0 = no animation

    def __post_init__(self) -> None:
        problems = _validate(self)
        if problems:
            nm = self.name if isinstance(self.name, str) and self.name is not _MISSING else "(no name)"
            raise ThemeError(f"Theme {nm!r} has {len(problems)} problem(s):\n- " + "\n- ".join(problems))
        # unify the types of numeric fields (frozen, so only object.__setattr__ works)
        object.__setattr__(self, "ansi", tuple(self.ansi))
        object.__setattr__(self, "ui_fonts", tuple(self.ui_fonts))
        object.__setattr__(self, "mono_fonts", tuple(self.mono_fonts))

    # ── Derived values ──
    def replace(self, **changes) -> "Theme":
        """Copy with some fields changed (e.g. t.replace(name="Dark", bg=...)); the new theme is validated too"""
        return dataclasses.replace(self, **changes)

    @property
    def accent_hover_color(self) -> str:
        if self.accent_hover:
            return self.accent_hover
        return _hover_of(self.accent, self.is_dark)

    @property
    def shadow_rgb(self) -> str:
        return self.shadow_color or "#000000"

    @property
    def log_bg_color(self) -> str:
        return self.log_bg or self.surface1

    @property
    def log_text_color(self) -> str:
        return self.log_text or self.text

    @property
    def title_pt(self) -> float:
        return round(self.base_pt * self.title_scale, 2)

    @property
    def small_pt(self) -> float:
        return round(self.base_pt * self.small_scale, 2)

    def radius_for(self, height: int, large: bool = False) -> int:
        """Usable corner radius: at most half the height (pill shape)"""
        r = self.radius_large if large else self.radius_small
        return max(0, min(int(r), max(0, int(height) // 2)))

    @property
    def pad_v(self) -> int:
        """Top and bottom padding of controls"""
        return max(1, self.space // 2)

    @property
    def pad_h(self) -> int:
        """Left and right padding of controls"""
        return max(2, self.space * 2)

    @property
    def shadow_margin(self) -> int:
        """Margin to reserve for drawing the shadow (no shadow = 0)"""
        return max(2, self.space) if self.shadow else 0


def _hover_of(color: str, is_dark: bool) -> str:
    """Hover color: mix 14% toward white (dark theme) or black (light theme); derived, not a hard-coded color"""
    return mix(color, "#FFFFFF" if is_dark else "#000000", 0.14)


def _validate(t: Theme) -> List[str]:
    out: List[str] = []
    for f in dataclasses.fields(t):
        if getattr(t, f.name) is _MISSING:
            out.append(f"Missing required field: {f.name}")
    if out:
        return out
    if not isinstance(t.name, str) or not t.name.strip():
        out.append("name must be non-blank text")
    if not isinstance(t.is_dark, bool):
        out.append("is_dark must be True or False")
    for nm in COLOR_FIELDS:
        v = getattr(t, nm)
        if not is_color(v):
            out.append(f"Colour field {nm} is malformed: {v!r} (write #RRGGBB or #AARRGGBB)")
    for nm in _OPTIONAL_COLOR_FIELDS:
        v = getattr(t, nm)
        if v is not None and not is_color(v):
            out.append(f"Colour field {nm} is malformed: {v!r} (write #RRGGBB, #AARRGGBB or None)")
    try:
        ansi = tuple(t.ansi)
    except TypeError:
        ansi = ()
    if len(ansi) != 16:
        out.append(f"ansi must have exactly 16 colours (now {len(ansi)})")
    else:
        for i, c in enumerate(ansi):
            if not is_color(c):
                out.append(f"ansi colour {i} is malformed: {c!r}")
    for nm in ("ui_fonts", "mono_fonts"):
        v = getattr(t, nm)
        if isinstance(v, str) or not isinstance(v, (tuple, list)) or not v \
                or not all(isinstance(x, str) and x.strip() for x in v):
            out.append(f"{nm} must be a tuple with at least one font name, for example (\"Segoe UI\", \"Arial\")")

    def num(nm: str, lo: float, hi: float, integer: bool = False) -> None:
        v = getattr(t, nm)
        ok_type = isinstance(v, int) if integer else isinstance(v, (int, float))
        if isinstance(v, bool) or not ok_type:
            out.append(f"{nm} must be {'an integer' if integer else 'a number'} (now {v!r})")
        elif not (lo <= v <= hi):
            out.append(f"{nm} must be between {lo} and {hi} (now {v})")

    num("base_pt", 6, 32)
    num("title_scale", 0.8, 3.0)
    num("small_scale", 0.5, 1.2)
    num("scrim_opacity", 0.0, 1.0)
    num("radius_small", 0, 9999, True)
    num("radius_large", 0, 9999, True)
    num("border_width", 0, 8, True)
    num("space", 1, 40, True)
    num("control_h", 16, 120, True)
    num("anim_ms", 0, 2000, True)
    if t.button_style not in BUTTON_STYLES:
        out.append(f"button_style must be one of {', '.join(BUTTON_STYLES)} (now {t.button_style!r})")
    if not isinstance(t.shadow, bool):
        out.append("shadow must be True or False")
    return out


# ════════════════════════════ Color math ════════════════════════════
def is_color(v) -> bool:
    return isinstance(v, str) and bool(_HEX.match(v))


def _rgba_tuple(c: str) -> Tuple[int, int, int, int]:
    s = c.lstrip("#")
    if len(s) == 8:      # #AARRGGBB (same notation as Qt)
        a, r, g, b = (int(s[i:i + 2], 16) for i in (0, 2, 4, 6))
    else:
        r, g, b = (int(s[i:i + 2], 16) for i in (0, 2, 4))
        a = 255
    return r, g, b, a


def rgba(color: str, alpha: float) -> str:
    """Translucent color string for style sheets. Note that alpha in Qt style sheet rgba() is 0 to 255"""
    r, g, b, _a = _rgba_tuple(color)
    a = int(round(max(0.0, min(1.0, float(alpha))) * 255))
    return f"rgba({r},{g},{b},{a})"


def qcolor(color: str, alpha: Optional[float] = None):
    """QColor for painting; alpha (0 to 1) = set the opacity separately"""
    from PySide6.QtGui import QColor

    r, g, b, a = _rgba_tuple(color)
    c = QColor(r, g, b, a)
    if alpha is not None:
        c.setAlphaF(max(0.0, min(1.0, float(alpha))))
    return c


def mix(c1: str, c2: str, t: float) -> str:
    """Mix two colors: t=0 gives c1, t=1 gives c2; returns #RRGGBB"""
    t = max(0.0, min(1.0, float(t)))
    a, b = _rgba_tuple(c1), _rgba_tuple(c2)
    return "#" + "".join(f"{int(round(a[i] + (b[i] - a[i]) * t)):02X}" for i in range(3))


# ════════════════════════════ Current theme ════════════════════════════
_current: Optional[Theme] = None
_listeners: List[Callable[[Theme], None]] = []


def set_theme(theme: Theme) -> Theme:
    """
    Set the current theme. Package widgets already created update at once (each one's qtkit_apply_theme is called).
    Then the functions registered with add_theme_listener are called (the program's own widgets can recolor there).
    """
    global _current
    if not isinstance(theme, Theme):
        raise ThemeError(f"set_theme needs a Theme (got {type(theme).__name__})")
    _current = theme
    try:
        from PySide6.QtWidgets import QApplication

        if QApplication.instance() is not None:
            for w in QApplication.allWidgets():
                fn = getattr(w, "qtkit_apply_theme", None)
                if callable(fn):
                    try:
                        fn(theme)
                    except RuntimeError:
                        pass      # the widget has already been deleted
    except ImportError:
        pass
    for fn in list(_listeners):
        fn(theme)
    return theme


def current_theme() -> Theme:
    if _current is None:
        raise ThemeMissingError(
            "No theme is set: call qtkit.theme.set_theme(your_theme) before creating qtkit widgets. "
            "(Tests may use qtkit.theme.testing_theme(); real programs must not.)")
    return _current


def has_theme() -> bool:
    return _current is not None


def clear_theme() -> None:
    """Clear the current theme (for tests)"""
    global _current
    _current = None


def add_theme_listener(fn: Callable[[Theme], None]) -> None:
    """Register a function called after every set_theme (the argument is the new theme)"""
    if fn not in _listeners:
        _listeners.append(fn)


def remove_theme_listener(fn: Callable[[Theme], None]) -> None:
    if fn in _listeners:
        _listeners.remove(fn)


def testing_theme() -> Theme:
    """
    Neutral theme for tests only (greys plus one purplish accent).
    Only for automated tests and offscreen rendering; real programs must not use it, write your own theme.
    """
    return Theme(
        name="Testing", is_dark=False,
        bg="#ECECEC", surface1="#F7F7F7", surface2="#FFFFFF", surface3="#E2E2E2",
        text="#1E1E1E", text_dim="#5E5E5E", text_disabled="#A2A2A2",
        border="#CFCFCF", border_strong="#9A9A9A",
        accent="#6B4FBB", on_accent="#FFFFFF", focus="#6B4FBB",
        danger="#B3261E", on_danger="#FFFFFF", warning="#8A6100", success="#2E7D32", info="#1F5FAD",
        selection="#D9D0F2", on_selection="#1E1E1E",
        scrim="#000000", scrim_opacity=0.40,
        ansi=("#1E1E1E", "#B3261E", "#2E7D32", "#8A6100", "#1F5FAD", "#8E3A8E", "#1A7A7A", "#D0D0D0",
              "#6E6E6E", "#D63A30", "#3C9A41", "#A87800", "#3474C8", "#A84CA8", "#239696", "#FFFFFF"),
        log_bg="#202020", log_text="#E0E0E0",
        ui_fonts=("Microsoft JhengHei UI", "Microsoft JhengHei", "Segoe UI", "Noto Sans TC", "Arial"),
        mono_fonts=("Cascadia Mono", "Consolas", "Courier New"),
        base_pt=10.0, title_scale=1.3,
        radius_small=4, radius_large=8, border_width=1, button_style="solid", shadow=False,
        space=6, control_h=32, anim_ms=0,
    )


# ════════════════════════════ Fonts ════════════════════════════
_FAMILY_CACHE: Dict[Tuple[str, ...], str] = {}


def pick_family(candidates: Sequence[str]) -> str:
    """First font in the fallback order installed here (needs a QGuiApplication; without one, the first name)"""
    key = tuple(candidates)
    hit = _FAMILY_CACHE.get(key)
    if hit:
        return hit
    from PySide6.QtGui import QFontDatabase, QGuiApplication

    if QGuiApplication.instance() is None:
        return key[0]
    fams = set(QFontDatabase.families())
    name = next((f for f in key if f in fams), key[0])
    _FAMILY_CACHE[key] = name
    return name


def ui_family(theme: Optional[Theme] = None) -> str:
    return pick_family((theme or current_theme()).ui_fonts)


def mono_family(theme: Optional[Theme] = None) -> str:
    return pick_family((theme or current_theme()).mono_fonts)


def ui_font(theme: Optional[Theme] = None, scale: float = 1.0, bold: bool = False):
    """UI font (size = theme base x scale)"""
    from PySide6.QtGui import QFont

    t = theme or current_theme()
    f = QFont(pick_family(t.ui_fonts))
    f.setPointSizeF(t.base_pt * scale)
    if bold:
        f.setBold(True)
    return f


def mono_font(theme: Optional[Theme] = None, scale: float = 1.0):
    from PySide6.QtGui import QFont

    t = theme or current_theme()
    f = QFont(pick_family(t.mono_fonts))
    f.setStyleHint(QFont.Monospace)
    f.setFixedPitch(True)
    f.setPointSizeF(t.base_pt * scale)
    return f


# ════════════════════════════ Palette and style sheets ════════════════════════════
def make_palette(theme: Optional[Theme] = None):
    """Build a QPalette from the theme. Package widgets apply it themselves; app-wide use is up to the program"""
    from PySide6.QtGui import QPalette

    t = theme or current_theme()
    p = QPalette()
    roles = {
        QPalette.Window: t.bg, QPalette.WindowText: t.text, QPalette.Base: t.surface1,
        QPalette.AlternateBase: t.surface2, QPalette.Text: t.text, QPalette.Button: t.surface3,
        QPalette.ButtonText: t.text, QPalette.Highlight: t.selection, QPalette.HighlightedText: t.on_selection,
        QPalette.ToolTipBase: t.surface3, QPalette.ToolTipText: t.text, QPalette.PlaceholderText: t.text_dim,
        QPalette.Link: t.accent, QPalette.BrightText: t.on_accent,
    }
    for role, col in roles.items():
        p.setColor(QPalette.All, role, qcolor(col))
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        p.setColor(QPalette.Disabled, role, qcolor(t.text_disabled))
    return p


def radius(theme: Theme, large: bool = False, height: Optional[int] = None) -> int:
    return theme.radius_for(height if height is not None else theme.control_h, large)


def button_qss(theme: Theme, selector: str, kind: str = "normal") -> str:
    """
    Build a button style sheet following the theme's button style. kind: "normal" / "primary" / "danger" / "flat".
    selector is e.g. 'QPushButton[qtkitKind="primary"]'; :hover, :pressed, :focus and :disabled are generated too.
    """
    t = theme
    bw = t.border_width
    r = t.radius_for(t.control_h)
    pv, ph = t.pad_v, t.pad_h
    min_h = max(0, t.control_h - 2 * bw - 2 * pv)
    style = t.button_style
    if kind in ("primary", "danger"):
        base = t.accent if kind == "primary" else t.danger
        on = t.on_accent if kind == "primary" else t.on_danger
        hover = t.accent_hover_color if kind == "primary" else _hover_of(t.danger, t.is_dark)
        if style == "solid":
            bg, fg, bd, bg_h = base, on, base, hover
        elif style == "outline":
            bg, fg, bd, bg_h = "transparent", base, base, rgba(base, 0.12)
        else:
            bg, fg, bd, bg_h = rgba(base, 0.18), base, "transparent", rgba(base, 0.28)
        weight = "font-weight:600;"
    elif kind == "flat":
        bg, fg, bd, bg_h = "transparent", t.text, "transparent", rgba(t.text, 0.08)
        weight = ""
    else:
        if style == "solid":
            bg, fg, bd, bg_h = t.surface3, t.text, t.surface3, mix(t.surface3, t.text, 0.08)
        elif style == "outline":
            bg, fg, bd, bg_h = "transparent", t.text, t.border_strong, rgba(t.text, 0.06)
        else:
            bg, fg, bd, bg_h = rgba(t.text, 0.07), t.text, "transparent", rgba(t.text, 0.13)
        weight = ""
    bd_css = f"{bw}px solid {bd}" if bw else "none"
    focus_css = f"{max(1, bw)}px solid {t.focus}"
    dis_bd = f"{bw}px solid {rgba(t.text_disabled, 0.4) if bd != 'transparent' else 'transparent'}" if bw else "none"
    dis_bg = "transparent" if bg == "transparent" else rgba(t.text_disabled, 0.15)
    return (
        f"{selector} {{ background:{bg}; color:{fg}; border:{bd_css}; border-radius:{r}px;"
        f" padding:{pv}px {ph}px; min-height:{min_h}px; {weight} }}\n"
        f"{selector}:hover {{ background:{bg_h}; }}\n"
        f"{selector}:pressed {{ background:{bg_h}; }}\n"
        f"{selector}:focus {{ border:{focus_css}; }}\n"
        f"{selector}:disabled {{ background:{dis_bg}; color:{t.text_disabled}; border:{dis_bd}; }}\n"
    )


def base_qss(theme: Optional[Theme] = None) -> str:
    """
    Build the style sheet for ordinary widgets (QPushButton, QLineEdit, QPlainTextEdit, QTextEdit, lists, scroll bars,
    check boxes...) from the theme. The package never applies it itself; to make the whole program follow the theme,
    call app.setStyleSheet(base_qss(theme)). The button kind is the dynamic property qtkitKind
    ("primary" / "danger" / "flat"), see qtkit.widgets.set_kind.
    """
    t = theme or current_theme()
    bw = t.border_width
    r = t.radius_for(t.control_h)
    fam = pick_family(t.ui_fonts)
    mono = pick_family(t.mono_fonts)
    inp_bd = f"{bw}px solid {t.border_strong}" if bw else "none"
    inp_min = max(0, t.control_h - 2 * bw - 2 * t.pad_v)
    sb = max(6, t.space + 4)
    parts = [
        f'QWidget {{ font-family:"{fam}"; font-size:{t.base_pt}pt; color:{t.text}; }}',
        f"QMainWindow, QDialog {{ background:{t.bg}; }}",
        "QLabel { background:transparent; }",
        f'QLabel[qtkitRole="title"] {{ font-size:{t.title_pt}pt; font-weight:700; }}',
        f'QLabel[qtkitRole="dim"] {{ color:{t.text_dim}; }}',
        f'QLabel[qtkitRole="small"] {{ font-size:{t.small_pt}pt; color:{t.text_dim}; }}',
        f'QLabel[qtkitRole="mono"] {{ font-family:"{mono}"; }}',
        f"QLabel:disabled {{ color:{t.text_disabled}; }}",
        button_qss(t, "QPushButton", "normal"),
        button_qss(t, 'QPushButton[qtkitKind="primary"]', "primary"),
        button_qss(t, 'QPushButton[qtkitKind="danger"]', "danger"),
        button_qss(t, 'QPushButton[qtkitKind="flat"]', "flat"),
        f"QLineEdit, QSpinBox, QDoubleSpinBox {{ background:{t.surface1}; color:{t.text}; border:{inp_bd};"
        f" border-radius:{r}px; padding:{t.pad_v}px {t.space + 2}px; min-height:{inp_min}px;"
        f" selection-background-color:{t.selection}; selection-color:{t.on_selection}; }}",
        f"QPlainTextEdit, QTextEdit {{ background:{t.surface1}; color:{t.text}; border:{inp_bd};"
        f" border-radius:{t.radius_for(t.control_h * 2)}px;"
        f" selection-background-color:{t.selection}; selection-color:{t.on_selection}; }}",
        f"QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus"
        f" {{ border:{max(1, bw)}px solid {t.focus}; }}",
        f"QLineEdit:disabled, QPlainTextEdit:disabled, QTextEdit:disabled {{ color:{t.text_disabled}; }}",
        f"QListView, QTreeView, QTableView {{ background:{t.surface1}; alternate-background-color:{t.surface2};"
        f" color:{t.text}; border:{inp_bd}; border-radius:{t.radius_for(t.control_h * 2)}px;"
        f" selection-background-color:{t.selection}; selection-color:{t.on_selection}; outline:0; }}",
        f"QListView::item, QTreeView::item {{ min-height:{max(12, t.control_h - 2 * t.pad_v)}px;"
        f" padding:{t.pad_v}px {t.space}px; }}",
        f"QListView::item:hover, QTreeView::item:hover {{ background:{rgba(t.text, 0.06)}; }}",
        f"QListView::item:selected, QTreeView::item:selected {{ background:{t.selection}; color:{t.on_selection}; }}",
        f"QHeaderView::section {{ background:{t.surface2}; color:{t.text_dim}; border:0;"
        f" border-bottom:{max(1, bw)}px solid {t.border}; padding:{t.pad_v}px {t.space}px; }}",
        f"QCheckBox, QRadioButton {{ spacing:{t.space}px; color:{t.text}; }}",
        f"QCheckBox::indicator, QRadioButton::indicator {{ width:{t.control_h // 2}px; height:{t.control_h // 2}px;"
        f" border:{max(1, bw)}px solid {t.border_strong}; background:{t.surface1}; }}",
        f"QCheckBox::indicator {{ border-radius:{min(t.radius_small, t.control_h // 6)}px; }}",
        f"QRadioButton::indicator {{ border-radius:{t.control_h // 4}px; }}",
        f"QCheckBox::indicator:checked, QRadioButton::indicator:checked {{ background:{t.accent};"
        f" border:{max(1, bw)}px solid {t.accent}; }}",
        f"QCheckBox:focus, QRadioButton:focus {{ color:{t.focus}; }}",
        f"QScrollArea {{ background:transparent; border:0; }}",
        f"QScrollBar:vertical {{ background:transparent; width:{sb}px; margin:0; }}",
        f"QScrollBar:horizontal {{ background:transparent; height:{sb}px; margin:0; }}",
        f"QScrollBar::handle:vertical {{ background:{rgba(t.text, 0.28)}; border-radius:{sb // 2 - 1}px;"
        f" min-height:{t.control_h}px; margin:1px; }}",
        f"QScrollBar::handle:horizontal {{ background:{rgba(t.text, 0.28)}; border-radius:{sb // 2 - 1}px;"
        f" min-width:{t.control_h}px; margin:1px; }}",
        f"QScrollBar::handle:hover {{ background:{rgba(t.text, 0.45)}; }}",
        "QScrollBar::add-line, QScrollBar::sub-line { width:0; height:0; }",
        "QScrollBar::add-page, QScrollBar::sub-page { background:transparent; }",
        f"QSplitter::handle {{ background:{t.border}; }}",
        f"QProgressBar {{ background:{t.surface1}; border:0; border-radius:{t.radius_for(t.space)}px;"
        f" color:{t.text}; text-align:center; }}",
        f"QProgressBar::chunk {{ background:{t.accent}; border-radius:{t.radius_for(t.space)}px; }}",
        f"QToolTip {{ background:{t.surface3}; color:{t.text}; border:{max(1, bw)}px solid {t.border_strong}; }}",
    ]
    return "\n".join(parts) + "\n"


def repolish(w) -> None:
    """Re-apply the style after a dynamic property changed"""
    st = w.style()
    st.unpolish(w)
    st.polish(w)
    w.update()


def surface_color(theme: Theme, level: int) -> str:
    """Surface level to color: 0 = bg, 1 = surface1, 2 = surface2, 3 = surface3"""
    return (theme.bg, theme.surface1, theme.surface2, theme.surface3)[max(0, min(3, int(level)))]


def _shadow_layers(g, rect, theme: Theme, radius_px: float, strength: float) -> None:
    """The shadow itself: a few translucent rounded rectangles (painted straight onto g)"""
    from PySide6.QtCore import QRectF, Qt

    m = theme.shadow_margin
    g.setPen(Qt.NoPen)
    base = 0.22 if theme.is_dark else 0.12
    for i in range(m, 0, -1):
        a = base * strength * (1.0 - i / (m + 1.0)) / max(1.0, m / 3.0)
        g.setBrush(qcolor(theme.shadow_rgb, a))
        r = QRectF(rect).adjusted(-i * 0.7, -i * 0.4, i * 0.7, i * 1.0)
        g.drawRoundedRect(r, radius_px + i * 0.6, radius_px + i * 0.6)


_SHADOW_CACHE: "dict" = {}          # shadow templates (tiny in-memory pixmaps); cleared when over the limit
_SHADOW_CACHE_MAX = 64


def _shadow_template(theme: Theme, radius_px: float, strength: float, dpr: float, corner: int):
    """Paint the shadow of a surface of side 2*corner+2 once as a template; later nine-patched onto any size"""
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QColor, QPainter, QPixmap

    m = theme.shadow_margin
    key = (theme.shadow_rgb, theme.is_dark, m, round(radius_px, 2), round(strength, 3), round(dpr, 3), corner)
    pm = _SHADOW_CACHE.get(key)
    if pm is not None:
        return pm
    side = 2 * corner + 2
    lw, tw, rw, bw = m * 0.7, m * 0.4, m * 0.7, m * 1.0
    w, h = side + lw + rw, side + tw + bw
    pm = QPixmap(max(1, int(round(w * dpr))), max(1, int(round(h * dpr))))
    pm.setDevicePixelRatio(dpr)
    pm.fill(QColor(0, 0, 0, 0))
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing, True)
    _shadow_layers(p, QRectF(lw, tw, side, side), theme, radius_px, strength)
    p.end()
    if len(_SHADOW_CACHE) >= _SHADOW_CACHE_MAX:
        _SHADOW_CACHE.clear()
    _SHADOW_CACHE[key] = pm
    return pm


def paint_shadow(g, rect, theme: Theme, radius_px: float, strength: float = 1.0, fill_center: bool = True) -> None:
    """
    Paint a soft shadow around rect (QRectF, the surface itself): a few translucent rounded rectangles,
    without QGraphicsEffect. Paints nothing when the theme has shadow=False. The shadow reaches theme.shadow_margin
    outside rect. Large surfaces use a small cached template pasted as a nine-patch (corners as is, edges and middle
    stretched): at high scaling each repaint then costs a few pixmap draws instead of repainting every layer over the
    whole area, so animation and scrolling stay smooth.
    fill_center=False: skip the shadow in the middle (when an opaque fill goes on top right away; saves the largest piece).
    """
    if not theme.shadow:
        return
    from PySide6.QtCore import QRectF

    m = theme.shadow_margin
    if m <= 0:
        return
    r = QRectF(rect)
    rad = max(0.0, float(radius_px))
    corner = int(rad + m * 0.6 + m * 1.0 + 2)            # extent of the curved corner (includes outermost radius and offset)
    g.save()
    if r.width() < 2 * corner + 2 or r.height() < 2 * corner + 2 or rad * 2 >= min(r.width(), r.height()):
        _shadow_layers(g, r, theme, rad, strength)       # small or pill shape: draw directly (cheap)
        g.restore()
        return
    try:
        dpr = float(g.device().devicePixelRatioF())
    except Exception:
        dpr = 1.0
    pm = _shadow_template(theme, rad, strength, dpr, corner)
    lw, tw, rw, bw = m * 0.7, m * 0.4, m * 0.7, m * 1.0
    side = 2 * corner + 2
    # cuts in the template (logical coords): top-left = [0, lw+corner), middle 2 px, bottom-right = [lw+corner+2, end)
    sx = (0.0, lw + corner, lw + corner + 2, lw + side + rw)
    sy = (0.0, tw + corner, tw + corner + 2, tw + side + bw)
    ox, oy = r.left() - lw, r.top() - tw
    tx = (ox, ox + lw + corner, r.right() - corner, r.right() + rw)
    ty = (oy, oy + tw + corner, r.bottom() - corner, r.bottom() + bw)
    for j in range(3):
        for i in range(3):
            target = QRectF(tx[i], ty[j], tx[i + 1] - tx[i], ty[j + 1] - ty[j])
            source = QRectF(sx[i] * dpr, sy[j] * dpr, (sx[i + 1] - sx[i]) * dpr, (sy[j + 1] - sy[j]) * dpr)
            if i == 1 and j == 1 and not fill_center:
                continue
            if target.width() > 0 and target.height() > 0:
                g.drawPixmap(target, pm, source)
    g.restore()


def paint_surface(g, rect, theme: Theme, level: int = 2, large: bool = True, border: bool = True,
                  shadow: bool = False, fill: Optional[str] = None, border_color: Optional[str] = None,
                  radius_px: Optional[float] = None) -> None:
    """Paint a surface (card, panel): shadow (if the theme has it and shadow=True), fill, border. rect is the surface"""
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QPainter, QPen

    r = QRectF(rect)
    rad = float(radius_px) if radius_px is not None else float(theme.radius_for(int(min(r.width(), r.height())), large))
    g.save()
    g.setRenderHint(QPainter.Antialiasing, True)
    face = qcolor(fill or surface_color(theme, level))
    if shadow:
        paint_shadow(g, r, theme, rad, fill_center=face.alpha() < 255)   # opaque fill hides the middle
    bw = theme.border_width if border else 0
    g.setBrush(face)
    if bw:
        g.setPen(QPen(qcolor(border_color or theme.border), bw))
        half = bw / 2.0
        r = r.adjusted(half, half, -half, -half)
    else:
        g.setPen(Qt.NoPen)
    g.drawRoundedRect(r, rad, rad)
    g.restore()
