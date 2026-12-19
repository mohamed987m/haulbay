"""The public test/UI hooks of JobEngine, Job and App.

Tests use these instead of reaching into private names; each hook is
exercised here on the real engine. `test_set_clock_is_used` is the fix of an old bug:
the engine kept a `_clock` that nothing read, so speed
and ETA always followed the real clock."""

import os
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import make_engine, sandbox_paths, sandboxed_xdg  # noqa: E402

_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)

from app.context import App  # noqa: E402
from test_pipeline import (HAVE_FFMPEG, fresh_capture, make_site,  # noqa: E402
                           start_server, wait_for)


def _job(work, url="http://127.0.0.1:9/v.m3u8", jid=None):
    job = App.__new__(App).create_job(
        stream_url=url, capture=fresh_capture(), mode="full", start=None,
        end=None, exact=False, quality="", title="T", filename_base="T",
        out_dir=os.path.join(work, "out"), page_url="https://page.test/watch/42",
        is_master=False)
    if jid is not None:
        job.id = jid
    return job


class DiskSpaceTextTest(unittest.TestCase):
    """The stream save said "Free up about 0.0 GB"
    when only the 64 MiB margin was missing; one rule now for both saves."""

    def test_the_amount_counts_the_margin(self):
        from app.core.engine_shared import space_short
        self.assertIsNone(space_short(10**9, 2 * 10**9))
        self.assertEqual(space_short(10**9, int(1.06e9)), "Free up about 0.1 GB")
        self.assertEqual(space_short(3 * 10**9, 10**9), "Free up about 2.2 GB")


class EngineHooksTest(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-api-")
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))
        self.engine, self.settings = make_engine(self, self.work)

    def test_read_only_properties(self):
        self.assertIs(self.engine.settings, self.settings)
        self.assertEqual(self.engine.history.max_id(), 0)
        self.assertEqual(self.engine.next_id, 1)
        with self.assertRaises(AttributeError):
            self.engine.history = None
        lock = self.engine.counters_lock
        self.assertTrue(lock.acquire(timeout=1))
        lock.release()

    def test_register_does_not_start_or_write_history(self):
        job = _job(self.work, jid=77)
        self.assertIs(self.engine.register(job), job)
        self.assertIs(self.engine.job(77), job)
        self.assertEqual(self.engine.history.recent(10), [])
        self.assertFalse(self.engine.runner_alive(77))
        self.assertEqual(job.state, "queued")
        self.assertIs(self.engine.unregister(77), job)
        self.assertIsNone(self.engine.job(77))
        self.assertIsNone(self.engine.unregister(77))

    def test_runner_alive_follows_the_registered_thread(self):
        release = threading.Event()
        t = threading.Thread(target=release.wait, daemon=True)
        t.start()
        self.engine.register(_job(self.work, jid=5), runner=t)
        self.assertTrue(self.engine.runner_alive(5))
        release.set()
        t.join(5)
        self.assertFalse(self.engine.runner_alive(5))
        self.assertFalse(self.engine.runner_alive(404))

    def test_cancel_request_is_visible(self):
        job = self.engine.register(_job(self.work, jid=6))
        job.state = "downloading"
        self.assertFalse(job.is_cancel_requested())
        self.engine.request_cancel(6)
        self.assertTrue(job.is_cancel_requested())

    def test_the_cancel_reason_is_known_before_a_runner_can_wind_down(self):
        # the reason was written after the job showed "cancelling",
        # so a runner finishing at that moment ended it as the user's cancel
        from unittest import mock
        job = self.engine.register(_job(self.work, jid=8))
        job.state = "downloading"
        seen, real = [], self.engine.transition

        def spy(j, new, reason="", **kw):
            if new == "cancelling":
                seen.append(j.cancel_reason)
            return real(j, new, reason, **kw)
        with mock.patch.object(self.engine, "transition", side_effect=spy), \
                mock.patch.object(self.engine, "runner_alive", return_value=True):
            self.assertTrue(self.engine.request_cancel(8, reason="queue_stopped"))
        self.assertEqual(seen, ["queue_stopped"])

    def test_restart_pending_defaults_false(self):
        self.assertFalse(_job(self.work).is_restart_pending())

    def test_history_row_matches_what_submit_writes(self):
        job = _job(self.work, jid=9)
        row = self.engine.history_row(job)
        self.assertEqual(row["title"], "T")
        self.assertEqual(row["mode"], "full")
        self.assertEqual(row["state"], "queued")

    def test_remove_work_folder_keeps_foreign_folders(self):
        foreign = Path(tempfile.mkdtemp(prefix="sg-api-foreign-"))
        self.addCleanup(lambda: shutil.rmtree(foreign, ignore_errors=True))
        own = Path(self.work, "jobs", "3-abc")
        own.mkdir(parents=True)
        job = _job(self.work)
        job.tmp_dir = str(foreign)
        self.engine.remove_work_folder(job)
        self.assertTrue(foreign.is_dir())
        job.tmp_dir = str(own)
        self.engine.remove_work_folder(job)
        self.assertFalse(own.exists())

    def test_planned_tasks_empty_before_planning(self):
        self.assertEqual(self.engine.planned_tasks(_job(self.work)), ([], []))

    def test_prepare_without_capture_is_a_readable_error(self):
        job = _job(self.work, jid=12)
        job.capture.headers = {}
        with self.assertRaises(Exception) as ctx:
            self.engine.prepare(job)
        self.assertIn("Reload the page", str(ctx.exception))


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class EngineRunHooksTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.site_work = tempfile.mkdtemp(prefix="sg-api-site-")
        cls.site, _dur = make_site(cls.site_work, seconds=12)
        cls.httpd, cls.base = start_server(cls.site)

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        shutil.rmtree(cls.site_work, ignore_errors=True)

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-api-run-")
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))
        self.engine, _s = make_engine(self, self.work)

    def _run(self):
        job = self.engine.submit(_job(self.work, self.base + "/out.m3u8"))
        self.assertTrue(wait_for(lambda: job.state in ("done", "failed"), 120))
        self.assertEqual(job.state, "done", job.error)
        return job

    def test_hooks_see_start_and_assemble(self):
        started, assembled = [], []
        self.engine.set_test_hooks(on_start=lambda j: started.append(j.id),
                                   on_assemble=lambda j: assembled.append(j.tmp_dir))
        job = self._run()
        self.assertEqual(started, [job.id])
        self.assertEqual(len(assembled), 1)
        self.assertTrue(assembled[0])
        v_tasks, a_tasks = self.engine.planned_tasks(job)
        self.assertGreater(len(v_tasks), 1)
        self.engine.set_test_hooks()
        self.assertEqual(self.engine.history.recent(5)[0]["state"], "done")

    def test_a_cancel_during_the_save_is_refused_and_the_file_is_saved(self):
        # a stopped save can destroy the downloaded
        # file, so only Quit stops it; the engine refuses a Cancel too
        entered, hold = threading.Event(), threading.Event()
        self.addCleanup(hold.set)
        self.engine.set_test_hooks(on_assemble=lambda j: (entered.set(), hold.wait(30)))
        self.addCleanup(self.engine.set_test_hooks)
        job = self.engine.submit(_job(self.work, self.base + "/out.m3u8"))
        self.assertTrue(entered.wait(120), job.state)
        self.assertEqual(job.state, "merging")
        self.assertFalse(self.engine.cancel(job.id), "a Cancel stopped the save")
        self.assertFalse(job.cancel_flag.is_set())
        hold.set()
        self.assertTrue(wait_for(lambda: job.state in ("done", "failed", "cancelled"), 120))
        self.assertEqual(job.state, "done", job.error)
        self.assertTrue(list(Path(self.work, "out").glob("T*")), "no file was saved")

    def test_set_clock_is_used(self):
        """Speed (and so ETA) must follow the injected clock: with a frozen
        clock, one fake second after the last segment the speed is positive,
        ten fake seconds later the 5 s window is empty and speed is 0."""
        now = [5000.0]
        self.engine.set_clock(lambda: now[0])
        job = self._run()
        self.assertGreater(job.bytes_done, 0)
        now[0] = 5001.0
        self.assertGreater(job.speed_bps(), 0.0,
                           "speed ignores the engine clock (1 fake second later)")
        now[0] = 5010.0
        self.assertEqual(job.speed_bps(), 0.0,
                         "speed ignores the engine clock (10 fake seconds later)")


class BridgeLifetimeTest(unittest.TestCase):
    """The App is built before Qt's application object, so nothing
    owned its signal bridge; a late emit from a worker (the kept-parts scan,
    a runner) after the last reference went away crashed Python. A fresh
    interpreter, so no Qt application from another test owns it."""

    def test_an_emit_after_the_last_reference_is_safe(self):
        import subprocess
        code = ("import gc\n"
                "from app.ui.bridge import new_bridge\n"
                "b = new_bridge()\n"
                "late = b.kept_scanned\n"
                "del b\n"
                "gc.collect()\n"
                "late.emit()\n"
                "print('alive')\n")
        done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                              cwd=Path(__file__).resolve().parent.parent, timeout=60,
                              env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "alive"), done.stderr[-500:])


class AppHooksTest(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-api-app-")
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))
        sandbox_paths(self, cache=self.work, db=Path(self.work) / "t.db",
                      settings=Path(self.work) / "s.json")
        self.app = App()
        os.makedirs(os.path.join(self.work, "out"), exist_ok=True)

    def test_waiting_hooks_and_clock(self):
        job = self.app.engine.register(_job(self.work, jid=31))
        self.app.set_clock(lambda: 100.0)
        pushed = []
        nonce = self.app.ask_redetect(31, pushed.append)
        self.assertEqual(job.waiting_until, 220.0)
        self.assertEqual(self.app.waiting_job_ids(), {31})
        self.assertEqual(self.app.waiting_nonce(31), nonce)
        self.assertEqual(self.app.redetect_nonces(), {nonce: 31})
        self.app.redetect_nonces().clear()          # a copy
        self.assertIn(nonce, self.app.redetect_nonces())
        self.assertEqual(pushed[0]["id"], nonce)

    def test_expect_redetect_tracks_without_pushing(self):
        self.app.expect_redetect("n1", 4)
        self.assertEqual(self.app.redetect_nonces(), {"n1": 4})
        self.assertEqual(self.app.waiting_job_ids(), set())
        self.assertIsNone(self.app.waiting_nonce(4))
        self.assertTrue(self.app.note_redetect_ack({"re": "n1", "found": True}))


if __name__ == "__main__":
    unittest.main()
