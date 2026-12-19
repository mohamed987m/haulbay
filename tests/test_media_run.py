"""tools.run turns a timeout into a plain
message, and a Quit during the ffmpeg merge stops ffmpeg, removes the
partial output and ends the job "cancelled". A fake slow ffmpeg is used.
A Cancel never stops a save; only Quit does,
so these tests stop the save through Quit."""

import os
import shutil
import stat
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.media import tools
from tests.platform_skips import linux_only  # noqa: E402


def fake_ffmpeg(folder: str, body: str) -> str:
    path = os.path.join(folder, "fake-ffmpeg")
    with open(path, "w") as f:
        f.write("#!/bin/sh\n" + body + "\n")
    os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
    return path


@linux_only("a fake ffmpeg written as a shell script")
class MediaRunTimeoutTest(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-media-run-")
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))

    def test_timeout_is_a_plain_message(self):
        exe = fake_ffmpeg(self.work, "sleep 30")
        with mock.patch.object(tools, "ffmpeg_path", return_value=exe):
            with self.assertRaises(tools.MediaToolsError) as ctx:
                tools.run(["-i", "in", "out.mp4"], timeout=0.5)
        text = str(ctx.exception)
        self.assertIn("ffmpeg", text)
        self.assertIn("took too long", text)
        self.assertNotIn("Traceback", text)


WRITES_THEN_SLEEPS = 'for last; do :; done\necho partial > "$last"\nsleep 30'


@linux_only("a fake ffmpeg written as a shell script")
class MergeCancelTest(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-merge-cancel-")
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))

    def _cancel_soon(self, delay=0.4):
        flag = threading.Event()
        threading.Timer(delay, flag.set).start()
        return flag

    def _run(self, body):
        exe = fake_ffmpeg(self.work, body)
        out = os.path.join(self.work, "out.mp4")
        start = time.monotonic()
        with mock.patch.object(tools, "ffmpeg_path", return_value=exe):
            with self.assertRaises(tools.MediaCancelled):
                tools.run(["-y", "-i", "in", out], timeout=60,
                          cancel=self._cancel_soon())
        return out, time.monotonic() - start

    def test_cancel_stops_ffmpeg_and_removes_the_partial_output(self):
        out, took = self._run(WRITES_THEN_SLEEPS)
        self.assertLess(took, 3.0, "cancel must stop ffmpeg quickly")
        self.assertFalse(os.path.exists(out), "the partial output was left behind")

    def test_ffmpeg_ignoring_terminate_is_killed(self):
        out, took = self._run("trap '' TERM\n" + WRITES_THEN_SLEEPS)
        self.assertLess(took, 6.5, "a stuck ffmpeg must be killed after 3 s")
        self.assertFalse(os.path.exists(out))

    def test_without_cancel_a_normal_run_still_works(self):
        exe = fake_ffmpeg(self.work, 'for last; do :; done\necho ok > "$last"')
        out = os.path.join(self.work, "ok.mp4")
        with mock.patch.object(tools, "ffmpeg_path", return_value=exe):
            tools.run(["-y", out], timeout=30, cancel=threading.Event())
        self.assertEqual(Path(out).read_text().strip(), "ok")


@linux_only("a fake ffmpeg written as a shell script")
class EngineMergeCancelTest(unittest.TestCase):
    """The job ends "cancelled" when the app quits during the merge."""

    def test_quit_during_merge_ends_cancelled(self):
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import http.server

        from app.context import App
        from test_pipeline import HAVE_FFMPEG, SiteHandler, fresh_capture, make_site, wait_for
        from helpers import make_engine

        if not HAVE_FFMPEG:
            self.skipTest("ffmpeg not found")
        work = tempfile.mkdtemp(prefix="sg-merge-engine-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        site, _dur = make_site(work, seconds=6)
        handler = type("H", (SiteHandler,), {"site_dir": site})
        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.addCleanup(httpd.shutdown)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        engine, _s = make_engine(self, os.path.join(work, "run"))
        out = os.path.join(work, "out")
        job = App.__new__(App).create_job(
            stream_url=base + "/out.m3u8", capture=fresh_capture(), mode="full",
            start=None, end=None, exact=False, quality="", title="Merge",
            filename_base="Merge", out_dir=out,
            page_url="https://page.example.invalid/watch", is_master=False)
        exe = fake_ffmpeg(work, WRITES_THEN_SLEEPS)
        with mock.patch.object(tools, "ffmpeg_path", return_value=exe), \
                mock.patch.object(tools, "ffmpeg_available", return_value=True):
            engine.submit(job)
            self.assertTrue(wait_for(lambda: job.state == "merging", 60), job.state)
            time.sleep(0.5)  # ffmpeg is running now
            self.assertFalse(engine.cancel(job.id), "a Cancel stopped the save")
            engine.quit_jobs()
            self.assertTrue(wait_for(lambda: job.state == "cancelled", 10),
                            f"state={job.state} error={job.error}")
            engine.join_runner(job.id, timeout=10)
        leftovers = [p for p in Path(work, "run").rglob("Merge*")]
        self.assertEqual(leftovers, [], "the partial output was left behind")
        self.assertFalse(Path(out, "Merge.mp4").exists())


class CancelAfterTheCopyTest(unittest.TestCase):
    """A stop while ffmpeg was already finishing: the
    copy returns, but the file is never moved in and the row ends
    "cancelled" (it stayed "cancelling" with the file saved).
    Only Quit stops a save, so the stop here is Quit."""

    def test_the_row_ends_cancelled_and_nothing_is_saved(self):
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import http.server

        from app.context import App
        from app.media import assemble
        from test_pipeline import HAVE_FFMPEG, SiteHandler, fresh_capture, make_site, wait_for
        from helpers import make_engine

        if not HAVE_FFMPEG:
            self.skipTest("ffmpeg not found")
        work = tempfile.mkdtemp(prefix="sg-late-cancel-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        site, _dur = make_site(work, seconds=6)
        handler = type("H", (SiteHandler,), {"site_dir": site})
        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.addCleanup(httpd.shutdown)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        engine, _s = make_engine(self, os.path.join(work, "run"))
        out = os.path.join(work, "out")
        job = App.__new__(App).create_job(
            stream_url=f"http://127.0.0.1:{httpd.server_address[1]}/out.m3u8",
            capture=fresh_capture(), mode="full", start=None, end=None, exact=False,
            quality="", title="Late", filename_base="Late", out_dir=out,
            page_url="https://page.example.invalid/watch", is_master=False)
        real = assemble.assemble

        def copy_then_cancel(*a, **k):
            result = real(*a, **k)
            engine.quit_jobs()                 # Quit lands as ffmpeg ends
            return result

        with mock.patch.object(assemble, "assemble", copy_then_cancel):
            engine.submit(job)
            self.assertTrue(wait_for(lambda: job.state in ("cancelled", "done"), 60),
                            f"state={job.state}")
            engine.join_runner(job.id, timeout=10)   # Quit writes the row first
        self.assertEqual(job.state, "cancelled")
        self.assertEqual(list(Path(out).glob("Late*")) if os.path.isdir(out) else [], [])

    def test_a_cancel_right_after_the_move_is_refused_and_the_file_stays(self):
        # the window after the move; since
        # a Cancel there is refused, the save stands
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import http.server

        from app.context import App
        from app.core import engine_fetch
        from test_pipeline import HAVE_FFMPEG, SiteHandler, fresh_capture, make_site, wait_for
        from helpers import make_engine

        if not HAVE_FFMPEG:
            self.skipTest("ffmpeg not found")
        work = tempfile.mkdtemp(prefix="sg-later-cancel-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        site, _dur = make_site(work, seconds=6)
        handler = type("H", (SiteHandler,), {"site_dir": site})
        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.addCleanup(httpd.shutdown)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        engine, _s = make_engine(self, os.path.join(work, "run"))
        out = os.path.join(work, "out", "new")      # a folder this save makes
        job = App.__new__(App).create_job(
            stream_url=f"http://127.0.0.1:{httpd.server_address[1]}/out.m3u8",
            capture=fresh_capture(), mode="full", start=None, end=None, exact=False,
            quality="", title="Later", filename_base="Later", out_dir=out,
            page_url="https://page.example.invalid/watch", is_master=False)
        real = engine_fetch.shutil.move
        refused = []

        def move_then_cancel(src, dst, *a, **k):
            result = real(src, dst, *a, **k)
            if str(dst).startswith(out):
                refused.append(not engine.request_cancel(job.id))
            return result

        with mock.patch.object(engine_fetch.shutil, "move", move_then_cancel):
            engine.submit(job)
            self.assertTrue(wait_for(lambda: job.state in ("cancelled", "done"), 60),
                            f"state={job.state}")
        self.assertEqual(refused, [True], "a Cancel was taken during the save")
        self.assertEqual(job.state, "done", job.error)
        self.assertTrue(list(Path(out).glob("Later*")), "the saved file went")


if __name__ == "__main__":
    unittest.main()
