"""Cancel, remove and window-close during a real download
end cleanly (no failed state, no ERROR/unexpected log line) and keep the
kept partial folder."""

import http.server
import logging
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
from app.ipc.server import ExtensionServer
from app.ui.main_window import MainWindow
from helpers import sandbox_paths, sandboxed_xdg
from test_pipeline import HAVE_FFMPEG, SiteHandler, fresh_capture, make_site, wait_for
from helpers import make_engine

_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


class LogCapture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        self.records.append(record)

    def errors(self):
        return [r for r in self.records
                if r.levelno >= logging.ERROR
                or "unexpected" in r.getMessage().lower()]


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class CancelCleanTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.work = tempfile.mkdtemp(prefix="sg-clean-")
        cls.site = make_site(cls.work, seconds=30)[0]
        handler = type("H", (SiteHandler,), {"site_dir": cls.site})
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        shutil.rmtree(cls.work, ignore_errors=True)

    def setUp(self):
        self.run_dir = tempfile.mkdtemp(dir=self.work, prefix="run-")
        self.addCleanup(lambda: shutil.rmtree(self.run_dir, ignore_errors=True))
        self.old_delay = os.environ.get("SG_TEST_DELAY")
        os.environ["SG_TEST_DELAY"] = "0.5"
        self.addCleanup(self._restore_delay)
        self.log = LogCapture()
        logger = logging.getLogger("haulbay")
        logger.addHandler(self.log)
        self.addCleanup(logger.removeHandler, self.log)

    def _restore_delay(self):
        if self.old_delay is None:
            os.environ.pop("SG_TEST_DELAY", None)
        else:
            os.environ["SG_TEST_DELAY"] = self.old_delay

    def _engine(self):
        engine, s = make_engine(self, self.run_dir)
        return engine, s

    def _job(self, engine, work, url=None):
        out = os.path.join(work, "out")
        os.makedirs(out, exist_ok=True)
        return App.__new__(App).create_job(
            stream_url=url or (self.base + "/out.m3u8"), capture=fresh_capture(),
            mode="full", start=None, end=None, exact=False, quality="",
            title="Clean", filename_base="Clean", out_dir=out,
            page_url="https://page.test/watch/42", is_master=False)

    def _wait_running(self, job):
        self.assertTrue(wait_for(
            lambda: job.state == "downloading" and job.segments_done >= 1, 90),
            f"job never started: {job.state} {job.error}")

    def test_cancel_keeps_partials_and_logs_no_error(self):
        engine, _s = self._engine()
        job = self._job(engine, self.run_dir)
        engine.submit(job)
        self._wait_running(job)
        folder = job.tmp_dir
        engine.cancel(job.id)
        self.assertTrue(wait_for(lambda: job.state == "cancelled", 30),
                        f"state={job.state} error={job.error}")
        self.assertTrue(Path(folder).is_dir(), "cancel must keep the partials")
        self.assertEqual(self.log.errors(), [])

    def test_remove_deletes_the_folder_and_logs_no_error(self):
        engine, _s = self._engine()
        job = self._job(engine, self.run_dir)
        engine.submit(job)
        self._wait_running(job)
        folder = job.tmp_dir
        engine.remove(job.id)
        self.assertIsNone(engine.job(job.id))
        self.assertFalse(Path(folder).exists(), "Remove must delete the folder")
        self.assertEqual(self.log.errors(), [])

    def test_zero_keep_failure_cleans_before_publishing(self):
        settings = cfg.Settings(output_dir=os.path.join(self.run_dir, "out"),
                                auto_clean_partials=True, partials_keep_hours=0)
        folders = []
        published = []

        def on_event(job):
            if job.tmp_dir:
                folders.append(job.tmp_dir)
            if job.state == "failed":
                published.append((job.tmp_dir,
                                  bool(job.tmp_dir) and Path(job.tmp_dir).is_dir()))

        engine, _s = make_engine(self, self.run_dir, settings, on_event=on_event)
        job = self._job(engine, self.run_dir,
                        url=self.base + "/expired/token.m3u8")
        engine.submit(job)
        self.assertTrue(wait_for(lambda: job.state == "failed", 60),
                        f"state={job.state} error={job.error}")
        self.assertEqual(job.tmp_dir, "")
        self.assertEqual(published, [("", False)])
        self.assertTrue(folders, "the job never created a temp folder")
        self.assertFalse(Path(folders[-1]).exists(),
                         "the folder was removed after the failed state")

    def test_window_close_cancels_the_job_and_logs_no_error(self):
        from PySide6.QtWidgets import QApplication

        qt = QApplication.instance() or QApplication([])
        sandbox_paths(self, cache=self.run_dir, db=Path(self.run_dir, "t.db"), settings=Path(self.run_dir, "s.json"))
        app = App()
        app.settings.close_to_tray = False
        server = ExtensionServer(app, path=Path(self.run_dir, "s.sock"))
        server.start()
        self.addCleanup(server.stop)
        window = MainWindow(app, server)
        window.show()
        qt.processEvents()
        job = self._job(app.engine, self.run_dir)
        folder = None
        app.engine.submit(job)
        self._wait_running(job)
        folder = job.tmp_dir
        window.close()
        qt.processEvents()
        self.assertTrue(wait_for(lambda: job.state == "cancelled", 30),
                        f"state={job.state} error={job.error}")
        self.assertTrue(Path(folder).is_dir(), "close must keep the partials")
        self.assertEqual(self.log.errors(), [])

    # with "close to tray" on, closing the window must
    # hide it and keep downloads running; a real quit cancels them first.

    def _window(self, close_to_tray: bool):
        from unittest import mock

        from PySide6.QtWidgets import QApplication

        qt = QApplication.instance() or QApplication([])
        sandbox_paths(self, cache=self.run_dir, db=Path(self.run_dir, "t.db"), settings=Path(self.run_dir, "s.json"))
        app = App()
        app.settings.close_to_tray = close_to_tray
        server = ExtensionServer(app, path=Path(self.run_dir, "s.sock"))
        server.start()
        self.addCleanup(server.stop)
        quits = []
        patcher = mock.patch("app.ui.main_window.QApplication.quit",
                             side_effect=lambda: quits.append(1))
        patcher.start()
        self.addCleanup(patcher.stop)
        window = MainWindow(app, server)
        window.show()
        qt.processEvents()
        job = self._job(app.engine, self.run_dir)
        app.engine.submit(job)
        self.addCleanup(app.engine.cancel, job.id)
        self._wait_running(job)
        return qt, app, window, job, quits

    def test_close_to_tray_keeps_download_running(self):
        from unittest import mock

        with mock.patch("app.ui.main_window.QSystemTrayIcon.isSystemTrayAvailable",
                        return_value=True):
            qt, app, window, job, quits = self._window(close_to_tray=True)
            window.close()
            qt.processEvents()
        self.assertFalse(window.isVisible(), "the window must be hidden")
        self.assertEqual(job.state, "downloading",
                         f"close to tray cancelled the job: {job.error}")
        self.assertEqual(quits, [], "close to tray must not quit")

    def test_close_without_tray_cancels_and_quits(self):
        qt, app, window, job, quits = self._window(close_to_tray=False)
        window.close()
        qt.processEvents()
        self.assertTrue(wait_for(lambda: job.state == "cancelled", 30),
                        f"state={job.state} error={job.error}")
        self.assertEqual(quits, [1], "the quit path did not run")

    def test_quit_cancels_active_job(self):
        qt, app, window, job, quits = self._window(close_to_tray=True)
        folder = job.tmp_dir
        window.quit_app()
        self.assertTrue(wait_for(lambda: job.state == "cancelled", 30),
                        f"state={job.state} error={job.error}")
        self.assertTrue(Path(folder).is_dir(), "quit must keep the partials")
        self.assertEqual(quits, [1])
        self.assertEqual(self.log.errors(), [])


class CancelAllDeadlineTest(unittest.TestCase):
    """_cancel_all_and_wait flags EVERY active job
    first, then joins them against one shared deadline - not 5 s per job."""

    def test_three_slow_jobs_stop_in_parallel(self):
        from PySide6.QtWidgets import QApplication

        QApplication.instance() or QApplication([])
        work = tempfile.mkdtemp(prefix="sg-cancel-all-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        sandbox_paths(self, cache=work, db=Path(work, "t.db"), settings=Path(work, "s.json"))
        app = App()
        server = ExtensionServer(app, path=Path(work, "s.sock"))
        server.start()
        self.addCleanup(server.stop)
        window = MainWindow(app, server)
        self.addCleanup(window.hide)
        flagged_at = []
        for jid in (901, 902, 903):
            job = App.__new__(App).create_job(
                stream_url="http://127.0.0.1:9/v.m3u8", capture=fresh_capture(),
                mode="full", start=None, end=None, exact=False, quality="",
                title=f"J{jid}", filename_base=f"J{jid}", out_dir=work,
                page_url="", is_master=False)
            job.id = jid
            job.state = "downloading"

            def runner(j=job):
                deadline = time.monotonic() + 30
                while not j.is_cancel_requested() and time.monotonic() < deadline:
                    time.sleep(0.005)
                flagged_at.append(time.monotonic())
                time.sleep(2.0)  # a slow worker winding down

            t = threading.Thread(target=runner, daemon=True)
            t.start()
            app.engine.register(job, runner=t)
        start = time.monotonic()
        window.cancel_all_and_wait()
        took = time.monotonic() - start
        self.assertEqual(len(flagged_at), 3)
        self.assertLess(max(flagged_at) - start, 0.5,
                        "a job was only flagged after another one was joined")
        self.assertLess(took, 4.0, f"joins ran one after another ({took:.1f}s)")
        for jid in (901, 902, 903):
            self.assertTrue(app.engine.job(jid).is_cancel_requested())

    def test_no_active_job_is_a_no_op(self):
        from PySide6.QtWidgets import QApplication

        QApplication.instance() or QApplication([])
        work = tempfile.mkdtemp(prefix="sg-cancel-none-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        sandbox_paths(self, cache=work, db=Path(work, "t.db"), settings=Path(work, "s.json"))
        app = App()
        server = ExtensionServer(app, path=Path(work, "s.sock"))
        server.start()
        self.addCleanup(server.stop)
        window = MainWindow(app, server)
        start = time.monotonic()
        window.cancel_all_and_wait()
        self.assertLess(time.monotonic() - start, 0.5)


if __name__ == "__main__":
    unittest.main()
