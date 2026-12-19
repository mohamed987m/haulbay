"""The queue book with the real engine (core/queue_book.py).

A localhost site serves fake HLS streams whose segments wait until the
test releases them, so the test can look at what runs. The fake parts
cannot be merged: a released download ends `failed` at the merge, which is
enough to free its slot."""

import http.server
import os
import shutil
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.store import settings as cfg  # noqa: E402
from app.context import App  # noqa: E402
from app.core import states  # noqa: E402
from app.core.queue_book import QueueBook  # noqa: E402
from app.hls.capture import Capture  # noqa: E402
from test_pipeline import GOOD_HEADERS, wait_for  # noqa: E402
from helpers import make_engine  # noqa: E402

SEGMENTS = 3


class HeldHandler(http.server.BaseHTTPRequestHandler):
    release = None      # threading.Event

    def log_message(self, *a):
        pass

    def _send(self, body, ctype):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.split("?")[0].endswith(".m3u8"):
            lines = ["#EXTM3U", "#EXT-X-TARGETDURATION:1", "#EXT-X-PLAYLIST-TYPE:VOD"]
            for i in range(SEGMENTS):
                lines += ["#EXTINF:1.0,", f"seg{i}.ts"]
            self._send(("\n".join(lines + ["#EXT-X-ENDLIST"]) + "\n").encode(),
                       "application/vnd.apple.mpegurl")
            return
        self.release.wait(30)
        self._send(b"\x00" * 188, "video/mp2t")


class QueueBookCase(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="hb-qbook-")
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))
        self.release = threading.Event()
        self.addCleanup(self.release.set)
        handler = type("Bound", (HeldHandler,), {"release": self.release})
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.engine, self.settings = make_engine(self, self.work, cfg.Settings(
            output_dir=os.path.join(self.work, "out"), concurrency=2, max_running=1))
        self.book = QueueBook(self.engine, self.engine.history, self.settings)
        self.addCleanup(self.book.close)
        self.n = 0

    def job(self):
        self.n += 1
        cap = Capture(headers=dict(GOOD_HEADERS), user_agent="FF",
                      captured_at=1, origin_host="127.0.0.1")
        return App.__new__(App).create_job(
            stream_url=f"{self.base}/j{self.n}/out.m3u8", capture=cap, mode="full",
            start=None, end=None, exact=False, quality="",
            title=f"Q {self.n}", filename_base=f"Q {self.n}",
            out_dir=os.path.join(self.work, "out"),
            page_url="https://page.test/watch/42", is_master=False)

    def running(self, job):
        return self.engine.runner_alive(job.id) and job.state in states.RUNNING

    def settle_until(self, cond, timeout=20):
        def check():
            self.book.settle()
            return cond()
        return wait_for(check, timeout, step=0.02)


class IdleTickTest(QueueBookCase):
    def test_the_every_second_tick_posts_nothing_without_a_due_retry(self):
        # review: the schedule thread's tick started the worker for nothing
        before = {t for t in threading.enumerate() if t.name == "haulbay-queue"}
        self.book.run_retries()
        after = {t for t in threading.enumerate() if t.name == "haulbay-queue"}
        self.assertEqual(after - before, set())


class NewDownloadTest(QueueBookCase):
    def test_a_new_download_runs_at_once_and_joins_the_main_queue_last(self):
        a, b = self.job(), self.job()
        self.engine.submit(a)
        self.engine.submit(b)              # the queue is stopped and its limit is 1
        self.assertTrue(self.settle_until(lambda: self.running(a) and self.running(b)))
        self.assertEqual((a.queue_id, b.queue_id), (1, 1))
        self.assertLess(a.queue_pos, b.queue_pos)
        self.assertTrue(a.by_hand and b.by_hand)
        self.assertFalse(self.book.running(1))
        rows = {r["id"]: r for r in self.engine.history.queue_members(1)}
        self.assertEqual(rows[b.id]["queue_pos"], b.queue_pos)


class StartAndStopTest(QueueBookCase):
    def add_waiting(self, k):
        jobs = [self.job() for _ in range(k)]
        for j in jobs:
            self.engine.submit(j, start=False)
        return jobs

    def test_start_runs_the_limit_and_the_next_follows_when_one_ends(self):
        finished = []
        self.book.on_finished.append(lambda q, saved, failed: finished.append((q.id, saved, failed)))
        self.settings.retries = 0     # the fake parts fail; a due retry is not "finished"
        a, b, c = self.add_waiting(3)
        self.assertTrue(all(j.state == states.QUEUED and not j.by_hand for j in (a, b, c)))
        self.book.start_queue(1)
        self.assertTrue(self.settle_until(lambda: self.running(a)))
        self.assertFalse(self.engine.runner_alive(b.id) or self.engine.runner_alive(c.id))
        self.assertEqual(self.book.summary(1), (1, 2))      # the status line's part
        self.release.set()
        self.assertTrue(self.settle_until(
            lambda: all(j.state in states.RESTING for j in (a, b, c)), 60))
        self.assertFalse(self.book.running(1), "a finished queue is stopped again")
        self.assertEqual(finished, [(1, 0, 3)])     # the fake parts never merge

    def test_the_next_starts_while_one_is_processed_and_the_queue_waits_for_it(self):
        # a download whose parts are all in and
        # that is being joined, trimmed or converted frees its slot; the
        # queue is finished (after-finish actions) only when the save ends
        finished = []
        self.book.on_finished.append(lambda q, saved, failed: finished.append(q.id))
        self.settings.retries = 0
        hold = threading.Event()
        self.addCleanup(hold.set)

        # the processing step is held by the test (the fake parts then fail it)
        self.engine.set_test_hooks(on_assemble=lambda job: hold.wait(30))
        self.addCleanup(self.engine.set_test_hooks)
        a, b = self.add_waiting(2)
        self.book.start_queue(1)
        self.release.set()
        self.assertTrue(self.settle_until(lambda: a.state == states.MERGING))
        self.assertTrue(self.settle_until(lambda: self.engine.runner_alive(b.id)),
                        "the next download waited for the processing to end")
        self.assertEqual(a.state, states.MERGING)
        self.assertTrue(self.settle_until(lambda: b.state == states.MERGING))
        self.book.settle()
        self.assertEqual(finished, [], "finished while a save was still running")
        self.assertTrue(self.book.running(1))
        hold.set()
        self.assertTrue(self.settle_until(
            lambda: all(j.state in states.RESTING for j in (a, b)), 30))
        self.assertTrue(self.settle_until(lambda: finished == [1]))

    def test_a_queue_with_a_retry_due_is_not_finished(self):
        # Q7 (ARCHITECTURE section 6): "no retry is due" is part of finished
        finished = []
        self.book.on_finished.append(lambda q, saved, failed: finished.append(q.id))
        a, = self.add_waiting(1)
        self.book.start_queue(1)
        self.release.set()
        self.assertTrue(self.settle_until(lambda: a.state == states.FAILED, 60))
        self.book.settle()
        self.assertTrue(self.book.retries.pending(a.id))
        self.assertTrue(self.book.running(1))
        self.assertEqual(finished, [])

    def test_stop_never_reports_the_queue_finished_and_an_empty_start_does_nothing(self):
        finished = []
        self.book.on_finished.append(lambda q, saved, failed: finished.append(q.id))
        self.book.start_queue(1)                    # nothing waits
        self.book.settle()
        self.assertFalse(self.book.running(1))
        a, = self.add_waiting(1)
        self.book.start_queue(1)
        self.assertTrue(self.settle_until(lambda: self.running(a)))
        self.book.stop_queue(1)
        self.assertTrue(self.settle_until(lambda: a.state == states.CANCELLED))
        self.assertEqual(finished, [])

    def test_quit_never_reports_a_running_queue_finished(self):
        # Quit cancels every member; that is not a natural finish
        finished = []
        self.book.on_finished.append(lambda q, saved, failed: finished.append(q.id))
        a, = self.add_waiting(1)
        self.book.start_queue(1)
        self.assertTrue(self.settle_until(lambda: self.running(a)))
        self.engine.quit_jobs()
        self.assertTrue(self.settle_until(lambda: a.state == states.CANCELLED))
        self.book.settle()
        self.assertEqual(finished, [])

    def test_add_to_queue_saves_it_paused_from_the_first_moment(self):
        # "Add to queue" adds the download paused; a
        # stopped queue keeps it so, Resume or Start queue starts it
        a = self.job()
        self.engine.submit(a, start=False, paused=True)
        self.assertEqual(a.state, states.PAUSED)
        rows = {r["id"]: r for r in self.engine.history.queue_members(1)}
        self.assertEqual(rows[a.id]["state"], states.PAUSED)
        self.book.settle()
        self.assertEqual(a.state, states.PAUSED)
        self.assertFalse(self.engine.runner_alive(a.id))
        self.assertEqual(self.book.summary(1), (0, 1), "it waits in the main queue")
        self.assertTrue(self.engine.resume(a.id))
        self.assertTrue(self.settle_until(lambda: self.running(a)))
        self.assertTrue(a.by_hand)

    def test_start_queue_starts_the_downloads_added_paused(self):
        # a common flow: Add to queue twice (paused), then
        # Start queue: the first starts at once (limit 1), the next follows
        self.settings.retries = 0
        a, b = self.job(), self.job()
        for j in (a, b):
            self.engine.submit(j, start=False, paused=True)
        self.book.settle()
        self.assertEqual((a.state, b.state), (states.PAUSED, states.PAUSED))
        self.book.start_queue(1)
        self.assertTrue(self.settle_until(lambda: self.running(a)))
        self.assertEqual(b.state, states.PAUSED)
        self.assertFalse(a.by_hand, "the queue started it")
        self.release.set()
        self.assertTrue(self.settle_until(lambda: self.engine.runner_alive(b.id)
                                          or b.state in states.RESTING, 30))

    def test_a_running_queue_never_takes_a_paused_add_before_its_paused_step(self):
        # review race, now closed in the engine: the queue's thread looks at
        # the line while submit is still writing the new row (before its
        # paused step); it must not start it then, whoever calls submit
        self.settings.max_running = 2              # one place stays free
        a, = self.add_waiting(1)
        self.book.start_queue(1)
        self.assertTrue(self.settle_until(lambda: self.running(a)))
        starts, save = [], self.engine.links.save
        self.engine.set_test_hooks(on_start=lambda j: starts.append((j.id, j.reason)))
        self.addCleanup(self.engine.set_test_hooks)

        def save_then_look(j, **kw):               # the queue looks in the middle
            save(j, **kw)
            self.book.add_waiting(1)
            self.book.settle()
        b = self.job()
        with mock.patch.object(self.engine.links, "save", side_effect=save_then_look):
            self.engine.submit(b, start=False, paused=True)
        self.book.settle()
        early = [r for i, r in starts if i == b.id and r != "user_resume"]
        self.assertEqual(early, [], "the queue started it before its paused step")
        self.assertFalse(b.by_hand, "after its paused step it waits for its queue")

    def test_a_running_queue_starts_a_download_added_paused_on_its_turn(self):
        a, = self.add_waiting(1)
        self.book.start_queue(1)
        self.assertTrue(self.settle_until(lambda: self.running(a)))
        b = self.job()
        self.book.place_new(b, by_hand=False)
        self.engine.submit(b, start=False, paused=True)
        place = b.queue_pos
        self.book.settle()
        self.assertEqual(b.state, states.PAUSED, "the limit is 1: it waits")
        self.assertEqual((b.queue_pos, b.skipped), (place, 0), "never moved as a pause")
        self.release.set()
        self.assertTrue(self.settle_until(lambda: self.engine.runner_alive(b.id)
                                          or b.state in states.RESTING, 30))
        self.assertFalse(b.by_hand, "the queue started it")

    def test_stop_lets_a_save_in_progress_finish(self):
        # a stopped save can destroy the downloaded
        # file; Stop queue stops the downloads still fetching, not a save
        self.settings.retries = 0
        hold = threading.Event()
        self.addCleanup(hold.set)
        # the processing step is held by the test (the fake parts then fail it)
        self.engine.set_test_hooks(on_assemble=lambda job: hold.wait(30))
        self.addCleanup(self.engine.set_test_hooks)
        a, = self.add_waiting(1)
        self.book.start_queue(1)
        self.release.set()
        self.assertTrue(self.settle_until(lambda: a.state == states.MERGING))
        self.book.stop_queue(1)
        self.book.settle()
        self.assertEqual(a.state, states.MERGING, "Stop queue cancelled the save")
        self.assertFalse(a.cancel_flag.is_set())
        hold.set()
        self.assertTrue(self.settle_until(lambda: a.state in states.RESTING, 30))
        self.assertNotEqual(a.state, states.CANCELLED)

    def test_stop_cancels_what_the_queue_started_and_not_what_the_user_started(self):
        mine = self.job()
        self.engine.submit(mine)
        b, c = self.add_waiting(2)
        self.book.start_queue(1)
        self.assertTrue(self.settle_until(lambda: self.running(b)))
        self.book.stop_queue(1)
        self.assertTrue(self.settle_until(lambda: b.state == states.CANCELLED))
        self.assertEqual(b.reason, "queue_stopped")
        self.assertTrue(self.running(mine))
        self.assertEqual(c.state, states.QUEUED)

    def test_a_pause_when_its_turn_has_come_moves_it_down_and_the_next_starts(self):
        a, b, c = self.add_waiting(3)
        self.book.start_queue(1)
        self.assertTrue(self.settle_until(lambda: self.running(a)))
        self.engine.pause(a.id)
        self.assertTrue(self.settle_until(lambda: self.running(b)))
        self.assertTrue(b.queue_pos < a.queue_pos < c.queue_pos, (a.queue_pos, b.queue_pos))
        self.assertEqual(a.state, states.PAUSED)

    def test_remove_from_queue_stops_a_waiting_download(self):
        a, = self.add_waiting(1)
        self.book.remove_from_queue(a.id)
        self.assertTrue(self.settle_until(lambda: a.state == states.CANCELLED))
        self.assertEqual((a.reason, a.queue_id), ("queue_removed", None))
        self.assertIsNone(self.engine.history.recent(1)[0]["queue_id"])

    def test_start_now_runs_a_waiting_download_by_hand(self):
        a, b = self.add_waiting(2)
        self.book.start_now(b.id)
        self.assertTrue(self.settle_until(lambda: self.running(b)))
        self.assertTrue(b.by_hand)
        self.assertFalse(self.engine.runner_alive(a.id))


class EarlierSessionTest(QueueBookCase):
    def test_start_queue_continues_a_recovered_row_without_opening_a_page(self):
        hist = self.engine.history
        hist.insert(500, dict(title="Old", state="cancelled", queue_id=1, queue_pos=1.0,
                              stream_url=f"{self.base}/old/out.m3u8",
                              page_url="https://page.test/watch/1"))
        hist.update(500, reason="recovered")
        self.book.start_queue(1)
        self.assertTrue(self.settle_until(
            lambda: (self.engine.job(500) is not None
                     and self.engine.job(500).state != states.CANCELLED)))
        job = self.engine.job(500)
        # no saved link: it waits for the user (no page is opened)
        self.assertEqual(job.state, states.NEEDS_LINK)
        self.assertFalse(job.by_hand)

    def recovered_row(self, jid, pos):
        hist = self.engine.history
        hist.insert(jid, dict(title=f"Old {jid}", state="cancelled", queue_id=1,
                              queue_pos=float(pos), stream_url=f"{self.base}/o{jid}/out.m3u8",
                              page_url="https://page.test/watch/1"))
        hist.update(jid, reason="recovered")

    def test_a_refused_continue_still_lets_the_queue_finish(self):
        # cleanup B9 (checked, not a bug): the refused member loses its mark first
        finished = []
        self.book.on_finished.append(lambda q, saved, failed: finished.append(q.id))
        self.recovered_row(650, 1)
        with mock.patch.object(self.engine, "continue_job", return_value=False):
            self.book.start_queue(1)
            self.assertTrue(self.settle_until(lambda: finished == [1]))
        self.assertFalse(self.book.running(1))

    def test_one_row_adopted_from_two_threads_is_one_job(self):
        self.recovered_row(600, 1)
        row = self.engine.history.queue_members(1)[0]
        got = []
        threads = [threading.Thread(target=lambda: got.append(self.engine.adopt_history(row)))
                   for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(5)
        self.assertEqual(len({id(j) for j in got}), 1)
        self.assertIs(self.engine.job(600), got[0])

    def test_a_row_the_user_cancelled_is_not_continued_by_the_queue(self):
        first = self.job()
        self.engine.submit(first, start=False)      # place 1: the queue starts it
        self.recovered_row(700, 99)
        self.book.start_queue(1)
        self.assertTrue(self.settle_until(lambda: self.running(first)))
        old = self.engine.job(700)
        self.engine.continue_job(700)              # the user, by hand
        self.engine.cancel(700)                    # ... then changes their mind
        self.assertTrue(self.settle_until(lambda: old.state == states.CANCELLED))
        self.release.set()
        self.assertTrue(self.settle_until(lambda: first.state in states.RESTING, 60))
        self.book.settle()
        self.assertEqual(old.state, states.CANCELLED)
        self.assertEqual(old.reason, "user_cancel")

    def test_removing_the_last_member_finishes_a_running_queue(self):
        finished = []
        self.book.on_finished.append(lambda q, saved, failed: finished.append(q.id))
        self.recovered_row(800, 1)
        self.book.start_queue(1)
        self.assertTrue(self.settle_until(
            lambda: self.engine.job(800) is not None
            and self.engine.job(800).state == states.NEEDS_LINK))
        self.assertTrue(self.book.running(1), "a member waiting for a link keeps it running")
        self.engine.cancel(800)
        self.engine.dismiss(800)
        self.assertTrue(self.settle_until(lambda: finished == [1]))

    def test_a_stale_pause_step_changes_nothing(self):
        a = self.job()
        self.engine.submit(a)                       # the user's, running
        self.assertTrue(self.settle_until(lambda: self.running(a)))
        place = a.queue_pos
        self.book.changed(a, states.DOWNLOADING, states.PAUSED, "user_pause")
        self.book.settle()
        self.assertTrue(a.by_hand)
        self.assertEqual(a.queue_pos, place)

    def test_a_saved_download_leaves_its_queue(self):
        a = self.job()
        self.engine.submit(a, start=False)
        self.book.changed(a, states.MERGING, states.DONE, "saved")
        self.book.settle()
        self.assertIsNone(a.queue_id)
        self.assertIsNone(self.engine.history.recent(1)[0]["queue_id"])

    def test_deleting_a_secondary_queue_moves_its_downloads_to_the_main_queue(self):
        night = self.book.create_queue("Night")
        a = self.job()
        self.engine.submit(a, start=False)
        self.book.move_to_queue(a.id, night.id)
        self.book.settle()
        self.assertEqual(a.queue_id, night.id)
        self.book.delete_queue(night.id)
        self.book.settle()
        self.assertEqual(a.queue_id, 1)
        self.assertIsNone(self.book.queue(night.id))
        self.book.delete_queue(1)
        self.book.settle()
        self.assertIsNotNone(self.book.queue(1), "the main queue cannot be deleted")


class OwnValuesTest(QueueBookCase):
    def test_a_ticked_connections_value_wins_an_unticked_follows_settings(self):
        a = self.job()
        self.engine.submit(a, start=False)
        self.assertEqual(self.book.connections(a), 2)
        q = self.book.queue(1)
        q.connections = 4
        self.book.save_queue(q)
        self.assertEqual(self.book.connections(a), 4)
        q.connections = None
        self.book.save_queue(q)
        self.settings.concurrency = 8
        self.assertEqual(self.book.connections(a), 8)

    def test_a_secondary_queue_runs_on_its_own(self):
        night = self.book.create_queue("Night")
        a, b = self.job(), self.job()
        self.engine.submit(a, start=False)
        self.engine.submit(b, start=False)
        self.book.move_to_queue(b.id, night.id)
        self.book.start_queue(night.id)
        self.assertTrue(self.settle_until(lambda: self.running(b)))
        self.assertFalse(self.engine.runner_alive(a.id))
        self.assertFalse(self.book.running(1))

    def test_the_schedule_tick_never_overwrites_a_save_made_meanwhile(self):
        # the window took the Shut down choice up (reset to
        # Notify) while the tick switched the one-time schedule off
        from dataclasses import replace
        from datetime import datetime

        from app.core import after_finish as af
        from app.core import scheduler
        from app.core.scheduler import Ticker
        q = self.book.create_queue("Night")
        self.book.save_queue(replace(q, enabled=True, start_at="2026-11-12T01:00",
                                     after="shutdown"))
        real, window = scheduler.schedule.after_run, []

        def racing(queue, now):
            t = threading.Thread(target=self.book.update_queue, args=(q.id, af.reset))
            window.append(t)
            t.start()
            t.join(0.5)
            return real(queue, now)
        with mock.patch.object(scheduler.schedule, "after_run", side_effect=racing):
            Ticker(self.book, clock=lambda: datetime.fromisoformat("2026-11-12T05:00")).tick()
        for t in window:
            t.join(5)
        stored = self.book.queue(q.id)
        self.assertEqual((stored.enabled, stored.after), (False, "notify"))

    def test_every_queue_change_calls_the_change_hook(self):
        # main.py keeps the system timer in step through this hook
        seen = []
        self.book.on_changed.append(lambda: seen.append(1))
        night = self.book.create_queue("Night")
        night.enabled = True
        self.book.save_queue(night)
        self.book.delete_queue(night.id)
        self.book.settle()
        self.assertEqual(len(seen), 3)


class WorkerThreadTest(QueueBookCase):
    """Q3 gate (a suite crash): faulthandler prints at most 100 threads, and
    one idle queue worker per App of every earlier test hid the crashing
    thread. A queue book starts its worker only when it has work."""

    def queue_threads(self):
        return [t for t in threading.enumerate() if t.name == "haulbay-queue"]

    def test_no_worker_thread_until_there_is_work(self):
        before = len(self.queue_threads())
        idle = QueueBook(self.engine, self.engine.history, self.settings)
        self.addCleanup(idle.close)
        self.assertEqual(len(self.queue_threads()), before, "an idle queue book started a thread")
        idle.start_queue(1)
        idle.settle()
        self.assertEqual(len(self.queue_threads()), before + 1)
        idle.close()
        self.assertTrue(wait_for(lambda: len(self.queue_threads()) == before, 5, step=0.02))

    def test_an_idle_worker_ends_and_the_next_step_starts_a_new_one(self):
        # the test Apps never close their queue book, so their
        # workers waited for ever; 100 of them hid the faulting thread again
        before = len(self.queue_threads())
        idle = QueueBook(self.engine, self.engine.history, self.settings)
        self.addCleanup(idle.close)
        idle.idle_seconds = 0.1
        idle.start_queue(1)
        idle.settle()
        self.assertTrue(wait_for(lambda: len(self.queue_threads()) == before, 5, step=0.02),
                        "the idle worker stayed")
        idle.start_queue(1)            # work again: a new worker runs it
        waiter = threading.Thread(target=idle.settle, daemon=True)
        waiter.start()
        waiter.join(5)
        self.assertFalse(waiter.is_alive(), "the step after an idle end never ran")

    def test_close_without_work_is_immediate(self):
        idle = QueueBook(self.engine, self.engine.history, self.settings)
        idle.close()
        idle.start_queue(1)            # after close: ignored, no thread
        idle.settle()
        self.assertFalse(idle.running(1))


if __name__ == "__main__":
    unittest.main()
