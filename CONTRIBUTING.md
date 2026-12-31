# Contributing

Thank you for helping. This is a personal project, so replies may take a while.

## Before you post anything

Logs contain drive letters and drive names. Screenshots also show folder names and file names. **Remove everything private before you post.** Never post passwords, and never attach your files or pieces of them.

## Report a problem

Open an issue with the "Problem report" form. The most useful things are: what you did, what you expected, what the program said, and the log from the `logs` folder next to the exe.

If a file was damaged, or if the program said "finished", "intact" or "you can delete" when that was wrong, see [SECURITY.md](SECURITY.md).

## Fix a translation

Every language except Traditional Chinese was translated with AI, so corrections are welcome. You do not need to know how to program:

- Use the "Translation fix" form, or
- edit the file in `i18n/locales` and open a pull request.

Rules for the files:

- Change only the text on the right of the colon. Leave the names on the left and everything in `{braces}` as they are.
- Warnings must keep their exact meaning: which file is only read, which one is overwritten, what may be deleted and what may not.
- `python tests/test_locales.py ja` checks the file (use your language code). It must say `0 problems`.

## Change the code

- Read [docs/design.md](docs/design.md) first. Its rules come before everything else: never damage good data, and never say "finished" without having verified it.
- Set up the environment as described in the [README](README.md), then run the tests:

  ```
  .venv\Scripts\python tests\run_all.py -j 4
  ```

  All of them use generated files. Tests that need WinRAR are skipped if it is not installed. You can run only some of them, for example `tests\run_all.py restore`.
- A change to a safety check needs a test that fails without it.
- By contributing you agree that your work is licensed under GPL-3.0-or-later.
