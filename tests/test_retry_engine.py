"""Retries with the real engine
and queue book, the localhost file fixture and an injected clock. A failed
download is continued after its wait with its kept parts, never re-detected
(it never waits for a link); the user's own Continue resets the count.
The wait is 10 s and the slot is kept meanwhile; after the last
try it moves to the end of its queue, and failing at the end gives up while
it stays in its queue (done for the queue)."""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_file_jobs import FileJobCase, setUpModule, tearDownModule  # noqa: E402,F401
from test_pipeline import wait_for  # noqa: E402

from app import file_jobs  # noqa: E402
from app.files import fetcher  # noqa: E402
from app.core import states  # noqa: E402
from app.core.queue_book import QueueBook  # noqa: E402
from app.core.queues import MAIN  # noqa: E402

DEAD = "http://127.0.0.1:1/gone.bin"       # nothing listens: it fails at once


class RetryEngineTest(FileJobCase):
    def setUp(self):
        super().setUp()
        self.book = QueueBook(self.engine, self.engine.history, self.settings)
        self.addCleanup(self.book.close)
        self.now = [1000.0]
        self.book.clock = lambda: self.now[0]

    def add(self, url):
        job = file_jobs.new_file_job(url, capture=file_jobs.capture_for(url),
                                     out_dir=self.base, name="")
        self.book.place_new(job, by_hand=True, queue_id=MAIN)
        return self.engine.submit(job)

    def tick(self, seconds):
        self.now[0] += seconds
        self.book.run_retries()
        self.book.settle()

    def failed(self, job, timeout=60):
        self.assertTrue(wait_for(lambda: job.state == states.FAILED, timeout), job.state)
        self.book.settle()

    def test_a_dropped_download_continues_after_10_s_with_its_kept_parts(self):
        # the in-download waits (1+2+4+8 s per range) took
        # 106 s here; the real values are pinned in test_files_transport
        backoff = mock.patch.object(fetcher, "BACKOFF", (0.05,) * 4)
        backoff.start()
        self.addCleanup(backoff.stop)
        self.site.drops = 1000
        self.addCleanup(setattr, self.site, "drops", 0)
        job = self.add(self.site.url("/drop/big.bin"))
        self.failed(job, 120)
        self.assertTrue(self.parts_left(), "the parts are kept")
        self.assertEqual(job.note, "Retry 1 of 3 in 10 s")
        self.site.drops = 0
        asked = len(self.site.requests)
        self.tick(9)
        self.assertEqual(job.state, states.FAILED, "not before its 10 s")
        self.tick(2)
        self.assertEqual(self.finished(job, 120), states.DONE, job.error)   # never needs_link
        self.assert_same(job.path, "big.bin")
        ranges = [r.byte_range for r in self.site.requests[asked:] if r.method == "GET"]
        self.assertTrue(any(r and not r.startswith("bytes=0-") for r in ranges), ranges)
        self.assertEqual(self.book.retries.tries(job.id), 0, "a success resets the count")

    def test_after_the_last_try_at_the_end_it_gives_up_and_stays_in_its_queue(self):
        # it is not removed from its queue
        self.settings.retries = 1
        job = self.add(DEAD)
        self.failed(job)
        self.tick(11)
        self.failed(job)
        self.assertTrue(job.error.startswith("Gave up after 1 retry: "), job.error)
        self.assertEqual(job.queue_id, MAIN)
        row = next(r for r in self.engine.history.recent() if r["id"] == job.id)
        self.assertTrue(row["error"].startswith("Gave up after 1 retry"), row["error"])
        self.assertEqual(row["queue_id"], MAIN)
        self.tick(10_000)
        self.assertEqual(job.state, states.FAILED, "nothing more after giving up")

    def test_the_users_continue_resets_the_count(self):
        self.settings.retries = 1
        job = self.add(DEAD)
        self.failed(job)
        self.assertTrue(self.book.retries.pending(job.id))
        self.assertTrue(self.engine.continue_job(job.id, by_hand=True))   # the user's Continue
        self.failed(job)
        self.assertTrue(self.book.retries.pending(job.id), "a fresh count: retried again")
        self.assertNotIn("Gave up", job.error)

    def test_without_a_kept_link_nothing_is_scheduled(self):
        # parts and link deleted at stop (zero retention)
        self.settings.retries = 3
        job = self.add(DEAD)
        with mock.patch.object(self.engine, "has_capture", return_value=False):
            self.failed(job)
        self.assertFalse(self.book.retries.pending(job.id))
        self.assertEqual(job.note, "")

    def test_after_giving_up_nothing_is_left_over(self):
        self.settings.retries = 1
        job = self.add(DEAD)
        self.failed(job)
        self.tick(11)               # retry 1 runs, fails again: given up
        self.failed(job)
        self.assertIn("Gave up", job.error)
        self.assertEqual(self.book.retries.tries(job.id), 0, "nothing left over")

    def queued(self, url):
        """A download its queue starts (not the user's)."""
        job = file_jobs.new_file_job(url, capture=file_jobs.capture_for(url),
                                     out_dir=self.base, name="")
        self.book.place_new(job, by_hand=False, queue_id=MAIN)
        return self.engine.submit(job, start=False)

    def finishes(self):
        seen = []
        self.book.on_finished.append(lambda q, saved, failed: seen.append((saved, failed)))
        return seen

    def test_the_summary_counts_a_download_once_however_often_it_was_tried(self):
        # one file retried and given up is "1 failed", not one per try
        self.settings.retries = 1
        seen = self.finishes()
        job = self.queued(DEAD)
        self.book.start_queue(MAIN)
        self.failed(job)
        self.tick(11)
        self.failed(job)
        self.assertIn("Gave up", job.error)
        self.assertEqual(seen, [(0, 1)])

    def test_a_retry_in_a_stopped_queue_runs_once_the_queue_starts(self):
        # it waited for ever and Start queue said "nothing to start"
        job = self.queued(DEAD)
        self.book.start_queue(MAIN)
        self.failed(job)
        self.book.stop_queue(MAIN)
        self.book.settle()
        self.tick(11)
        self.assertEqual(job.note, "Retry waits until its queue starts")
        self.book.start_queue(MAIN)
        self.book.settle()
        self.assertTrue(self.book.running(MAIN))
        self.tick(1)
        self.failed(job)
        self.assertEqual(job.note, "Retry 2 of 3 in 10 s")

    def test_a_retry_dropped_at_its_time_lets_the_queue_finish(self):
        # the dropped retry kept its queue "running" for ever
        seen = self.finishes()
        job = self.queued(DEAD)
        self.book.start_queue(MAIN)
        self.failed(job)
        self.assertEqual(seen, [], "a retry is due")
        with mock.patch.object(self.engine, "has_capture", return_value=False):
            self.tick(11)
        self.assertFalse(self.book.running(MAIN))
        self.assertEqual(seen, [(0, 1)])

    def test_a_retry_whose_link_expired_is_counted_once_as_failed(self):
        # the queue thread ends the retry's wait; the
        # queue must not finish on the needs-link step and lose the failure
        seen = self.finishes()
        job = self.queued(DEAD)
        self.book.start_queue(MAIN)
        self.failed(job)

        # the retry is due (its link was kept), but the link is gone when its
        # Continue looks: the engine waits for a fresh one
        kept = iter([True])
        with mock.patch.object(self.engine, "has_capture",
                               side_effect=lambda j: next(kept, False)):
            self.tick(11)
        self.book.settle()
        self.assertEqual(job.state, states.FAILED)
        self.assertIn("expired", job.error)
        self.assertFalse(self.book.running(MAIN))
        self.assertEqual(seen, [(0, 1)])
        self.assertEqual(self.book.retries.tries(job.id), 0)

    def test_a_retry_that_ends_up_needing_a_link_starts_a_fresh_count(self):
        # the browser's fresh link is the user's own act
        job = self.add(DEAD)
        self.failed(job)
        self.tick(11)
        self.failed(job)
        self.assertEqual(self.book.retries.tries(job.id), 1)
        self.book.changed(job, states.QUEUED, states.NEEDS_LINK, "link_expired")
        self.book.settle()
        self.assertEqual(self.book.retries.tries(job.id), 0)
        self.assertFalse(self.book.retries.pending(job.id))

    def test_zero_retries_means_none(self):
        self.settings.retries = 0
        job = self.add(DEAD)
        self.failed(job)
        self.tick(10_000)
        self.assertEqual(job.state, states.FAILED)
        self.assertEqual(job.queue_id, MAIN, "not given up either: it stays in its queue")

    def test_the_slot_is_kept_while_the_retry_waits(self):
        # the next member is NOT started during the 10 s
        self.settings.max_running = 1
        a, b = self.queued(DEAD), self.queued(DEAD)
        self.book.start_queue(MAIN)
        self.failed(a)
        self.assertEqual(a.note, "Retry 1 of 3 in 10 s")
        self.assertEqual(b.state, states.QUEUED)
        self.assertFalse(self.engine.runner_alive(b.id), "the failed one keeps its slot")
        self.tick(5)
        self.assertFalse(self.engine.runner_alive(b.id))

    def test_after_its_retries_it_moves_to_the_end_and_the_next_one_starts(self):
        self.settings.max_running = 1
        self.settings.retries = 1
        seen = self.finishes()
        a, b = self.queued(DEAD), self.queued(DEAD)
        self.book.start_queue(MAIN)
        self.failed(a)
        self.tick(11)                    # a's one retry fails: to the end, b's turn
        self.failed(a)
        self.assertGreater(a.queue_pos, b.queue_pos, "a is at the end now")
        self.assertEqual(a.queue_id, MAIN)
        self.assertNotIn("Gave up", a.error or "")
        self.assertTrue(wait_for(lambda: b.state != states.QUEUED, 30), "b started")
        # b fails its tries too and goes behind a; a fails at the end: done
        for _ in range(8):
            self.assertTrue(wait_for(lambda: a.state == b.state == states.FAILED, 60))
            self.book.settle()
            if not self.book.running(MAIN):
                break
            self.tick(11)
        self.assertFalse(self.book.running(MAIN), (a.note, b.note, a.error, b.error))
        self.assertIn("Gave up", a.error)
        self.assertIn("Gave up", b.error)
        self.assertEqual((a.queue_id, b.queue_id), (MAIN, MAIN))
        self.assertEqual(seen, [(0, 2)], "each counted once, as failed")

    # the engine writes a job's state
    # first and tells the book afterwards; a download that fails within a
    # few ms is FAILED while its notice still waits in the book's inbox.
    # These tests hold the notices back so that gap is exact, not a race.
    def hold_notices(self, job):
        held, real = [], self.book.changed

        def changed(j, *args):
            if j.id == job.id:
                held.append((j, *args))
            else:
                real(j, *args)
        self.book.changed = changed

        def release():
            self.book.changed = real
            for args in held:
                real(*args)
            self.book.settle()
        return release

    def test_a_failure_the_queue_has_not_seen_yet_never_finishes_the_queue(self):
        self.settings.retries = 1
        seen = self.finishes()
        job = self.queued(DEAD)
        release = self.hold_notices(job)
        self.book.start_queue(MAIN)
        self.assertTrue(wait_for(lambda: job.state == states.FAILED
                                 and not self.engine.runner_alive(job.id), 30), job.state)
        self.book.add_waiting(MAIN)          # any later step looks at the queue
        self.book.settle()
        self.assertTrue(self.book.running(MAIN), "its failure is not handled yet")
        self.assertEqual(seen, [])
        release()
        self.assertTrue(self.book.retries.pending(job.id), "its retry is due in 10 s")
        self.assertTrue(self.book.running(MAIN), "a retry is due: not finished")

    def test_a_retry_that_failed_unseen_keeps_its_slot_and_then_moves_to_the_end(self):
        # the same-state round trip: failed -> queued -> preparing -> failed
        self.settings.max_running = 1
        self.settings.retries = 1
        a, b = self.queued(DEAD), self.queued(DEAD)
        self.book.start_queue(MAIN)
        self.failed(a)
        release = self.hold_notices(a)
        self.tick(11)                        # a's one retry starts and fails, unseen
        self.assertTrue(wait_for(lambda: a.state == states.FAILED
                                 and not self.engine.runner_alive(a.id), 30), a.state)
        self.book.add_waiting(MAIN)
        self.book.settle()
        self.assertEqual(b.state, states.QUEUED, "a's slot is still a's")
        self.assertFalse(self.engine.runner_alive(b.id))
        release()
        self.assertNotIn("Gave up", a.error or "", "b was still waiting: a goes to the end")
        self.assertGreater(a.queue_pos, b.queue_pos, "a is at the end now")
        self.assertTrue(wait_for(lambda: b.state != states.QUEUED, 30), "b's turn")

    def test_each_accepted_change_counts_once_and_its_notice_carries_the_number(self):
        job = self.queued(DEAD)
        notices = []
        real = self.book.changed
        self.book.changed = lambda j, *args: (notices.append(args), real(j, *args))
        before = job.state_seq
        self.assertFalse(self.engine.transition(job, states.MERGING, "test"), "refused")
        self.assertEqual(job.state_seq, before, "a refused move is no change")
        self.assertEqual(notices, [])
        self.assertTrue(self.engine.transition(job, states.PREPARING, "test"))
        self.assertEqual(job.state_seq, before + 1)
        self.assertEqual(notices, [(states.QUEUED, states.PREPARING, "test", before + 1)])
        self.book.settle()
        self.assertEqual(job.seen_seq, job.state_seq, "its step ran: seen")

    def test_changes_made_before_the_book_existed_never_hold_the_queue(self):
        self.engine.queue_book = None              # as if no book yet: no notices
        job = self.queued(DEAD)
        self.engine.transition(job, states.PREPARING, "test")
        self.assertGreater(job.state_seq, job.seen_seq)
        book = QueueBook(self.engine, self.engine.history, self.settings)
        self.addCleanup(book.close)
        self.assertEqual(job.seen_seq, job.state_seq, "seen: it holds no slot")

    def test_the_queues_own_retries_win(self):
        from app.core.queues import Queue
        self.book.update_queue(MAIN, lambda q: Queue(**{**vars(q), "retries": 0}))
        job = self.queued(DEAD)
        self.book.start_queue(MAIN)
        self.failed(job)
        self.assertFalse(self.book.retries.pending(job.id), "its queue says 0 retries")


if __name__ == "__main__":
    unittest.main()
