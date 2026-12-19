"""The schedule tick.

One daemon thread (`haulbay-schedule`) wakes every second on an Event, so
Quit stops it at once: each second it runs the due retries (10 s
after a failure), every 30 s it asks the pure `core/schedule.py` what each
queue's schedule wants at the wall-clock time of the injected clock. It
runs in the core: `--no-ui` gets the same schedule. It only calls the queue
book's public steps (start_queue, stop_queue, save_queue).
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta

from . import schedule

log = logging.getLogger("haulbay")

INTERVAL = 30.0
RETRY_STEP = 1.0


class Ticker:
    def __init__(self, book, clock=datetime.now, interval: float = INTERVAL,
                 catch_up: bool = False, on_note=None, retry_step: float = RETRY_STEP):
        """`catch_up`: Haulbay was started by the system timer (`--scheduled`);
        `on_note(queue, text)`: a late or skipped start, said to the user
        (it runs on this thread)."""
        self._book = book
        self._clock = clock
        self._interval = interval
        self._retry_step = retry_step
        self._catch_up = catch_up
        self._on_note = on_note or (lambda q, text: None)
        self._last: datetime | None = None
        self._done: dict[int, set] = {}      # queue id -> the (kind, at) that fired
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="haulbay-schedule", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 1.0) -> None:
        self._stop.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout)

    def _run(self) -> None:
        last = None
        while not self._stop.is_set():
            now = time.monotonic()
            if last is None or now - last >= self._interval:
                last = now
                self.tick()                 # the schedule, then the retries
            else:
                self._book.run_retries()
            self._stop.wait(self._retry_step)

    def tick(self) -> None:
        """One look at every queue's schedule (tests call it directly)."""
        try:
            self._tick()
        except Exception:
            log.exception("schedule tick failed")

    def _tick(self) -> None:
        now = self._clock()
        for q in self._book.all():
            done = self._done.setdefault(q.id, set())
            for d in schedule.due(q, self._last, now, frozenset(done), self._catch_up):
                done.add((d.kind, d.at))
                if d.kind == "start" and not self._book.running(q.id):
                    self._book.start_queue(q.id)
                elif d.kind == "stop" and self._book.running(q.id):
                    self._book.stop_queue(q.id)
                if d.note:
                    log.info("queue %s: %s", q.id, d.note)
                    self._on_note(q, d.note)
            # one locked step, never over a save made meanwhile
            self._book.update_queue(q.id, lambda fresh: schedule.after_run(fresh, now)
                                    if schedule.finished(fresh, now) else fresh)
            # a repeating schedule's old occurrences are never asked for again
            done.difference_update({x for x in done if x[1] < now - timedelta(days=2)})
        self._last = now
        self._catch_up = False
        self._book.run_retries()        # the same tick runs the due retries
