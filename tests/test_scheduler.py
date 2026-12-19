"""The 30 s schedule
tick. An injected clock; the queue book's few calls are recorded. The tick
starts and stops queues once per occurrence, passes the notes on, switches
a one-time schedule off after it ran, and its thread stops within 1 s."""

import os
import sys
import threading
import time
import unittest
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core.queues import Queue  # noqa: E402
from app.core.scheduler import Ticker  # noqa: E402

T = datetime.fromisoformat


class Book:
    """The queue book's surface the tick uses (its rules are tested in
    test_queue_book); records what the tick asked for."""

    def __init__(self, *queues):
        self.queues = {q.id: q for q in queues}
        self.on = set()
        self.calls = []

    def all(self):
        return list(self.queues.values())

    retry_runs = 0

    def run_retries(self):
        self.retry_runs += 1

    def queue(self, qid):
        return self.queues.get(qid)

    def running(self, qid):
        return qid in self.on

    def start_queue(self, qid):
        self.calls.append(("start", qid))
        self.on.add(qid)

    def stop_queue(self, qid):
        self.calls.append(("stop", qid))
        self.on.discard(qid)

    def update_queue(self, qid, change):
        q = change(self.queues[qid])
        if q is not self.queues[qid]:
            self.calls.append(("save", q.id, q.enabled, q.start_at))
            self.queues[q.id] = q


class Clock:
    def __init__(self, at):
        self.at = T(at)

    def __call__(self):
        return self.at

    def go(self, seconds):
        self.at += timedelta(seconds=seconds)


def ticker(book, clock, **kw):
    notes = []
    t = Ticker(book, clock=clock, on_note=lambda q, text: notes.append((q.name, text)), **kw)
    return t, notes


class TickTest(unittest.TestCase):
    def test_a_one_time_schedule_starts_stops_once_and_switches_off(self):
        book = Book(Queue(2, "Night", start_at="2026-11-12T01:00", stop_at="2026-11-12T05:00",
                          enabled=True))
        clock = Clock("2026-11-12T00:59:40")
        t, notes = ticker(book, clock)
        t.tick()
        clock.go(30)
        t.tick()
        clock.go(30)
        t.tick()
        self.assertEqual(book.calls, [("start", 2)])
        clock.at = T("2026-11-12T05:00:10")
        t.tick()
        self.assertEqual(book.calls, [("start", 2), ("stop", 2), ("save", 2, False, None)])
        self.assertEqual(notes, [])
        clock.go(30)
        t.tick()
        self.assertEqual(len(book.calls), 3)

    def test_a_queue_already_running_is_not_started_again(self):
        book = Book(Queue(2, "Night", start_at="2026-01-01T01:00", enabled=True, repeat=True))
        book.on.add(2)
        clock = Clock("2026-11-12T00:59:50")
        t, _notes = ticker(book, clock)
        t.tick()
        clock.go(30)
        t.tick()
        self.assertEqual(book.calls, [])

    def test_a_late_start_passes_its_note_on(self):
        book = Book(Queue(2, "Night", start_at="2026-11-12T01:00", enabled=True))
        clock = Clock("2026-11-12T03:00")
        t, notes = ticker(book, clock)
        t.tick()            # launch: a one-time start missed while closed
        self.assertEqual(book.calls[0], ("start", 2))
        self.assertEqual(notes[0][0], "Night")
        self.assertIn("Started late", notes[0][1])

    def test_catch_up_is_for_the_first_tick_only(self):
        book = Book(Queue(2, "Night", start_at="2026-01-01T01:00", enabled=True, repeat=True))
        clock = Clock("2026-11-12T03:00")
        t, _notes = ticker(book, clock, catch_up=True)
        t.tick()
        self.assertEqual(book.calls, [("start", 2)])
        book.on.clear()
        clock.go(30)
        t.tick()
        self.assertEqual(book.calls, [("start", 2)])

    def test_every_tick_runs_the_due_retries(self):
        # the same 30 s tick
        book = Book()
        t, _notes = ticker(book, Clock("2026-11-12T03:00"))
        t.tick()
        t.tick()
        self.assertEqual(book.retry_runs, 2)

    def test_the_thread_runs_the_retries_every_second_and_the_schedule_less_often(self):
        # a retry runs 10 s after its failure, not at the next 30 s tick
        book = Book()
        ticks = []
        t, _notes = ticker(book, Clock("2026-11-12T03:00"), interval=30.0, retry_step=0.05)
        t.tick = lambda: ticks.append(1)
        t.start()
        self.addCleanup(t.stop)
        end = time.monotonic() + 5
        while book.retry_runs < 5 and time.monotonic() < end:
            time.sleep(0.02)
        self.assertGreaterEqual(book.retry_runs, 5)
        self.assertEqual(len(ticks), 1, "the schedule itself still every 30 s")

    def test_the_thread_stops_within_one_second(self):
        book = Book()
        t, _notes = ticker(book, Clock("2026-11-12T03:00"))
        t.start()
        self.assertTrue(any(th.name == "haulbay-schedule" for th in threading.enumerate()))
        began = time.monotonic()
        t.stop()
        self.assertLess(time.monotonic() - began, 1.0)
        self.assertFalse(any(th.name == "haulbay-schedule" for th in threading.enumerate()))

    def test_an_error_in_one_tick_does_not_end_the_thread(self):
        book = Book(Queue(2, "Night", start_at="2026-11-12T01:00", enabled=True))
        book.start_queue = lambda qid: (_ for _ in ()).throw(RuntimeError("x"))
        t, _notes = ticker(book, Clock("2026-11-12T01:00:10"))
        with self.assertLogs("haulbay", "ERROR"):
            t.tick()          # logged, the next tick runs as usual


if __name__ == "__main__":
    unittest.main()
