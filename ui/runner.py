# SPDX-License-Identifier: GPL-3.0-or-later
"""Run a job in the background and bring its progress and questions back to the UI. Only one job runs at a time.

The engine only fills in its own fields; they are read here every 0.1 seconds. When the engine needs to ask the user
something, the question is passed to the main thread, and the job waits until the user has answered.
"""
import collections
import threading
import time

from PySide6.QtCore import QObject, Qt, QTimer, Signal

from i18n import join, tr


class _Question:
    def __init__(self, kind, title, text):
        self.kind, self.title, self.text = kind, title, text
        self.answer = False
        self.ready = threading.Event()


class Runner(QObject):
    started = Signal(object)
    ticked = Signal(object)
    ended = Signal(object)
    _asked = Signal(object)

    def __init__(self, ask):
        """ask(kind, title, text) -> True/False, called on the main thread."""
        super().__init__()
        self.ask = ask
        self.job = self.page = self._thread = None
        self._marks = collections.deque()
        self._phase = None
        self._timer = QTimer(self, interval=100)
        self._timer.timeout.connect(self._tick)
        self._asked.connect(self._answer, Qt.QueuedConnection)

    @property
    def busy(self):
        return self.job is not None

    def start(self, job, page):
        assert not self.busy
        self.job, self.page = job, page
        job.confirm = self._confirm
        self._marks.clear()
        self._phase = None
        self._thread = threading.Thread(target=job.run, daemon=True)
        self._thread.start()
        self.started.emit(job)
        self._timer.start()

    def cancel(self):
        if self.job:
            self.job.cancel()

    # ── Questions ──
    def _confirm(self, kind, title, text):
        """Called on the job's thread: hand the question to the main thread and wait for the answer."""
        q = _Question(kind, title, text)
        self._asked.emit(q)
        q.ready.wait()
        return q.answer

    def _answer(self, q):
        try:
            q.answer = bool(self.ask(q.kind, q.title, q.text))
        finally:
            q.ready.set()                                   # always release, or the job would wait forever

    # ── Progress ──
    def _tick(self):
        job = self.job
        if job is None:
            return
        over = not self._thread.is_alive()
        now = time.monotonic()
        if job.phase != self._phase:
            self._phase = job.phase
            self._marks.clear()
        self._marks.append((now, job.done))
        while now - self._marks[0][0] > 8:                  # speed is averaged over the last 8 seconds
            self._marks.popleft()
        self.ticked.emit(job)
        if over:
            self._timer.stop()
            self.job = None
            self.ended.emit(job)

    def speed(self):
        """Average speed over the last few seconds (bytes per second); 0 while there is not enough data."""
        if len(self._marks) < 2:
            return 0
        (a, x), (b, y) = self._marks[0], self._marks[-1]
        return max(0, (y - x) / (b - a)) if b - a >= 1 else 0

    def stats(self):
        """One line of text: speed, time remaining, slowest drive."""
        job, v = self.job, self.speed()
        if job is None:
            return ""
        out = []
        if v and job.total > 1 << 20:                       # tiny totals (e.g. identifying files) are not bytes: no speed
            out.append("%.0f MB/s" % (v / (1 << 20)))
            out.append(tr("bar.remaining", time=duration((job.total - job.done) / v)))
        if job.slowest:
            out.append(tr("bar.slowest", name=job.slowest))
        return join(out, "gap")


def duration(sec):
    sec = int(max(0, sec))
    if sec < 60:
        return tr("time.under_a_minute")
    h, m = sec // 3600, sec % 3600 // 60
    if h >= 48:
        return tr("time.days", days=h // 24, hours=h % 24)
    return tr("time.hours", hours=h, minutes="%02d" % m) if h else tr("time.minutes", minutes=m)
