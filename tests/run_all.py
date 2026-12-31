# SPDX-License-Identifier: GPL-3.0-or-later
"""Run all tests: each test file is split into small shards, several of which run at once.

Usage: python tests\\run_all.py [TEST_NAME_FRAGMENT ...] [-j NUMBER_AT_ONCE] [--garbage] [--no-winrar] [--no-pictures]
                                [--patience N] [--slow-drive MB_PER_SECOND]
Runs everything if nothing is given. Each shard has its own time limit. A failure is shown as soon as it happens.
--garbage replaces every text of the program by meaningless characters: nothing may depend on the words.
--no-winrar behaves as if WinRAR were not installed.
--no-pictures does not draw the pages: that needs the fonts of a normal Windows installation. Skipped tests are counted separately; they are not "passed".
--patience makes all time limits N times as long, for slow computers.
--slow-drive pretends that all files of a test are on one drive with this speed, to find tests that depend on a fast computer.
"""
import ast
import os
import re
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

FLAGS = {"--garbage": "COPYMEND_GARBAGE", "--no-winrar": "COPYMEND_NO_WINRAR", "--no-pictures": "COPYMEND_NO_PICTURES"}
VALUES = {"--patience": "COPYMEND_PATIENCE", "--slow-drive": "COPYMEND_SLOW_DRIVE"}
for _flag, _name in VALUES.items():                         # before limits.py reads it
    if _flag in sys.argv:
        _k = sys.argv.index(_flag)
        os.environ[_name] = str(float(sys.argv[_k + 1]))
        del sys.argv[_k:_k + 2]

from limits import BEGIN, END, patient                      # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
ALONE = {"test_big"}                            # test files that are not split
# tests per shard; others 5. Tests with large files are kept together, because each can use the files of the one before.
SHARD = {"test_kill": 1, "test_ui": 1, "test_random": 1, "test_rar": 2, "test_sync": 7, "test_check_repair": 6, "test_split_restore": 6, "test_split_guards": 3}


def cases(path):
    """Find every Class.test_name by reading the source (no need to actually import it)."""
    with open(path, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    return ["%s.%s" % (c.name, m.name) for c in tree.body if isinstance(c, ast.ClassDef)
            for m in c.body if isinstance(m, ast.FunctionDef) and m.name.startswith("test_")]


screen = threading.Lock()


def show(text):
    with screen:
        print(text, flush=True)


def run(job):
    """Returns (name, tests, exit code, output without the failures already shown, all output, seconds)."""
    name, picks = job
    t, late = time.time(), []
    p = subprocess.Popen([sys.executable, os.path.join(HERE, name + ".py"), *picks], cwd=HERE, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT)

    def stop():
        late.append(1)
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)      # its child processes too
    timer = threading.Timer(patient(900), stop)
    timer.start()
    everything, rest, failure = [], [], None
    for line in p.stdout:
        line = line.decode("utf-8", "replace").rstrip("\r\n")
        everything.append(line)
        if line == BEGIN:
            failure = []
        elif line == END and failure is not None:
            show("---- %s ----\n%s" % (name, "\n".join(failure)))
            failure = None
        else:
            (rest if failure is None else failure).append(line)
    rc = p.wait()
    timer.cancel()
    rest += failure or []
    if late:
        rest.append("STOPPED: not finished after %.0f s" % patient(900))
    return name, picks, rc or len(late), "\n".join(rest), "\n".join(everything), time.time() - t


def main(argv):
    for flag, name in FLAGS.items():
        if flag in argv:
            argv.remove(flag)
            os.environ[name] = "1"
    n = 4
    if "-j" in argv:
        k = argv.index("-j")
        n = int(argv[k + 1])
        del argv[k:k + 2]
    jobs, total = [], 0
    for f in sorted(os.listdir(HERE)):
        name = f[:-3]
        if not (f.startswith("test_") and f.endswith(".py")) or argv and not any(a in name for a in argv):
            continue
        names = cases(os.path.join(HERE, f))
        total += len(names)
        if name in ALONE:
            jobs.append((name, []))
        else:
            k = max(1, -(-len(names) // SHARD.get(name, 5)))
            jobs += [(name, names[i::k]) for i in range(k)]
    os.environ["PYTHONIOENCODING"] = "utf-8"
    start, bad, ran, skipped = time.time(), [], 0, 0
    with ThreadPoolExecutor(n) as pool:
        for x in as_completed([pool.submit(run, j) for j in jobs]):
            name, picks, rc, rest, out, sec = x.result()
            ran += len(re.findall(r"\bok$", out, re.M))
            skipped += out.count(" skipped ")
            line = "%s %-22s %5.1f s  %s" % ("passed" if rc == 0 else "FAILED", name, sec, ", ".join(picks) if rc else "")
            if rc:
                bad.append(line)
                line += "\n" + rest[-20000:]
            show(line)
    if bad:
        print("\nFailed (the details are above):\n" + "\n".join(bad))
    print("%d tests: %d passed, %d skipped (not tested), %d shards FAILED; %.0f s" % (
        total, ran, skipped, len(bad), time.time() - start))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
