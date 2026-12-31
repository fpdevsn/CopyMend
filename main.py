# SPDX-License-Identifier: GPL-3.0-or-later
"""Program entry point.

A normal run needs no arguments. "--selftest FOLDER [LANGUAGE]" creates small fake files in that folder, actually runs
through all five functions, and writes the result to selftest_result.txt in that folder (to check that the packaged exe,
or another computer, works; no window appears). LANGUAGE is one of the codes in i18n.CODES; without it, English.
"""
import sys


def main():
    if len(sys.argv) in (3, 4) and sys.argv[1] == "--selftest":
        from ui.selftest import run
        return run(*sys.argv[2:])
    from engine import paths
    from ui import look
    from ui.window import choose_language, create_window
    store = paths.Store()
    choose_language(store)                  # before any window exists, so nothing is ever shown in the wrong language
    app = look.create_app()
    w = create_window(store)
    w.show()
    w.after_show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
