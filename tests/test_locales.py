# SPDX-License-Identifier: GPL-3.0-or-later
"""The locale files are complete and consistent, and no text for the user is written directly in the code.

Usage for translators: python tests\\test_locales.py ja    checks one language and lists every problem.
"""
import ast
import json
import os
import re
import string
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tests")]

import i18n                                                 # noqa: E402

FORMS = {"en": {"one", "other"}, "ru": {"one", "few", "many"}}      # the others have only "other"
MAY_BE_EMPTY = {"join.sentence"}                            # Chinese and Japanese put nothing between sentences
# these commands must reach the reader exactly as they are
COMMANDS = ("copy /b data.001+data.002+data.003 output_file", "cat data.[0-9][0-9][0-9] > output_file",
            "certutil -hashfile", "python {script}")
PROGRAM = ("engine", "ui", "qtkit", "jobkit", "i18n", "main.py", "recover.py", "build.py")
SHOWS = {"setText", "setToolTip", "setPlaceholderText", "setWindowTitle", "setTitle", "setLabelText", "addAction", "QLabel",
         "QPushButton", "QCheckBox", "QRadioButton", "QAction", "QGroupBox", "setAccessibleName", "setInformativeText"}


def names(text):
    return {n for _, n, _, _ in string.Formatter().parse(text) if n is not None}


def problems(code, base, table):
    """Everything wrong with one language, as a list of lines."""
    out = ["missing: " + k for k in sorted(set(base) - set(table))]
    out += ["unknown: " + k for k in sorted(set(table) - set(base))]
    for k in sorted(set(base) & set(table)):
        a, b = base[k], table[k]
        want = a["other"] if isinstance(a, dict) else a
        if isinstance(b, dict):
            if "count" not in names(want):
                out.append("%s: plural forms, but there is no {count}" % k)
            if set(b) != FORMS.get(code, {"other"}):
                out.append("%s: plural forms must be %s" % (k, sorted(FORMS.get(code, {"other"}))))
        elif isinstance(a, dict):
            out.append("%s: must have plural forms" % k)
        for form, text in (b.items() if isinstance(b, dict) else (("", b),)):
            at = k + (" (%s)" % form if form else "")
            try:
                miss = names(want) ^ names(text)
            except ValueError as e:
                out.append("%s: %s" % (at, e))
                continue
            if code == "en" and form == "one":
                miss -= {"count"}
            if miss:
                out.append("%s: parameters differ: %s" % (at, ", ".join(sorted(miss))))
            if not text and k not in MAY_BE_EMPTY:
                out.append("%s: empty" % at)
            if not k.startswith("join.") and k not in ("list.more", "range.separator") and text != text.strip():
                out.append("%s: space at the beginning or end" % at)
            full = lambda s: s.rstrip(")\uff09\u300d\"").endswith((".", "\u3002", "?", "\uff1f", "!", "\uff01"))
            if full(want) != full(text) and not k.startswith("guide."):
                out.append("%s: %s end like a sentence" % (at, "must" if full(want) else "must not"))
            out += ["%s: the command %r is missing" % (at, c) for c in COMMANDS if c in want and c not in text]
            if k.startswith("guide.") and max(map(len, text.split("\n"))) > 125:
                out.append("%s: a line is longer than 125 characters" % at)
    return out


def program_files():
    for top in PROGRAM:
        p = os.path.join(ROOT, top)
        if os.path.isfile(p):
            yield p
        for base, dirs, files in os.walk(p):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            yield from (os.path.join(base, f) for f in sorted(files) if f.endswith(".py"))


def strings(tree):
    """(line, text) of every string except docstrings."""
    docs = {id(n.body[0].value) for n in ast.walk(tree)
            if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef)) and n.body and isinstance(n.body[0], ast.Expr)}
    return [(n.lineno, n.value) for n in ast.walk(tree)
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in docs]


class T(unittest.TestCase):
    def test_every_language(self):
        base = i18n.load(i18n.BASE)
        for code in i18n.CODES:
            with self.subTest(code):
                self.assertEqual(problems(code, base, i18n.load(code)), [])

    def test_no_key_twice(self):
        for code in i18n.CODES:
            with open(os.path.join(i18n.FOLDER, code + ".json"), encoding="utf-8") as f:
                pairs = json.load(f, object_pairs_hook=list)
            self.assertEqual(len(pairs), len({k for k, _ in pairs}), code)

    def test_no_file_of_an_unknown_language(self):
        self.assertEqual(sorted(os.listdir(i18n.FOLDER)), sorted(c + ".json" for c in i18n.CODES))

    def test_every_language_can_be_shown(self):
        """Every text of every language, with numbers of all plural forms, without falling back to English."""
        base, before = i18n.load(i18n.BASE), i18n.language()
        try:
            for code in i18n.CODES:
                i18n.use(code)
                table = i18n.load(code)
                for k, v in base.items():
                    params = {n: 7 for n in names(v["other"] if isinstance(v, dict) else v)}
                    for n in (0, 1, 2, 5, 11, 21, 22, 25, 111):
                        if "count" in params:
                            params["count"] = n
                        entry = table[k]
                        entry = entry[i18n.plural_form(code, n)] if isinstance(entry, dict) else entry
                        self.assertEqual(i18n.tr(k, **params), entry.format(**params), (code, k))
        finally:
            i18n.use(before)

    def test_plural_forms(self):
        self.assertEqual([i18n.plural_form("ru", n) for n in (0, 1, 2, 4, 5, 11, 12, 14, 21, 22, 25, 101, 111, 112)],
                         ["many", "one", "few", "few", "many", "many", "many", "many", "one", "few", "many", "one", "many",
                          "many"])
        self.assertEqual([i18n.plural_form("en", n) for n in (0, 1, 2)], ["other", "one", "other"])
        self.assertEqual({i18n.plural_form(c, n) for c in ("zh-TW", "zh-CN", "ja", "ko") for n in (0, 1, 2)}, {"other"})

    def test_language_of_the_first_start(self):
        for langid, code in ((0x0409, "en"), (0x0809, "en"), (0x0404, "zh-TW"), (0x0C04, "zh-TW"), (0x1404, "zh-TW"),
                             (0x0804, "zh-CN"), (0x1004, "zh-CN"), (0x0411, "ja"), (0x0412, "ko"), (0x0419, "ru"),
                             (0x0407, "en"), (0, "en")):
            self.assertEqual(i18n.from_langid(langid), code, hex(langid))

    def test_a_missing_or_broken_text_never_raises(self):
        self.assertIn("no.such.key", i18n.tr("no.such.key", x=1))
        self.assertTrue(i18n.tr("job.drive_silent"))        # a parameter is missing
        self.assertEqual(i18n.tr("no.such.key", x=1).params, {"x": 1})

    def test_every_key_in_the_code_exists(self):
        base = i18n.load(i18n.BASE)
        calls = {"tr": 0, "tr_in": 1, "CopyError": 0, "FileError": 0}
        for p in program_files():
            with open(p, encoding="utf-8") as f:
                tree = ast.parse(f.read())
            for n in ast.walk(tree):
                if not isinstance(n, ast.Call):
                    continue
                at = calls.get(getattr(n.func, "id", getattr(n.func, "attr", "")))
                if at is not None and len(n.args) > at and isinstance(n.args[at], ast.Constant):
                    self.assertIn(n.args[at].value, base, "%s:%d" % (os.path.relpath(p, ROOT), n.lineno))

    def test_no_text_for_the_user_in_the_code(self):
        """Only the names of the languages, the name of their menu for screen readers, and punctuation accepted in input
        may be written directly in the code."""
        allowed = {name for _, name in i18n.LANGUAGES} | {"\u4e2d"}         # the last one only measures the width of a wide character
        shown = []
        letters = re.compile("[\u0400-\u04ff\u1100-\u11ff\u3041-\u30ff\u3400-\u9fff\uac00-\ud7af]")
        for p in program_files():
            with open(p, encoding="utf-8") as f:
                tree = ast.parse(f.read())
            where = os.path.relpath(p, ROOT)
            bad = [(n, s) for n, s in strings(tree) if letters.search(s) and s not in allowed and not s.startswith("[")]
            shown += ["%s:%s %r" % (where, n, s) for n, s in bad]
            for n in ast.walk(tree):
                if isinstance(n, ast.Call) and getattr(n.func, "id", getattr(n.func, "attr", "")) in SHOWS:
                    for a in n.args:
                        if isinstance(a, ast.Constant) and isinstance(a.value, str) and a.value != "Language":
                            if re.search("[A-Za-z]{2}", a.value):
                                shown.append("%s:%d %r" % (where, n.lineno, a.value))
        self.assertEqual(shown, [])


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] in i18n.CODES:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        found = problems(sys.argv[1], i18n.load(i18n.BASE), i18n.load(sys.argv[1]))
        print("\n".join(found + ["%d problems" % len(found)]))
        sys.exit(1 if found else 0)
    from helpers import run_tests
    run_tests()
