"""A "no playable video" or missing-audio failure
clears the job's work folder, so Retry can never reuse a bad segment."""

import http.server
import os
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.core import engine
from app.media import contents
from app.context import App
from test_pipeline import HAVE_FFMPEG, SiteHandler, fresh_capture, make_site, wait_for
from helpers import make_engine


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class BadMediaCleanupTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.work = tempfile.mkdtemp(prefix="sg-badmedia-")
        cls.site, _dur = make_site(cls.work, seconds=8)
        handler = type("H", (SiteHandler,), {"site_dir": cls.site})
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        shutil.rmtree(cls.work, ignore_errors=True)

    def _run_failing(self, patcher):
        run = tempfile.mkdtemp(dir=self.work, prefix="run-")
        self.addCleanup(lambda: shutil.rmtree(run, ignore_errors=True))
        engine, _s = make_engine(self, run)
        out = os.path.join(run, "out")
        job = App.__new__(App).create_job(
            stream_url=self.base + "/out.m3u8", capture=fresh_capture(),
            mode="full", start=None, end=None, exact=False, quality="",
            title="Bad", filename_base="Bad", out_dir=out,
            page_url="https://page.example.invalid/watch", is_master=False)
        seen = []
        engine.set_test_hooks(on_assemble=lambda j: seen.append(j.tmp_dir))

        with patcher:
            engine.submit(job)
            self.assertTrue(wait_for(lambda: job.state in ("done", "failed"), 120))
        self.assertEqual(job.state, "failed", job.error)
        self.assertTrue(seen and seen[0], "the job never had a work folder")
        return job, seen[0]

    def test_no_playable_video_clears_the_work_folder(self):
        job, folder = self._run_failing(
            mock.patch.object(contents, "has_video", return_value=False))
        self.assertIn("no playable video", job.error)
        self.assertFalse(Path(folder).exists(), "the bad segments were kept")
        self.assertEqual(job.tmp_dir, "")

    def test_missing_audio_clears_the_work_folder(self):
        job, folder = self._run_failing(mock.patch.object(
            engine.JobEngine, "_audio_report",
            side_effect=engine.AudioMissingError("no audio in the file")))
        self.assertFalse(Path(folder).exists(), "the bad segments were kept")
        self.assertEqual(job.tmp_dir, "")

    def test_failed_move_leaves_no_claimed_name(self):
        """The output name is claimed with an empty file; a move
        that fails (any error) must not leave it in the user's folder."""
        for error in (OSError("disk gone"), RuntimeError("boom")):
            with self.subTest(error=type(error).__name__):
                job, _folder = self._run_failing(mock.patch(
                    "app.core.engine_fetch.shutil.move", side_effect=error))
                self.assertEqual(os.listdir(job.out_dir), [])


if __name__ == "__main__":
    unittest.main()
