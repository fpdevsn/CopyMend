# SPDX-License-Identifier: GPL-3.0-or-later
"""Translations: every sentence the program shows comes from ``locales/<language>.json``.

Rules that keep translated text from ever steering the program:

* ``tr()`` returns a ``Text``: a normal string for display that also remembers its key and
  parameters. Code and tests compare keys and numbers, never the words.
* One sentence is one key. Complete sentences may be placed side by side with ``join()``,
  but a sentence is never assembled from fragments, because word order differs by language.
* A missing key or a broken placeholder must never raise. These messages are often built while
  reporting a failure, and a second failure there would hide the first one.

Only the standard library is used, so the engine can import this without pulling in Qt.
"""
import json
import os
import string
import sys

# Shown in the language menu in the language's own script, so that somebody who ended up in the
# wrong language can still find the way back.
LANGUAGES = (("en", "English"), ("zh-TW", "繁體中文"), ("zh-CN", "简体中文"),
             ("ja", "日本語"), ("ko", "한국어"), ("ru", "Русский"))
CODES = tuple(code for code, _ in LANGUAGES)
BASE = "en"
FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "locales")

_formatter = string.Formatter()
_base = {}
_active = {}
_code = BASE


class Text(str):
    """Display text that knows where it came from: ``key`` and ``params``, or ``parts`` when joined."""
    key = ""
    params = {}
    parts = ()

    def walk(self):
        """This text and every text inside it (joined parts and parameters), outermost first."""
        yield self
        for x in list(self.parts) + list(self.params.values()):
            if isinstance(x, Text):
                yield from x.walk()

    def keys(self):
        return [t.key for t in self.walk() if t.key]

    def has(self, key):
        return key in self.keys()

    def find(self, key):
        """The first text with this key, or None. Lets callers read its ``params``."""
        return next((t for t in self.walk() if t.key == key), None)

    def __reduce__(self):
        return _rebuild, (str(self), self.key, self.params, self.parts)


def _rebuild(shown, key="", params=None, parts=()):
    t = Text(shown)
    t.key, t.params, t.parts = key, params or {}, tuple(parts)
    return t


def load(code):
    """Read one locale file. Returns {key: text, or {plural form: text}}."""
    with open(os.path.join(FOLDER, code + ".json"), encoding="utf-8") as f:
        return json.load(f)


def plural_form(code, n):
    """Which plural form a number takes. Chinese, Japanese and Korean have only one."""
    n = abs(int(n))
    if code == "ru":
        if n % 10 == 1 and n % 100 != 11:
            return "one"
        return "few" if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14 else "many"
    return "one" if code == "en" and n == 1 else "other"


def _render(entry, code, params):
    if isinstance(entry, dict):
        entry = entry[plural_form(code, params["count"])]
    return _formatter.vformat(entry, (), params)


def tr(key, **params):
    """The text for this key in the current language. ``count`` selects the plural form."""
    shown = None
    for table, code in ((_active, _code), (_base, BASE)):
        if key in table:
            try:
                shown = _render(table[key], code, params)
                break
            except (KeyError, ValueError, IndexError, TypeError, AttributeError):
                continue                # a damaged translation: fall back to English
    if shown is None:
        shown = " ".join([key] + ["%s=%s" % kv for kv in params.items()])
    return _rebuild(shown, key, params)


def tr_in(code, key, **params):
    """The text in one particular language, whatever the interface is set to (for files meant for other people)."""
    table = _base if code == BASE else _active if code == _code else load(code)
    try:
        return _render(table[key], code, params)
    except (KeyError, ValueError, IndexError):
        return str(tr(key, **params))


def join(parts, how="sentence"):
    """Put complete sentences side by side.

    how: "sentence" (one after another in a paragraph), "gap" (short facts on one line),
    "line" (one per line), "para" (paragraphs). Empty parts are dropped.
    """
    parts = [p for p in parts if p]
    if len(parts) == 1 and isinstance(parts[0], Text):
        return parts[0]
    sep = {"line": "\n", "para": "\n\n"}.get(how) or str(tr("join." + how))
    return _rebuild(sep.join(parts), parts=parts)


def plain(value):
    """Wrap text that has no key (a file's own label, a number) so it can travel with the others."""
    return value if isinstance(value, Text) else _rebuild(str(value))


def language():
    return _code


def use(code):
    """Switch language. An unknown code, or a locale file that cannot be read, means English."""
    global _base, _active, _code
    if not _base:
        _base = load(BASE)
    if code not in CODES:
        code = BASE
    try:
        _active = _base if code == BASE else load(code)
        _code = code
    except (OSError, ValueError):
        _active, _code = _base, BASE
    return _code


def install(table):
    """Replace every table with this one. Only for tests that prove no code depends on the words."""
    global _base, _active
    _base = _active = table


def _windows_ui_language():
    """The LANGID of the Windows display language (not the regional format)."""
    if sys.platform != "win32":
        return 0x0409
    import ctypes
    return ctypes.windll.kernel32.GetUserDefaultUILanguage()


def from_langid(langid):
    """Map a Windows LANGID to one of our languages; English when there is no match."""
    primary = langid & 0x3FF
    if primary == 0x04:
        # Traditional: Taiwan, Hong Kong, Macau, and the neutral zh-Hant.
        return "zh-TW" if langid in (0x0404, 0x0C04, 0x1404, 0x7C04) else "zh-CN"
    return {0x11: "ja", 0x12: "ko", 0x19: "ru"}.get(primary, BASE)


def detect():
    """The language for the first start."""
    try:
        return from_langid(_windows_ui_language())
    except (OSError, AttributeError):
        return BASE


use(BASE)
