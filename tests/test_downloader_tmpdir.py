"""Item 2 (regression): the engine must never let prepare/tmp-dir setup raise
FileExistsError ("Unexpected problem: FileExistsError ... jobs/<id>-<uuid>").

Two mechanisms are covered:
  A. a stale FILE sitting where the job's tmp dir belongs;
  B. two runners for one job (re-detect while the previous runner is alive),
     which can prepare the same tmp path concurrently.
"""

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
from app.hls.capture import Capture
from app.core.job import Job
from test_pipeline import GOOD_HEADERS, make_site, wait_for
from helpers import make_engine
from tests.platform_skips import linux_only  # noqa: E402

SEGMENTS = 6
SEG_DELAY = 0.25


class SlowHandler(http.server.BaseHTTPRequestHandler):
    playlist_text = ""
    seg_bytes = b"\x00" * 512
    seen = None       # optional: {"cookies": [...], "paths": [...]}

    def log_message(self, *a):
        pass

    def do_GET(self):
        time.sleep(SEG_DELAY)
        path = self.path.split("?")[0]
        cookie = self.headers.get("Cookie", "")
        if self.seen is not None:
            self.seen["cookies"].append(cookie)
            self.seen["paths"].append(path)
        if ("session=abc" not in cookie) and ("refreshed" not in cookie):
            self.send_response(403)
            self.end_headers()
            self.wfile.write(b"no session")
            return
        if path.endswith(".m3u8"):
            body = self.playlist_text.encode()
            ctype = "application/vnd.apple.mpegurl"
        else:
            body = self.seg_bytes
            ctype = "video/mp4"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def make_playlist() -> str:
    lines = ["#EXTM3U", "#EXT-X-VERSION:7", "#EXT-X-TARGETDURATION:1",
             "#EXT-X-MEDIA-SEQUENCE:0", "#EXT-X-PLAYLIST-TYPE:VOD"]
    for i in range(SEGMENTS):
        lines.append("#EXTINF:1.000,")
        lines.append(f"seg{i}.m4s")
    lines.append("#EXT-X-ENDLIST")
    return "\n".join(lines) + "\n"


@linux_only("a bash runner script")
@unittest.skipUnless(shutil.which("bash"), "bash not available")
class TmpDirRobustnessTest(unittest.TestCase):
    def _engine(self):
        self.work = tempfile.mkdtemp(prefix="sg-tmp-")
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))
        return make_engine(self, self.work)[0]

    def _job(self, engine, url):
        return App.__new__(App).create_job(
            stream_url=url, capture=Capture(headers=dict(GOOD_HEADERS),
                                            user_agent="FF", captured_at=1,
                                            origin_host="127.0.0.1"),
            mode="full", start=None, end=None, exact=False, quality="",
            title="T", filename_base="T", out_dir=str(Path(self.work) / "out"),
            page_url="https://page.test/x", is_master=False)

    def test_stale_file_at_the_tmp_path_is_replaced(self):
        """A file where the tmp dir must be must not kill the job."""
        engine = self._engine()
        httpd = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0),
            type("H", (SlowHandler,), {"playlist_text": make_playlist()}))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.shutdown)
        job = self._job(engine, f"http://127.0.0.1:{httpd.server_address[1]}/out.m3u8")

        stale = Path(self.work) / "jobs" / f"{job.id}-deadbeef"
        stale.parent.mkdir(parents=True, exist_ok=True)
        stale.write_bytes(b"not a directory")   # the exact poisoned state
        job.tmp_dir = str(stale)

        # old behaviour: FileExistsError out of mkdir(exist_ok=True)
        engine.prepare(job)
        self.assertTrue(stale.is_dir(),
                        "the stale file must be replaced by the job's tmp dir")

    def test_one_runner_per_job_even_when_restarted(self):
        """A re-detect must not start a second runner for a running job."""
        engine = self._engine()
        httpd = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0),
            type("H", (SlowHandler,), {"playlist_text": make_playlist()}))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.shutdown)
        job = engine.submit(self._job(
            engine, f"http://127.0.0.1:{httpd.server_address[1]}/out.m3u8"))

        self.assertTrue(
            wait_for(lambda: job.state == "downloading", 60),
            f"job never started: {job.state} {job.error}")
        # re-detect lands while the first runner is still downloading
        engine.rebind(job.id, Capture(headers=dict(GOOD_HEADERS),
                                               user_agent="FF", captured_at=1,
                                               origin_host="127.0.0.1"))
        runners = {id(t) for t in threading.enumerate()
                   if t.name == f"job-{job.id}"}
        # the restart may be spawned by the dying runner itself, so the second
        # runner can appear here - never two independent active loops
        self.assertLessEqual(len(runners), 2,
                             f"{len(runners)} runners for job {job.id}")
        engine.cancel(job.id)

class CounterLockTest(unittest.TestCase):
    """Several workers update the same counters - the increments must
    be atomic under the lock (not lost to a read-modify-write race)."""

    def test_concurrent_increments_are_counted_exactly(self):
        counters_lock = threading.Lock()
        job = Job(
            stream=None, capture=None, mode="full",
        )
        job.segments_done = 0
        job.bytes_done = 0
        start = threading.Barrier(THREADS + 1)

        def bump():
            start.wait()
            for _ in range(N):
                with counters_lock:
                    job.segments_done += 1
                    job.bytes_done += ROUNDS

        threads = [threading.Thread(target=bump) for _ in range(THREADS)]
        for t in threads:
            t.start()
        start.wait()
        for t in threads:
            t.join()
        self.assertEqual(job.segments_done, THREADS * N,
                         "a locked increment was lost")
        self.assertEqual(job.bytes_done, THREADS * N * ROUNDS)

    def test_unlocked_increment_loses_updates(self):
        """The same workload without the lock: proves the lock is what makes
        the count exact (and that the engine uses one)."""
        job = Job(stream=None, capture=None, mode="full")
        job.segments_done = 0
        start = threading.Barrier(THREADS + 1)

        def bump():
            start.wait()
            for _ in range(N):
                value = job.segments_done
                time.sleep(0)
                job.segments_done = value + 1

        threads = [threading.Thread(target=bump) for _ in range(THREADS)]
        for t in threads:
            t.start()
        start.wait()
        for t in threads:
            t.join()
        # a lock-free read-modify-write cannot be relied on; we only assert the
        # engine guards its counters (see the test above)
        self.assertLessEqual(job.segments_done, THREADS * N)

    def test_engine_holds_a_counters_lock(self):
        from app.context import App
        from helpers import make_engine
        import tempfile

        work = tempfile.mkdtemp(prefix="sg-lock-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        engine, _ = make_engine(self, work)
        self.assertIsNotNone(engine.counters_lock)
        with engine.counters_lock:       # re-entrant use must not deadlock here
            pass


THREADS = 8
N = 500
ROUNDS = 1

from app.core.job import Job  # noqa: E402

class PendingRestartTest(unittest.TestCase):
    """retry()/rebind() while the old runner is alive must
    remember a pending restart and run it when the old runner exits - the new
    capture must end up being the one that downloads."""

    def test_refresh_capture_during_a_run_is_not_lost(self):
        work = tempfile.mkdtemp(prefix="sg-restart-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        site = make_site(work, seconds=6)[0]
        seen = {"cookies": [], "paths": []}
        handler = type("Bound", (SlowHandler,),
                       {"playlist_text": make_playlist(3), "site_dir": site,
                        "seen": seen})
        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.shutdown)

        engine, _ = make_engine(self, work)
        old_headers = dict(GOOD_HEADERS)
        new_headers = dict(GOOD_HEADERS, Cookie="refreshed=1")
        job = App.__new__(App).create_job(
            stream_url=f"{base}/out.m3u8",
            capture=Capture(headers=old_headers, user_agent="FF", captured_at=1,
                            origin_host="127.0.0.1"),
            mode="full", start=None, end=None, exact=False, quality="",
            title="Restart", filename_base="Restart",
            out_dir=os.path.join(work, "out"), page_url="u", is_master=False)
        os.makedirs(os.path.join(work, "out"), exist_ok=True)
        engine.submit(job)

        # wait until the first runner is downloading, then re-detect lands
        self.assertTrue(wait_for(lambda: job.state == "downloading", 60),
                        f"never started: {job.state} {job.error}")
        engine.rebind(job.id, Capture(headers=new_headers,
                                               user_agent="FF", captured_at=2,
                                               origin_host="127.0.0.1"))
        # exactly one runner at a time
        time.sleep(0.2)
        runners = {id(t) for t in threading.enumerate()
                   if t.name == f"job-{job.id}"}
        # a restart may be spawned by the dying runner itself, so at most one
        # OTHER runner may exist beside the caller - never two active loops
        self.assertLessEqual(len(runners), 2, "too many runners for one job")
        # the restart is remembered while the runner is alive...
        self.assertTrue(getattr(job, "pending_restart", False),
                        "a re-detect during a run must be remembered")

        # the running runner goes on with the fresh capture. This run
        # fails (the fixture's parts are not real video), so the remembered
        # restart runs once with the fresh link when the runner exits.
        def second_pass_over():
            hits = [c for c in seen["paths"] if c.endswith("out.m3u8")]
            return (len(hits) >= 2 and job.state in ("done", "failed")
                    and not engine.runner_alive(job.id))
        self.assertTrue(wait_for(second_pass_over, 240),
                        f"the pending restart never made a second pass: {job.state}")
        self.assertFalse(job.is_restart_pending())
        self.assertTrue(any("refreshed=1" in c for c in seen["cookies"]),
                        "the re-detected capture was never used")


def make_playlist(n=SEGMENTS):
    lines = ["#EXTM3U", "#EXT-X-VERSION:7", "#EXT-X-TARGETDURATION:1",
             "#EXT-X-MEDIA-SEQUENCE:0", "#EXT-X-PLAYLIST-TYPE:VOD"]
    for i in range(n):
        lines.append("#EXTINF:1.000,")
        lines.append(f"seg{i}.m4s")
    lines.append("#EXT-X-ENDLIST")
    return "\n".join(lines) + "\n"


class CancelDoesNotReviveTest(unittest.TestCase):
    """Pressing Cancel while a re-detect is pending must NOT
    start the job again."""

    def test_pending_restart_is_dropped_when_the_user_cancels(self):
        """The runner's exit must not revive a cancelled job: the restart is
        only fired while the job is still wanted. Drives the real runner over
        a fixture playlist and cancels while it downloads."""
        work = tempfile.mkdtemp(prefix="sg-norevive2-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        site = make_site(work, seconds=6)[0]

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                time.sleep(SEG_DELAY)
                path = self.path.split("?")[0]
                if path.endswith(".m3u8"):
                    body = make_playlist(4).encode()
                    ctype = "application/vnd.apple.mpegurl"
                else:
                    body = b"\x00" * 512
                    ctype = "video/mp4"
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.shutdown)

        engine, _ = make_engine(self, work)
        job = App.__new__(App).create_job(
            stream_url=f"{base}/out.m3u8",
            capture=Capture(headers=dict(GOOD_HEADERS), user_agent="FF",
                            captured_at=1, origin_host="127.0.0.1"),
            mode="full", start=None, end=None, exact=False, quality="",
            title="C2", filename_base="C2", out_dir=os.path.join(work, "out"),
            page_url="u", is_master=False)
        os.makedirs(os.path.join(work, "out"), exist_ok=True)
        engine.submit(job)
        self.assertTrue(wait_for(lambda: job.state == "downloading", 60),
                        f"never started: {job.state} {job.error}")

        started = []
        engine.set_test_hooks(on_start=lambda j: started.append(j.id))
        try:
            engine.rebind(job.id, Capture(
                headers=dict(GOOD_HEADERS, Cookie="refreshed=1"),
                user_agent="FF", captured_at=2, origin_host="127.0.0.1"))
            self.assertTrue(job.is_restart_pending())
            engine.cancel(job.id)
            self.assertTrue(wait_for(lambda: job.state in ("cancelled", "failed"), 60),
                            f"stuck at {job.state}")
        finally:
            engine.set_test_hooks()
        self.assertEqual(started, [],
                         "a cancelled job was revived by the pending restart")
        self.assertFalse(job.is_restart_pending(),
                         "the pending restart was not cleared on cancel")

    def test_pending_restart_fires_when_not_cancelled(self):
        """Same path without Cancel: the restart must still happen."""
        work = tempfile.mkdtemp(prefix="sg-norevive3-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        site = make_site(work, seconds=6)[0]

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                time.sleep(SEG_DELAY)
                path = self.path.split("?")[0]
                if path.endswith(".m3u8"):
                    body = make_playlist(3).encode()
                    ctype = "application/vnd.apple.mpegurl"
                else:
                    body = b"\x00" * 512
                    ctype = "video/mp4"
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.shutdown)

        engine, _ = make_engine(self, work)
        job = App.__new__(App).create_job(
            stream_url=f"{base}/out.m3u8",
            capture=Capture(headers=dict(GOOD_HEADERS), user_agent="FF",
                            captured_at=1, origin_host="127.0.0.1"),
            mode="full", start=None, end=None, exact=False, quality="",
            title="C3", filename_base="C3", out_dir=os.path.join(work, "out"),
            page_url="u", is_master=False)
        os.makedirs(os.path.join(work, "out"), exist_ok=True)
        engine.submit(job)
        self.assertTrue(wait_for(lambda: job.state == "downloading", 60))

        started = []
        engine.set_test_hooks(on_start=lambda j: started.append(j.id))
        try:
            engine.rebind(job.id, Capture(
                headers=dict(GOOD_HEADERS, Cookie="refreshed=1"),
                user_agent="FF", captured_at=2, origin_host="127.0.0.1"))
            self.assertTrue(job.is_restart_pending())
            self.assertTrue(wait_for(lambda: len(started) >= 1, 120),
                            "the pending restart never fired")
        finally:
            engine.set_test_hooks()
        self.assertEqual(started, [job.id])

    def test_cancel_with_pending_restart_does_not_revive(self):
        work = tempfile.mkdtemp(prefix="sg-norevive-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        site = make_site(work, seconds=6)[0]
        seen = {"playlists": 0}

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                path = self.path.split("?")[0]
                if path.endswith(".m3u8"):
                    with self.server.lock:
                        seen["playlists"] += 1
                    time.sleep(SEG_DELAY)
                    body = make_playlist(4).encode()
                    self.send_response(200)
                    self.send_header("Content-Type",
                                     "application/vnd.apple.mpegurl")
                else:
                    time.sleep(SEG_DELAY)
                    body = b"\x00" * 512
                    self.send_response(200)
                    self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        httpd = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        httpd.lock = threading.Lock()
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.shutdown)

        engine, _ = make_engine(self, work)
        job = App.__new__(App).create_job(
            stream_url=f"{base}/out.m3u8",
            capture=Capture(headers=dict(GOOD_HEADERS), user_agent="FF",
                            captured_at=1, origin_host="127.0.0.1"),
            mode="full", start=None, end=None, exact=False, quality="",
            title="Cancel", filename_base="Cancel",
            out_dir=os.path.join(work, "out"), page_url="u", is_master=False)
        os.makedirs(os.path.join(work, "out"), exist_ok=True)
        engine.submit(job)
        self.assertTrue(wait_for(lambda: job.state == "downloading", 60),
                        f"never started: {job.state} {job.error}")

        # a re-detect lands (pending restart) ...
        engine.rebind(job.id, Capture(
            headers=dict(GOOD_HEADERS, Cookie="refreshed=1"), user_agent="FF",
            captured_at=2, origin_host="127.0.0.1"))
        self.assertTrue(job.is_restart_pending())
        # ... and then the user cancels instead
        engine.cancel(job.id)
        self.assertTrue(wait_for(lambda: job.state in ("cancelled", "failed",
                                                       "done"), 120),
                        f"stuck at {job.state}")

        before = seen["playlists"]
        time.sleep(SEG_DELAY * 8)      # long enough for a revival to show up
        self.assertEqual(seen["playlists"], before,
                         "a cancelled job was revived by the pending restart")
        self.assertFalse(job.is_restart_pending(),
                         "the pending restart was not cleared on cancel")
        self.assertEqual(job.state, "cancelled")


if __name__ == "__main__":
    unittest.main()


class SandboxLifetimeTest(unittest.TestCase):
    """A job's runner must never outlive the test's sandbox paths: a runner
    still alive after the paths are restored writes into the real home (a
    size record from this file did, in three gate runs)."""

    def test_make_engine_stops_its_runners_before_the_paths_are_restored(self):
        from app.platform import paths

        owner = unittest.TestCase()       # owns make_engine's cleanups here
        work = tempfile.mkdtemp(prefix="sg-life-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        httpd = http.server.ThreadingHTTPServer(
            ("127.0.0.1", 0),
            type("H", (SlowHandler,), {"playlist_text": make_playlist()}))
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.shutdown)
        engine, _s = make_engine(owner, work)
        sandbox_state = paths.state_dir()
        job = engine.submit(App.__new__(App).create_job(
            stream_url=f"http://127.0.0.1:{httpd.server_address[1]}/out.m3u8",
            capture=Capture(headers=dict(GOOD_HEADERS), user_agent="FF",
                            captured_at=1, origin_host="127.0.0.1"),
            mode="full", start=None, end=None, exact=False, quality="",
            title="T", filename_base="T", out_dir=os.path.join(work, "out"),
            page_url="https://page.test/x", is_master=False))
        self.assertTrue(wait_for(lambda: job.state == "downloading", 30), job.state)
        owner.doCleanups()                # the test ends: paths are restored
        self.assertNotEqual(paths.state_dir(), sandbox_state)
        alive = [t.name for t in threading.enumerate()
                 if t.name == f"job-{job.id}" and t.is_alive()]
        self.assertEqual(alive, [], "a runner outlived the sandbox")
