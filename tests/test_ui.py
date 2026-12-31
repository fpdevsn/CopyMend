# SPDX-License-Identifier: GPL-3.0-or-later
"""UI tests: forbidden-widget scan, engine independent of Qt, the functions driven through the UI, and rendering with a
layout check in every language at three sizes."""
import os
import shutil
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [ROOT, HERE]
import i18n                                                 # noqa: E402
import limits                                               # noqa: E402
from limits import patient, run_child                       # noqa: E402

TEMP = os.path.join(ROOT, "test_tmp")
PICS = os.path.join(TEMP, "pictures")


class Ui(unittest.TestCase):
    def test_no_forbidden_widgets(self):
        from qt_testing.scan import scan_forbidden
        got = scan_forbidden(os.path.join(ROOT, "ui")) + scan_forbidden(os.path.join(ROOT, "main.py"))
        got = [f for f in got if f.name != "QFileDialog"]   # file and folder pickers use the native system dialog
        self.assertEqual([str(f) for f in got], [])

    def test_engine_without_qt(self):
        code = os.path.join(TEMP, "no_qt.py")
        os.makedirs(TEMP, exist_ok=True)
        with open(code, "w", encoding="utf-8") as f:
            f.write("import sys\nsys.path.insert(0, %r)\n" % ROOT)
            f.write("import engine.sync, engine.check, engine.repair, engine.split, engine.restore, engine.rescue, engine.paths\n")
            f.write("sys.exit(any(m.startswith('PySide6') for m in sys.modules))\n")
        self.assertEqual(run_child([sys.executable, code], 60).returncode, 0)
        os.remove(code)

    def test_functions_through_ui(self):
        d = os.path.join(TEMP, "selftest")
        shutil.rmtree(d, ignore_errors=True)
        r = run_child([sys.executable, os.path.join(ROOT, "main.py"), "--selftest", d], 280)
        with open(os.path.join(d, "selftest_result.txt"), encoding="utf-8-sig") as f:
            text = f.read()
        self.assertEqual(r.returncode, 0, text + r.stderr.decode("utf-8", "replace"))
        shutil.rmtree(d, ignore_errors=True)

    def language(self, code):
        """The functions driven through the UI, then every page at three sizes; layout problems must be 0.
        The pictures are kept in PICS, because a person has to judge how they look."""
        from qt_testing.render import TARGETS, run_targets
        r = run_child([sys.executable, os.path.join(HERE, "ui_logic.py"), code], 200)
        self.assertEqual(r.returncode, 0, (r.stdout + r.stderr).decode("utf-8", "replace"))
        if os.environ.get("COPYMEND_NO_PICTURES"):
            self.skipTest("the pages were not drawn")
        script = os.path.join(HERE, "render_ui.py")
        for t in TARGETS:
            with self.subTest("%s %s" % (code, t.name)):
                x = run_targets(script, os.path.join(PICS, code), [t], timeout=patient(280), extra_args=[code])[0]
                self.assertTrue(x.ok, x.output)
                self.assertGreaterEqual(x.shots, 20)

    def test_en(self):
        self.language("en")

    def test_zh_tw(self):
        self.language("zh-TW")

    def test_zh_cn(self):
        self.language("zh-CN")

    def test_ja(self):
        self.language("ja")

    def test_ko(self):
        self.language("ko")

    def test_ru(self):
        self.language("ru")

    def test_no_language_forgotten(self):
        self.assertEqual({"test_" + c.lower().replace("-", "_") for c in i18n.CODES} - set(dir(self)), set())


if __name__ == "__main__":
    limits.main()
