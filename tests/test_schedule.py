"""The pure
schedule rules. Local wall-clock times in, decisions out: on time, late
(missed while closed or asleep), skipped (too old, or its stop passed too),
around midnight, overnight (stop before start), a DST day, a backwards
clock jump, once / repeat / remember / switched off."""

import os
import sys
import unittest
from datetime import datetime, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core import schedule  # noqa: E402
from app.core.queues import Queue  # noqa: E402

T = datetime.fromisoformat
TICK = timedelta(seconds=30)


def q(start=None, stop=None, enabled=True, repeat=False, remember=False):
    return Queue(id=2, name="Night", start_at=start, stop_at=stop,
                 enabled=enabled, repeat=repeat, remember=remember)


def actions(queue, last, now, done=frozenset(), catch_up=False):
    return [(d.kind, d.note) for d in schedule.due(queue, last, now, done, catch_up)]


class DueTest(unittest.TestCase):
    def test_switched_off_or_empty_does_nothing(self):
        now = T("2026-11-12T01:00:10")
        self.assertEqual(actions(q("2026-11-12T01:00", enabled=False), now - TICK, now), [])
        self.assertEqual(actions(q(), now - TICK, now), [])

    def test_a_one_time_start_on_time(self):
        queue = q("2026-11-12T01:00")
        self.assertEqual(actions(queue, T("2026-11-12T00:59:40"), T("2026-11-12T00:59:50")), [])
        self.assertEqual(actions(queue, T("2026-11-12T00:59:50"), T("2026-11-12T01:00:20")),
                         [("start", "")])

    def test_each_occurrence_fires_once(self):
        queue = q("2026-11-12T01:00")
        d = schedule.due(queue, T("2026-11-12T00:59:50"), T("2026-11-12T01:00:20"))
        done = frozenset({(d[0].kind, d[0].at)})
        self.assertEqual(actions(queue, T("2026-11-12T01:00:20"), T("2026-11-12T01:00:50"),
                                 done), [])

    def test_a_start_missed_by_a_sleep_starts_late(self):
        out = actions(q("2026-11-11T23:50"), T("2026-11-11T23:40:00"), T("2026-11-12T00:10:00"))
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0][0], "start")
        self.assertIn("Started late", out[0][1])
        self.assertIn("23:50", out[0][1])

    def test_a_one_time_start_missed_while_closed_starts_at_launch(self):
        out = actions(q("2026-11-12T01:00"), None, T("2026-11-12T06:00"))
        self.assertEqual([k for k, _n in out], ["start"])
        self.assertIn("Started late", out[0][1])

    def test_older_than_12_hours_is_skipped_with_a_note(self):
        out = actions(q("2026-11-11T01:00"), None, T("2026-11-12T06:00"))
        self.assertEqual([k for k, _n in out], ["skip"])
        self.assertIn("Skipped the start of 01:00", out[0][1])

    def test_a_start_whose_stop_passed_too_is_skipped(self):
        out = actions(q("2026-11-12T01:00", "2026-11-12T05:00"), None, T("2026-11-12T06:00"))
        self.assertEqual([k for k, _n in out], ["skip", "stop"])
        self.assertIn("stop time 05:00 has passed", out[0][1])

    def test_stop_only_and_start_and_stop(self):
        self.assertEqual(actions(q(None, "2026-11-12T05:00"),
                                 T("2026-11-12T04:59:50"), T("2026-11-12T05:00:20")),
                         [("stop", "")])
        queue = q("2026-11-12T01:00", "2026-11-12T05:00")
        self.assertEqual(actions(queue, T("2026-11-12T00:59:50"), T("2026-11-12T01:00:20")),
                         [("start", "")])
        self.assertEqual(actions(queue, T("2026-11-12T04:59:50"), T("2026-11-12T05:00:20"),
                                 frozenset({("start", T("2026-11-12T01:00"))})),
                         [("stop", "")])

    def test_repeat_uses_the_times_of_day_every_day(self):
        queue = q("2026-01-01T01:00", "2026-01-01T05:00", repeat=True)
        for day in ("2026-11-12", "2026-11-13"):
            self.assertEqual(actions(queue, T(day + "T00:59:50"), T(day + "T01:00:20")),
                             [("start", "")])
            self.assertEqual(actions(queue, T(day + "T04:59:50"), T(day + "T05:00:20")),
                             [("stop", "")])

    def test_repeat_overnight_stop_before_start(self):
        queue = q("2026-01-01T23:00", "2026-01-01T06:00", repeat=True)
        self.assertEqual(actions(queue, T("2026-11-12T22:59:50"), T("2026-11-12T23:00:20")),
                         [("start", "")])
        self.assertEqual(actions(queue, T("2026-11-13T05:59:50"), T("2026-11-13T06:00:20")),
                         [("stop", "")])

    def test_around_midnight(self):
        queue = q("2026-01-01T00:00", repeat=True)
        self.assertEqual(actions(queue, T("2026-11-12T23:59:50"), T("2026-11-13T00:00:20")),
                         [("start", "")])

    def test_repeat_at_launch_catches_up_only_when_the_timer_started_it(self):
        queue = q("2026-01-01T01:00", repeat=True)
        now = T("2026-11-12T03:00")
        self.assertEqual(actions(queue, None, now), [])     # opened by hand: no surprise
        out = actions(queue, None, now, catch_up=True)       # the system timer (--scheduled)
        self.assertEqual([k for k, _n in out], ["start"])

    def test_the_timer_launch_a_minute_early_says_nothing(self):
        # yesterday's occurrence of a daily start is not "skipped"
        queue = q("2026-01-01T01:00", repeat=True)
        self.assertEqual(actions(queue, None, T("2026-11-12T00:59:10"), catch_up=True), [])

    def test_a_dst_day_spring_forward_still_fires(self):
        # the wall clock jumps 02:00 -> 03:00: a 02:30 start is inside the gap
        queue = q("2026-03-29T02:30")
        out = actions(queue, T("2026-03-29T01:59:50"), T("2026-03-29T03:00:20"))
        self.assertEqual([k for k, _n in out], ["start"])

    def test_a_backwards_clock_jump_fires_nothing_twice(self):
        queue = q("2026-01-01T01:30", repeat=True)
        first = schedule.due(queue, T("2026-11-12T01:29:50"), T("2026-11-12T01:30:20"))
        done = frozenset({(first[0].kind, first[0].at)})
        # the clock goes back an hour (fall back), then passes 01:30 again
        self.assertEqual(actions(queue, T("2026-11-12T01:30:20"), T("2026-11-12T00:30:30"),
                                 done), [])
        self.assertEqual(actions(queue, T("2026-11-12T01:29:50"), T("2026-11-12T01:30:20"),
                                 done), [])


class AfterRunTest(unittest.TestCase):
    NOW = T("2026-11-12T05:00:20")

    def test_a_one_time_schedule_is_done_after_its_last_time(self):
        queue = q("2026-11-12T01:00", "2026-11-12T05:00")
        self.assertFalse(schedule.finished(queue, T("2026-11-12T01:00:20")))
        self.assertTrue(schedule.finished(queue, self.NOW))
        self.assertFalse(schedule.finished(q("2026-01-01T01:00", repeat=True), self.NOW))
        self.assertFalse(schedule.finished(q(enabled=False), self.NOW))

    def test_once_switches_off_and_clears_the_times(self):
        out = schedule.after_run(q("2026-11-12T01:00", "2026-11-12T05:00"), self.NOW)
        self.assertEqual((out.enabled, out.start_at, out.stop_at), (False, None, None))

    def test_remember_keeps_the_times_on_the_next_day_switched_off(self):
        out = schedule.after_run(q("2026-11-12T01:00", "2026-11-12T05:00", remember=True),
                                 self.NOW)
        self.assertEqual((out.enabled, out.start_at, out.stop_at),
                         (False, "2026-11-13T01:00", "2026-11-13T05:00"))

    def test_repeat_stays_on(self):
        queue = q("2026-01-01T01:00", repeat=True)
        self.assertIs(schedule.after_run(queue, self.NOW), queue)


class NextStartTest(unittest.TestCase):
    def test_the_system_timer_calendar_lines(self):
        queues = [q("2026-11-12T01:00"), q("2026-01-01T23:30", repeat=True),
                  q("2026-11-12T02:00", enabled=False), q(None, "2026-11-12T05:00")]
        # a minute early, so Haulbay is running when the tick reaches the time
        self.assertEqual(schedule.timer_calendar(queues, T("2026-11-11T20:00")),
                         ["2026-11-12 00:59:00", "*-*-* 23:29:00"])

    def test_a_past_one_time_start_needs_no_timer(self):
        self.assertEqual(schedule.timer_calendar([q("2026-11-10T01:00")],
                                                 T("2026-11-11T20:00")), [])


if __name__ == "__main__":
    unittest.main()
