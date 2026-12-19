"""Leaks: 30 sequential jobs through one engine must leave no
extra threads, no open file descriptors beyond the baseline and no tmp dirs.
"""

import gc
import http.server
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.store import settings as cfg
from app.context import App
from test_pipeline import HAVE_FFMPEG, SiteHandler, make_site, wait_for
from tests.platform_skips import linux_only  # noqa: E402


def fd_count():
    try:
        return len(os.listdir("/proc/self/fd"))
    except OSError:
        return -1


def non_daemon_threads():
    return sorted(t.name for t in threading.enumerate()
                  if t.is_alive() and not t.daemon
                  and t is not threading.current_thread())


@linux_only("counts open files in /proc/self/fd")
@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
@unittest.skipUnless(os.path.isdir("/proc/self/fd"), "no /proc/self/fd here")
class ThirtyJobsLeaveNothingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.work = tempfile.mkdtemp(prefix="sg-leak-")
        cls.site, cls.dur = make_site(cls.work, seconds=12)
        handler = type("H", (SiteHandler,), {"site_dir": cls.site})
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        shutil.rmtree(cls.work, ignore_errors=True)

    def test_thirty_sequential_jobs(self):
        from test_pipeline import GOOD_HEADERS, fresh_capture
        from helpers import make_engine

        work = tempfile.mkdtemp(dir=self.work, prefix="run-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        out = os.path.join(work, "out")
        os.makedirs(out, exist_ok=True)
        engine, _s = make_engine(self, work)
        gc.collect()
        threads_before = non_daemon_threads()
        fds_before = fd_count()

        from app.context import App as _App

        for i in range(30):
            job = _App.__new__(_App).create_job(
                stream_url=self.base + "/out.m3u8", capture=fresh_capture(),
                mode="full", start=None, end=None, exact=False, quality="",
                title=f"Leak {i}", filename_base=f"leak-{i:02d}",
                out_dir=out, page_url="https://page.test/watch/42",
                is_master=False)
            engine.submit(job)
            self.assertTrue(wait_for(
                lambda: job.state in ("done", "failed", "cancelled"), 240),
                f"job {i} never ended")
            self.assertEqual(job.state, "done", f"job {i}: {job.error}")

        gc.collect()
        time.sleep(1.0)
        self.assertEqual(non_daemon_threads(), threads_before,
                         f"threads leaked: {non_daemon_threads()}")
        self.assertLessEqual(fd_count(), fds_before + 3,
                             "file descriptors leaked")
        jobs_dir = Path(work) / "jobs"
        leftovers = sorted(jobs_dir.glob("*")) if jobs_dir.is_dir() else []
        self.assertEqual(leftovers, [], f"tmp dirs left behind: {leftovers}")
        self.assertEqual(len(engine.jobs()), 30)


if __name__ == "__main__":
    unittest.main()
