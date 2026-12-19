"""Quit. `core.lifecycle.shutdown` writes every running job
as `cancelled` (reason `quit`) before anything else, signals the cancel
tokens, joins the runners against one shared deadline and returns on time
even when the site has stopped answering. SIGINT and SIGTERM
go through the same shutdown. And the "shutting down" mark."""

import http.server
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests.platform_skips import assert_mode  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.core import lifecycle  # noqa: E402
from app.hls.capture import Capture  # noqa: E402
from app.platform import paths  # noqa: E402
from helpers import communicate_or_explain, make_engine, sandboxed_xdg  # noqa: E402
from test_pipeline import wait_for  # noqa: E402
from tests.platform_skips import linux_only  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
TESTS = Path(__file__).resolve().parent
PLAYLIST = "\n".join(["#EXTM3U", "#EXT-X-TARGETDURATION:2", "#EXT-X-MEDIA-SEQUENCE:0"]
                     + [f"#EXTINF:2.0,\nseg{i}.ts" for i in range(20)]
                     + ["#EXT-X-ENDLIST", ""])

_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


class StalledSite(http.server.BaseHTTPRequestHandler):
    """The playlist answers; every segment request hangs (sends nothing)."""
    release = None

    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path.split("?")[0].endswith(".m3u8"):
            body = PLAYLIST.encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.apple.mpegurl")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.release.wait(60)       # stalled: no status line, no body


def start_stalled_site(test):
    release = threading.Event()
    handler = type("H", (StalledSite,), {"release": release})
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    test.addCleanup(httpd.server_close)
    test.addCleanup(httpd.shutdown)
    test.addCleanup(release.set)
    return f"http://127.0.0.1:{httpd.server_address[1]}"


def capture():
    return Capture(headers={"Referer": "https://page.test/x", "Cookie": "session=abc"},
                   user_agent="FF", origin_host="127.0.0.1")


def submit_three(engine, base, out):
    from app.context import App

    jobs = []
    for n in range(3):
        job = App.__new__(App).create_job(
            stream_url=f"{base}/v{n}.m3u8", capture=capture(), mode="full",
            start=None, end=None, exact=False, quality="", title=f"Quit {n}",
            filename_base=f"Quit {n}", out_dir=out, page_url="https://page.test/x",
            is_master=False)
        jobs.append(engine.submit(job))
    return jobs


class QuitTest(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-quit-")
        self.addCleanup(shutil.rmtree, self.work, True)
        self.engine, self.settings = make_engine(self, self.work)
        self.base = start_stalled_site(self)

    def test_quit_writes_cancelled_within_deadline(self):
        jobs = submit_three(self.engine, self.base, self.settings.output_dir)
        self.assertTrue(wait_for(lambda: all(j.state == "downloading" for j in jobs), 30),
                        [j.state for j in jobs])
        time.sleep(0.3)             # the workers are now stuck in a read
        start = time.monotonic()
        report = lifecycle.shutdown(self.engine, deadline=2.0)
        elapsed = time.monotonic() - start
        self.assertLess(elapsed, 2.6, f"Quit took {elapsed:.2f} s")
        self.assertEqual(report.cancelled, 3)
        rows = self.engine.history.recent(10)
        self.assertEqual({r["state"] for r in rows}, {"cancelled"})
        self.assertEqual({r["reason"] for r in rows}, {"quit"})
        for job in jobs:
            self.assertEqual(job.state, "cancelled")
            self.assertTrue(job.tmp_dir and Path(job.tmp_dir).is_dir(),
                            "the parts are kept for Continue")

    def test_rows_are_cancelled_before_the_runners_are_joined(self):
        jobs = submit_three(self.engine, self.base, self.settings.output_dir)
        self.assertTrue(wait_for(lambda: all(j.state == "downloading" for j in jobs), 30))
        seen = {}

        class Clock:
            """Injected clock: call 1 is the start, call 2 the first
            deadline check of the join - the database is read there."""
            def __init__(clock):
                clock.t = 0.0
                clock.calls = 0

            def __call__(clock):
                clock.calls += 1
                if clock.calls == 2:
                    db = sqlite3.connect(str(self.engine.history.path))
                    try:
                        seen["rows"] = [s for (s,) in db.execute("SELECT state FROM jobs")]
                    finally:
                        db.close()
                clock.t += 0.4
                return clock.t

        lifecycle.shutdown(self.engine, deadline=1.0, clock=Clock())
        self.assertEqual(set(seen["rows"]), {"cancelled"})

    def test_a_paused_job_is_cancelled_too_and_late_results_are_refused(self):
        jobs = submit_three(self.engine, self.base, self.settings.output_dir)
        self.assertTrue(wait_for(lambda: all(j.state == "downloading" for j in jobs), 30))
        self.engine.pause(jobs[0].id)
        lifecycle.shutdown(self.engine, deadline=1.0)
        # its runner ends with the app, so it is stopped too
        self.assertEqual([j.state for j in jobs], ["cancelled"] * 3)
        # the stalled reads end later: nothing may change the rows any more
        self.assertFalse(self.engine.transition(jobs[1], "failed", "error"))
        self.assertEqual({r["state"] for r in self.engine.history.recent(10)},
                         {"cancelled"})

    def test_no_new_work_starts_after_quit(self):
        lifecycle.shutdown(self.engine, deadline=0.5)
        self.assertTrue(self.engine.closing)
        jobs = submit_three(self.engine, self.base, self.settings.output_dir)
        time.sleep(0.3)
        self.assertEqual({j.state for j in jobs}, {"cancelled"})

    def test_the_mark_is_written_0600_and_removed_last(self):
        mark = paths.quit_mark_path()
        lifecycle.shutdown(self.engine, deadline=0.5)
        self.assertTrue(mark.is_file())
        assert_mode(self, mark, 0o600)
        lifecycle.remove_quit_mark()
        self.assertFalse(mark.exists())
        lifecycle.remove_quit_mark()     # twice is fine


CHILD = """
import faulthandler, os, signal, sys, time
faulthandler.register(signal.SIGUSR1, all_threads=True)
sys.path.insert(0, {root!r}); sys.path.insert(0, {tests!r})
from pathlib import Path
from app.platform import paths
ctx = paths.use_paths({work!r}); ctx.__enter__()
from app.context import App
from app.core import lifecycle
from app.platform import quit as platform_quit
from test_quit import submit_three
app = App()
done = []
platform_quit.install_signal_handlers(lambda _sig: done.append(
    lifecycle.shutdown(app.engine, deadline=2.0)))
jobs = submit_three(app.engine, {base!r}, {work!r})
while not all(j.state == "downloading" for j in jobs):
    time.sleep(0.05)
print("STARTED", flush=True)
while not done:
    time.sleep(0.05)
app.history.close()
lifecycle.remove_quit_mark()
print("EXIT", done[0].cancelled, flush=True)
"""


@linux_only("POSIX SIGINT / SIGTERM sent to a child (faulthandler on SIGUSR1)")
class SignalTest(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-sig-")
        self.addCleanup(shutil.rmtree, self.work, True)
        self.base = start_stalled_site(self)

    def _run(self, sig):
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
        child = subprocess.Popen(
            [sys.executable, "-c", CHILD.format(root=str(ROOT), tests=str(TESTS),
                                                 work=self.work, base=self.base)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
            cwd=str(ROOT))
        self.addCleanup(lambda: child.poll() is None and child.kill())
        line = child.stdout.readline()
        self.assertIn("STARTED", line, child.stderr.read() if not line else line)
        start = time.monotonic()
        child.send_signal(sig)
        out, err = communicate_or_explain(self, child, 20, f"the {sig.name} child")
        elapsed = time.monotonic() - start
        self.assertEqual(child.returncode, 0, err[-2000:])
        self.assertIn("EXIT 3", out)
        self.assertLess(elapsed, 5.5, f"{sig.name} exit took {elapsed:.2f} s")
        db = sqlite3.connect(str(Path(self.work) / "state" / "haulbay" / "history.db"))
        try:
            got = {s for (s,) in db.execute("SELECT state FROM jobs")}
        finally:
            db.close()
        self.assertEqual(got, {"cancelled"})

    def test_sigterm_cancels(self):
        self._run(signal.SIGTERM)

    def test_sigint_cancels(self):
        self._run(signal.SIGINT)


if __name__ == "__main__":
    unittest.main()
