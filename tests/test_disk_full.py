"""A full disk.

- a full disk while the parts are written, or while ffmpeg saves, says so in
  plain words without a path, is not retried every 10 s, and a range
  download never switches to the much bigger full download for it;
- (a decryption key that fails once: tests/test_network_errors.py)
"""

import errno
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import make_engine  # noqa: E402
from app.context import App  # noqa: E402
from app.core import engine_fetch, retry  # noqa: E402
from app.media import tools  # noqa: E402
from tests.platform_skips import linux_only  # noqa: E402
from test_media_run import fake_ffmpeg  # noqa: E402
from test_pipeline import (HAVE_FFMPEG, SiteHandler, fresh_capture,  # noqa: E402
                           make_site, start_server, wait_for)


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class DiskFullTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.work = tempfile.mkdtemp(prefix="sg-diskfull-")
        cls.site, cls.dur = make_site(cls.work, seconds=12)
        cls.httpd, cls.base = start_server(cls.site)

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        shutil.rmtree(cls.work, ignore_errors=True)

    def run_job(self, mode="full", start=None, end=None):
        out = tempfile.mkdtemp(prefix="out-", dir=self.work)
        engine, _s = make_engine(self, tempfile.mkdtemp(prefix="run-", dir=self.work))
        job = App.__new__(App).create_job(
            stream_url=self.base + "/out.m3u8", capture=fresh_capture(), mode=mode,
            start=start, end=end, exact=False, quality="", title="Full",
            filename_base="Full", out_dir=out, page_url="https://page.test/watch/42",
            is_master=False)
        engine.submit(job)
        self.assertTrue(wait_for(lambda: job.state in ("done", "failed"), timeout=60))
        return job

    def assert_disk_message(self, job):
        self.assertEqual(job.state, "failed")
        self.assertIn("disk space", job.error.lower())
        self.assertNotIn(self.work, job.error)
        self.assertFalse(retry.retryable(job.error), job.error)

    def test_a_full_disk_while_writing_parts(self):
        def full(*a, **k):
            raise OSError(errno.ENOSPC, "No space left on device", "/srv/x/part.seg")
        with mock.patch.object(engine_fetch.EngineFetch, "_fetch_in_slot", full):
            job = self.run_job()
        self.assert_disk_message(job)

    def test_a_range_download_does_not_turn_into_the_full_video(self):
        def full(*a, **k):
            raise OSError(errno.ENOSPC, "No space left on device", "/srv/x/part.seg")
        with mock.patch.object(engine_fetch.EngineFetch, "_fetch_in_slot", full):
            job = self.run_job(mode="range", start=2.0, end=6.0)
        self.assert_disk_message(job)
        self.assertEqual(job.mode, "range")

    @linux_only("a fake ffmpeg written as a shell script")
    def test_a_full_disk_while_saving(self):
        exe = fake_ffmpeg(self.work, f'echo "{self.work}/out.mp4: No space left on device" >&2\n'
                                     'exit 1')
        # the test stream is fragmented MP4: its save always runs ffmpeg
        with mock.patch.object(tools, "ffmpeg_path", return_value=exe):
            job = self.run_job()
        self.assert_disk_message(job)


if __name__ == "__main__":
    unittest.main()
