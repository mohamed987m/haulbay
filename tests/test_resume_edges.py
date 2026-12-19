"""Startup recovery for waiting jobs and safe errors."""

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import sandbox_paths, sandboxed_xdg
from app.store import settings as cfg
from app.platform import paths
from app.context import _readable_redetect_error
from app.core.engine import JobEngine
from app.store.history import History

_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


class StartupRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-recover-")
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))
        sandbox_paths(self, cache=Path(self.work) / "cache", db=Path(self.work) / "history.db")
        (Path(self.work) / "cache" / "jobs").mkdir(parents=True)
        self.history = History(paths.db_path())
        self.engine = JobEngine(cfg.Settings(output_dir=self.work),
                                self.history, lambda job: None)

    def _row(self, job_id, state, folder=True):
        tmp = ""
        if folder:
            tmp = str(Path(self.work) / "cache" / "jobs" / f"{job_id}-x")
            Path(tmp).mkdir(parents=True)
        self.history.insert(job_id, {
            "title": f"Job {job_id}", "page_url": "https://page.test/x",
            "stream_url": "https://cdn.test/x.m3u8", "state": state,
            "tmp_dir": tmp, "mode": "full", "quality": "720p",
        })
        return tmp

    def test_every_active_state_is_buried_and_waiting_gets_its_own_message(self):
        tmp = {}
        for job_id, state in enumerate(
                ("queued", "preparing", "downloading", "merging", "needs_link"), 1):
            tmp[state] = self._row(job_id, state)
        self._row(20, "paused")
        self._row(21, "done")
        self._row(22, "failed")

        stopped = self.engine.recover_interrupted()

        self.assertEqual(stopped, 6)     # the paused row too
        rows = {row["id"]: row for row in self.history.recent(50)}
        # a paused row came back dead; now stopped
        self.assertEqual(rows[20]["state"], "cancelled")
        for job_id in range(1, 6):
            # recovered rows are cancelled (reason recovered), never failed
            self.assertEqual(rows[job_id]["state"], "cancelled")
            self.assertEqual(rows[job_id]["reason"], "recovered")
            self.assertTrue(Path(rows[job_id]["tmp_dir"]).is_dir(),
                            "recovery keeps the kept folder")
        self.assertEqual(rows[5]["state"], "cancelled")
        self.assertIn("waiting for a fresh browser link", rows[5]["error"])
        self.assertIn("click Continue", rows[5]["error"])
        self.assertIn("closed while this download was running",
                      rows[1]["error"])
        self.assertTrue(Path(tmp["needs_link"]).is_dir())
        self.assertEqual(rows[22]["state"], "failed")


class SafeRedetectErrorTest(unittest.TestCase):
    def test_signed_url_query_never_reaches_the_ui_or_log(self):
        text = _readable_redetect_error(
            Exception("bad https://page.test/v.m3u8?token=SECRET&expires=1"))
        self.assertIn("The fresh link could not be read", text)
        self.assertIn("Continue again", text)
        self.assertNotIn("SECRET", text)
        self.assertNotIn("token=", text)


if __name__ == "__main__":
    unittest.main()
