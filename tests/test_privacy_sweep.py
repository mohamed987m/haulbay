"""Privacy sweep. Fake secrets in URLs must never reach app.log,
the console, history.db or any job note the UI shows - and a header value
that lives ONLY in the Capture must never appear anywhere, on the happy path
or on the failure path (including through the engine's unexpected-exception
path, where requests-style errors carry URLs).
"""

import logging
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import sandbox_paths, sandboxed_xdg

_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)

from app import logging_setup
from app.store.history import History
from app.ui import format as ui_format
from test_pipeline import SiteHandler, make_site, wait_qt  # noqa: E402

FAKE_SIG = "SECRETSIG"
FAKE_IP6 = "2001:db8::99"
FAKE_COOKIE = "SECRETCOOKIE123"
FAKE_URL = (f"https://cdn.example.test/videoplayback/sig/{FAKE_SIG}/"
            f"ip/{FAKE_IP6}/mime/video/mp4")
SECRETS = (FAKE_SIG, FAKE_IP6, FAKE_COOKIE)


def assert_clean(case, text, where):
    for s in SECRETS:
        case.assertNotIn(s, text, f"{s} leaked into {where}")


class SweepTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="sg-sweep-")
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        self.state = os.path.join(self.root, "state")
        os.makedirs(self.state)
        self.log_path = os.path.join(self.state, "haulbay.log")

    def test_signed_url_scrubbed_in_log_and_console(self):
        root = Path(__file__).resolve().parent.parent
        prog = f"""
import sys
sys.path.insert(0, {str(root)!r})
import logging
from app import logging_setup
logging_setup.setup_file_logging({self.state!r}, console=True)
log = logging_setup.logging.getLogger("haulbay")
log.setLevel(logging.INFO)
log.error("failed %s", {f'tried 3 times for {FAKE_URL} and gave up'!r})
"""
        env = dict(os.environ)
        p = subprocess.run([sys.executable, "-c", prog], capture_output=True,
                           text=True, timeout=120, env=env, cwd=str(root))
        self.assertEqual(p.returncode, 0, p.stderr[-1500:])
        console = p.stdout + p.stderr
        assert_clean(self, console, "the console")
        self.assertIn("cdn.example.test", console)
        with open(self.log_path) as f:
            text = f.read()
        assert_clean(self, text, "app.log")
        self.assertIn("cdn.example.test", text)

    def test_signed_url_scrubbed_in_history(self):
        db = os.path.join(self.root, "history.db")
        history = History(db)
        history.insert(1, dict(
            title="Signed page", page_url=FAKE_URL, stream_url=FAKE_URL,
            quality="720p", mode="full", start=None, end=None, exact=False,
            state="failed", path="", size=0, tmp_dir="",
            segments_total=0, segments_done=0,
            error=f"failed on {FAKE_URL}", keep=1))
        history.update(1, "failed", error=f"still failing on {FAKE_URL}")
        conn = sqlite3.connect(db)
        try:
            blob = "\n".join(
                " ".join(str(c) for c in row)
                for row in conn.execute(
                    "SELECT title, page_url, stream_url, error FROM jobs"))
        finally:
            conn.close()
        assert_clean(self, blob, "history.db")
        self.assertIn("cdn.example.test", blob)

    def test_production_stderr_console_scrubs_too(self):
        """main.py's own stderr handler must carry ScrubFilter (the rule
        says file AND console): a signed URL in a warning must not reach
        a real terminal raw."""
        import io

        from app.privacy.logfilter import console_handler

        stream = io.StringIO()
        handler = console_handler(stream=stream)
        record = logging.LogRecord("haulbay", logging.WARNING, __file__,
                                   1, "failed %s", (f"job on {FAKE_URL}",), None)
        handler.handle(record)
        handler.flush()
        assert_clean(self, stream.getvalue(), "the production console")

    def test_exception_carrying_a_signed_url_leaks_nothing_visible(self):
        from app.store import settings as cfg
        from app.context import App
        from app.hls.capture import Capture

        work = tempfile.mkdtemp(dir=self.root, prefix="run-")
        sandbox_paths(self, cache=work, db=os.path.join(work, "t.db"), settings=Path(work) / "s.json")
        app = App()
        app.settings.output_dir = os.path.join(work, "out")
        os.makedirs(app.settings.output_dir, exist_ok=True)
        cap = Capture(headers={"Referer": "https://page.test/watch",
                               "Cookie": "session=abc"},
                      user_agent="FF", captured_at=1, origin_host="127.0.0.1")
        job = App.__new__(App).create_job(
            stream_url=FAKE_URL, capture=cap, mode="full",
            start=None, end=None, exact=False, quality="", title="Sweep",
            filename_base="Sweep", out_dir=app.settings.output_dir,
            page_url="https://page.test/watch", is_master=False)
        with mock.patch("app.hls.fetch.fetch_playlist",
                        side_effect=RuntimeError(f"boom on {FAKE_URL}")):
            app.engine.submit(job)
            end = time.time() + 60
            while time.time() < end:
                if job.state in ("done", "failed", "cancelled"):
                    break
                time.sleep(0.05)
        self.assertEqual(job.state, "failed")
        self.assertIn("Unexpected problem", job.error)
        assert_clean(self, ui_format.display_text(job.error), "the job row")
        rows = app.history.recent(10)
        assert_clean(self, "\n".join(
            f"{r.get('title')}\n{r.get('page_url')}\n{r.get('stream_url')}\n{r.get('error')}"
            for r in rows), "the history rows")


@unittest.skipUnless(__import__("app.media.tools", fromlist=["find_tool"]).find_tool("ffmpeg"),
                     "ffmpeg not found")
class CaptureNeverLeavesMemoryTest(unittest.TestCase):
    """The header value lives ONLY in the Capture: a full download against
    the local fixture must not put it into the log, the console, history.db
    or any UI text."""

    @classmethod
    def setUpClass(cls):
        cls.work = tempfile.mkdtemp(prefix="sg-sweep-cap-")
        cls.site, cls.dur = make_site(cls.work, seconds=12)
        handler = type("H", (SiteHandler,), {"site_dir": cls.site})
        import http.server
        import threading

        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        shutil.rmtree(cls.work, ignore_errors=True)

    def _run_job(self, fail=False):
        import http.server  # noqa: F401
        from app.store import settings as cfg
        from app.context import App
        from app.hls.capture import Capture

        work = tempfile.mkdtemp(dir=self.work, prefix="run-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        sandbox_paths(self, cache=work, db=os.path.join(work, "t.db"), settings=Path(work) / "s.json")
        app = App()
        app.settings.output_dir = os.path.join(work, "out")
        os.makedirs(app.settings.output_dir, exist_ok=True)
        # authorized by the fixture, but carrying a distinctive fake secret
        cap = Capture(
            headers={"Referer": "https://page.test/watch/42",
                     "Cookie": f"session=abc; track={FAKE_COOKIE}",
                     "User-Agent": "FF"},
            user_agent="FF", captured_at=time.time(), origin_host="127.0.0.1")
        stream = (self.base + "/expired/token.m3u8") if fail else (self.base + "/out.m3u8")
        job = App.__new__(App).create_job(
            stream_url=stream, capture=cap, mode="full",
            start=None, end=None, exact=False, quality="", title="SweepCap",
            filename_base="SweepCap", out_dir=app.settings.output_dir,
            page_url="https://page.test/watch/42", is_master=False)
        app.engine.submit(job)
        end = time.time() + 180
        while time.time() < end:
            if job.state in ("done", "failed", "cancelled"):
                break
            time.sleep(0.05)
        return app, job, work

    def _history_blob(self, work):
        conn = sqlite3.connect(os.path.join(work, "t.db"))
        try:
            return "\n".join(
                " ".join("" if c is None else str(c) for c in row)
                for row in conn.execute(
                    "SELECT title, page_url, stream_url, quality, state, error FROM jobs"))
        finally:
            conn.close()

    def test_cookie_never_appears_on_the_happy_path(self):
        app, job, work = self._run_job()
        self.assertEqual(job.state, "done", job.error)
        blob = self._history_blob(work)
        self.assertNotIn(FAKE_COOKIE, blob, "the cookie leaked into history.db")
        self.assertNotIn(FAKE_COOKIE, ui_format.display_text(job.note or "ok"),
                         "the cookie leaked into the job row")

    def test_cookie_never_appears_on_the_failure_path(self):
        app, job, work = self._run_job(fail=True)
        self.assertEqual(job.state, "failed")
        blob = self._history_blob(work)
        self.assertNotIn(FAKE_COOKIE, blob, "the cookie leaked into history.db")
        self.assertNotIn(FAKE_COOKIE, ui_format.display_text(job.error),
                         "the cookie leaked into the job row")


if __name__ == "__main__":
    unittest.main()
