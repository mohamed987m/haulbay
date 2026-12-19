"""The pure queue rules (core/queues.py), with the user's
own examples as tables."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core import queues, states  # noqa: E402
from app.core.queues import Member, Queue  # noqa: E402

RUN = states.DOWNLOADING
GIVE_UP = 3


def line(n, running=(), by_hand=(), paused=(), stopped=()):
    """Members #1..#n: `running` started by the queue, `by_hand` running by
    hand, `paused`, `stopped` (cancelled, not marked), the rest waiting
    (cancelled rows Start queue marked)."""
    out = []
    for i in range(1, n + 1):
        if i in running:
            out.append(Member(i, float(i), RUN, runner=True))
        elif i in by_hand:
            out.append(Member(i, float(i), RUN, runner=True, by_hand=True))
        elif i in paused:
            out.append(Member(i, float(i), states.PAUSED, runner=True))
        elif i in stopped:
            out.append(Member(i, float(i), states.CANCELLED))
        else:
            out.append(Member(i, float(i), states.CANCELLED, waiting=True))
    return out


class EffectiveTest(unittest.TestCase):
    def test_a_ticked_value_wins_an_unticked_one_follows_settings(self):
        q = Queue(1, "Main")
        self.assertEqual(queues.effective(q, 2, 4), (2, 4))
        q.max_running, q.connections = 1, 8
        self.assertEqual(queues.effective(q, 2, 4), (1, 8))


class EveryStateIsDecidedTest(unittest.TestCase):
    def test_every_state_counts_or_waits_by_the_table(self):
        # a download being processed (merging:
        # join, trim, convert) no longer holds a slot
        counting = {states.PREPARING, states.DOWNLOADING, states.CANCELLING}
        for state in states.ALL:
            m = Member(1, 1.0, state, runner=True)
            self.assertEqual(queues.counts(m), state in counting | {states.QUEUED}, state)
            self.assertFalse(queues.counts(Member(1, 1.0, state, runner=True, by_hand=True)),
                             f"{state}: a download started by hand never counts")
        self.assertTrue(queues.is_waiting(Member(1, 1.0, states.QUEUED), GIVE_UP))
        # the user's own start is queued for a moment before its runner exists
        self.assertFalse(queues.is_waiting(Member(1, 1.0, states.QUEUED, by_hand=True), GIVE_UP))
        self.assertTrue(queues.is_waiting(Member(1, 1.0, states.PAUSED, runner=True), GIVE_UP))
        self.assertFalse(queues.is_waiting(
            Member(1, 1.0, states.PAUSED, runner=True, skipped=3), GIVE_UP))
        self.assertFalse(queues.is_waiting(Member(1, 1.0, states.NEEDS_LINK), GIVE_UP))
        self.assertFalse(queues.is_waiting(Member(1, 1.0, states.FAILED), GIVE_UP))
        self.assertFalse(queues.is_waiting(Member(1, 1.0, states.CANCELLED), GIVE_UP))


class RetryInPlaceTest(unittest.TestCase):
    """A failed member waiting 10 s for its retry keeps its slot;
    one moved to the end of its queue waits for its turn again."""

    def test_a_member_whose_retry_is_due_keeps_its_slot_and_the_queue_busy(self):
        failed = Member(1, 1.0, states.FAILED, retrying=True)
        nxt = Member(2, 2.0, states.QUEUED)
        self.assertTrue(queues.counts(failed))
        self.assertEqual(queues.to_start([failed, nxt], 1, GIVE_UP), [])
        self.assertFalse(queues.finished([failed], GIVE_UP))
        self.assertFalse(queues.counts(Member(1, 1.0, states.FAILED, by_hand=True,
                                              retrying=True)), "by hand: never counts")

    def test_a_member_moved_to_the_end_waits_for_its_turn(self):
        moved = Member(1, 9.0, states.FAILED, waiting=True)
        self.assertTrue(queues.is_waiting(moved, GIVE_UP))
        self.assertEqual(queues.to_start([moved, Member(2, 2.0, states.QUEUED)], 1, GIVE_UP),
                         [2])
        self.assertTrue(queues.finished([Member(1, 9.0, states.FAILED)], GIVE_UP),
                        "a member that failed at the end is done for the queue")

    def test_the_queues_own_retries_or_the_main_setting(self):
        q = Queue(1, "Main")
        self.assertEqual(queues.effective_retries(q, 3), 3)
        q.retries = 0
        self.assertEqual(queues.effective_retries(q, 3), 0, "0 is a value of its own")


class ToStartTest(unittest.TestCase):
    def test_lowest_place_first_up_to_the_free_slots(self):
        self.assertEqual(queues.to_start(line(6), 2, GIVE_UP), [1, 2])
        self.assertEqual(queues.to_start(line(6, running=(1,)), 2, GIVE_UP), [2])
        self.assertEqual(queues.to_start(line(6, running=(1, 2)), 2, GIVE_UP), [])

    def test_downloads_started_by_hand_do_not_take_slots(self):
        # #11 started by hand runs beside the queue's own two
        members = line(11, running=(1, 2), by_hand=(11,))
        self.assertEqual(queues.to_start(members, 2, GIVE_UP), [])
        members = line(11, running=(1,), by_hand=(11, 7))
        self.assertEqual(queues.to_start(members, 2, GIVE_UP), [2])


class UserExamplesTest(unittest.TestCase):
    """Row by row."""

    def place(self, members, who, limit, by_queue, running=True):
        me = next(m for m in members if m.id == who)
        return queues.place_after_pause(me, members, limit, GIVE_UP, by_queue, running)

    def test_pausing_11_started_by_hand_keeps_its_place(self):
        members = line(11, running=(1, 2), paused=(11,))
        self.assertEqual(self.place(members, 11, 2, by_queue=False), (11.0, 0))

    def test_pausing_7_again_while_the_queue_is_at_1_and_2_keeps_its_place(self):
        members = line(10, running=(1, 2), paused=(7,))
        self.assertEqual(self.place(members, 7, 2, by_queue=False), (7.0, 0))

    def test_pausing_7_when_its_turn_has_come_moves_it_behind_9_10_11(self):
        members = line(12, running=(6, 8), paused=(7,), stopped=(1, 2, 3, 4, 5))
        pos, skipped = self.place(members, 7, 3, by_queue=True)
        self.assertTrue(11 < pos < 12, pos)
        self.assertEqual(skipped, 0)
        moved = [m if m.id != 7 else Member(7, pos, states.PAUSED, runner=True)
                 for m in members]
        self.assertEqual(queues.to_start(moved, 3, GIVE_UP), [9])

    def test_six_with_two_pausing_1_moves_it_behind_3_and_4(self):
        members = line(6, running=(2,), paused=(1,))
        pos, _ = self.place(members, 1, 2, by_queue=True)
        self.assertTrue(4 < pos < 5, pos)

    def test_at_the_end_of_the_line_a_pause_counts_a_skipped_turn(self):
        members = line(11, running=(9, 11), paused=(10,), stopped=tuple(range(1, 9)))
        pos, skipped = self.place(members, 10, 3, by_queue=True)
        self.assertEqual((pos, skipped), (12.0, 1))
        again = Member(10, pos, states.PAUSED, runner=True, skipped=skipped)
        moved = [m if m.id != 10 else again for m in members]
        self.assertEqual(queues.to_start(moved, 3, GIVE_UP), [10])   # its own slot is free
        out = Member(10, pos, states.PAUSED, runner=True, skipped=GIVE_UP)
        moved = [m if m.id != 10 else out for m in members]
        self.assertEqual(queues.to_start(moved, 3, GIVE_UP), [], "skipped out after 3")

    def test_a_pause_in_a_stopped_queue_changes_nothing(self):
        members = line(6, running=(2,), paused=(1,))
        self.assertEqual(self.place(members, 1, 2, by_queue=True, running=False), (1.0, 0))


class FinishedTest(unittest.TestCase):
    def test_finished_only_when_nothing_waits_runs_or_needs_a_link(self):
        self.assertFalse(queues.finished(line(3, running=(1,), stopped=(2, 3)), GIVE_UP))
        self.assertFalse(queues.finished(line(2, stopped=(1,)), GIVE_UP))   # #2 waits
        self.assertFalse(queues.finished([Member(1, 1.0, states.NEEDS_LINK)], GIVE_UP))
        self.assertFalse(queues.finished(line(2, by_hand=(1,), stopped=(2,)), GIVE_UP))
        self.assertTrue(queues.finished(line(2, stopped=(1, 2)), GIVE_UP))
        skipped_out = Member(1, 1.0, states.PAUSED, runner=True, skipped=GIVE_UP)
        self.assertTrue(queues.finished([skipped_out], GIVE_UP))

    def test_a_member_being_processed_frees_its_slot_but_keeps_the_queue_busy(self):
        # the next download starts while one is
        # joined, trimmed or converted; the queue still waits for that save
        members = line(3, stopped=(2, 3))
        members[0] = Member(1, 1.0, states.MERGING, runner=True)
        members[1] = Member(2, 2.0, states.CANCELLED, waiting=True)
        self.assertEqual(queues.to_start(members, 1, GIVE_UP), [2])
        self.assertFalse(queues.finished([Member(1, 1.0, states.MERGING, runner=True)],
                                         GIVE_UP))

    def test_the_next_place_is_after_the_last(self):
        self.assertEqual(queues.next_place(line(3)), 4.0)
        self.assertEqual(queues.next_place([]), 1.0)


if __name__ == "__main__":
    unittest.main()
