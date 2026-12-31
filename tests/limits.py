# SPDX-License-Identifier: GPL-3.0-or-later
"""How long tests may take, and how failures are shown. Used by run_all.py, helpers.py and the UI tests.

COPYMEND_PATIENCE=5 (run_all.py --patience 5) makes every time limit five times as long, for slow computers. The limits only
end tests that are stuck; no test may depend on something being finished within a few seconds.
"""
import os
import subprocess
import sys
import unittest

PATIENCE = max(1.0, float(os.environ.get("COPYMEND_PATIENCE") or 1))
BEGIN, END = "[failed just now]", "[end of this failure]"      # run_all.py shows what is between them at once


def patient(seconds):
    """This time limit, longer on slow computers."""
    return seconds * PATIENCE


def run_child(args, seconds, **k):
    """subprocess.run with a time limit. If the limit is exceeded, the test fails and what was printed so far is shown."""
    try:
        return subprocess.run(args, capture_output=True, timeout=patient(seconds), **k)
    except subprocess.TimeoutExpired as e:
        text = ((e.stdout or b"") + (e.stderr or b"")).decode("utf-8", "replace")
        raise AssertionError("the child process was not finished after %.0f s; its output:\n%s" % (e.timeout, text)) from None


class Result(unittest.TextTestResult):
    """Shows the details of a failure at once. unittest shows them at the very end, and they would be lost if a later test
    exceeded the time limit."""

    def _show(self, kind, test, err):
        text = "\n%s\n%s: %s\n%s\n%s\n" % (BEGIN, kind, self.getDescription(test), self._exc_info_to_string(err, test), END)
        self.stream.write(text)
        self.stream.flush()

    def addError(self, test, err):
        super().addError(test, err)
        self._show("ERROR", test, err)

    def addFailure(self, test, err):
        super().addFailure(test, err)
        self._show("FAIL", test, err)

    def addSubTest(self, test, subtest, err):
        super().addSubTest(test, subtest, err)
        if err is not None:
            self._show("FAIL" if issubclass(err[0], test.failureException) else "ERROR", subtest, err)

    def printErrors(self):
        self.stream.writeln()                               # already shown


def main():
    unittest.main(module="__main__", warnings="ignore", testRunner=unittest.TextTestRunner(
        stream=sys.stderr, verbosity=2, resultclass=Result, warnings="ignore"))
