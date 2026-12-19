"""The public test/UI hooks of MainWindow and the dialogs.

Each hook is driven on the real window and the real dialogs (offscreen).
These names stay stable through the UI rewrite."""

import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import DialogPatcher, sandbox_paths, sandboxed_xdg  # noqa: E402

_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


from PySide6.QtWidgets import QApplication  # noqa: E402

from app.context import App, DetectionRequest  # noqa: E402
from app.core.resume import ResumeInspection  # noqa: E402
from app.ipc.server import ExtensionServer  # noqa: E402
from app.ui import dialogs, main_window  # noqa: E402
from app.ui import window_flow, window_selection  # noqa: E402
from app.ui.already_dialog import AlreadyDownloadedDialog  # noqa: E402
from app.ui.main_window import MainWindow  # noqa: E402
from app.ui.continue_dialog import ContinueDialog as ResumeDialog  # noqa: E402
from app.ui.settings import SettingsDialog  # noqa: E402
from test_pipeline import fresh_capture  # noqa: E402


def _job(app, work, jid, state="queued"):
    job = app.create_job(
        stream_url="http://127.0.0.1:9/v.m3u8", capture=fresh_capture(),
        mode="full", start=None, end=None, exact=False, quality="",
        title=f"J{jid}", filename_base=f"J{jid}", out_dir=work,
        page_url="https://page.test/x", is_master=False)
    job.id = jid
    job.state = state
    return job


class WindowHooksTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-win-api-")
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))
        sandbox_paths(self, cache=self.work, db=Path(self.work) / "h.db",
                      settings=Path(self.work) / "s.json")
        self.app = App()
        self.server = ExtensionServer(self.app, path=Path(self.work) / "a.sock")
        self.server.start()
        self.addCleanup(self.server.stop)
        self.window = MainWindow(self.app, self.server)
        self.window.show()
        self.addCleanup(self.window.hide)
        self.qt.processEvents()

    def _show(self, jid, state="queued"):
        job = self.app.engine.register(_job(self.app, self.work, jid, state))
        self.app.signals.job_event.emit(job)
        return job

    def test_submit_detection_reports_a_missing_capture(self):
        req = DetectionRequest(title="T", page_url="https://page.test/x")
        data = {"mode": "full", "start": None, "end": None, "exact": False,
                "quality": "", "filename": "T", "out_dir": self.work,
                "stream_url": "https://cdn.test/x.m3u8",
                "quality_uri": "https://cdn.test/x.m3u8"}
        with DialogPatcher(main_window, window_flow, window_selection) as shown:
            self.window.submit_detection(req, data, [])
        self.assertTrue(shown)
        self.assertEqual(self.app.engine.jobs(), [])

    def test_sort_by_and_sort_state(self):
        self.window.sort_by("Size", True)
        self.assertEqual(self.window.sort_state(), ("size", True))
        self.assertEqual(self.app.settings.sort_key, "size")
        # "last_attempt" is the "Added" column now
        self.window.sort_by("last_attempt", False)
        self.assertEqual(self.window.sort_state(), ("added", False))
        self.assertFalse(self.app.settings.sort_desc)

    def test_job_row(self):
        self._show(501)
        self._show(502)
        rows = {self.window.job_row(501), self.window.job_row(502)}
        self.assertEqual(rows, {0, 1})
        self.assertIsNone(self.window.job_row(999))

    def test_refresh_shows_history_rows(self):
        self.app.history.insert(61, dict(title="Earlier", state="done"))
        self.window.refresh()
        model = self.window.table.model()          # the one list
        titles = [model.index(i, 0).data() for i in range(model.rowCount())]
        self.assertIn("Earlier", titles)

    def test_tick_waiting_times_out_with_the_app_clock(self):
        job = self._show(71, "needs_link")
        self.app.set_clock(lambda: 1000.0)
        self.app.ask_redetect(71, lambda payload: None)
        self.window.tick_waiting()
        self.assertEqual(job.state, "needs_link")
        self.app.set_clock(lambda: 1121.0)
        self.window.tick_waiting()
        self.assertEqual(job.state, "failed")
        self.assertIn("2 minutes", job.error)

    def test_the_second_tick_redraws_while_a_download_runs(self):
        # the speed is shown once a second, so a stall reads 0 by itself
        self._show(72, "queued")
        before = self.window.render_count
        self.window.tick_waiting()
        self.assertEqual(self.window.render_count, before, "nothing runs: no redraw")
        self._show(73, "downloading")
        before = self.window.render_count
        self.window.tick_waiting()
        self.assertEqual(self.window.render_count, before + 1)

    def test_last_resume_dialog_starts_empty(self):
        self.assertIsNone(self.window.last_resume_dialog)

    def test_cancel_all_and_wait_flags_active_jobs(self):
        live = self._show(81, "downloading")
        done = self._show(82, "done")
        self.window.cancel_all_and_wait()
        self.assertTrue(live.is_cancel_requested())
        self.assertFalse(done.is_cancel_requested())

    def test_quit_app_cancels_and_quits(self):
        live = self._show(91, "downloading")
        quits = []
        with mock.patch("app.ui.main_window.QApplication.quit",
                        side_effect=lambda: quits.append(1)):
            self.window.quit_app()
        self.assertEqual(quits, [1])
        self.assertTrue(live.is_cancel_requested())


class DialogHooksTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-dlg-api-")
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))
        sandbox_paths(self, cache=self.work, db=Path(self.work) / "h.db",
                      settings=Path(self.work) / "s.json")
        self.app = App()

    def _pump_until(self, predicate, timeout):
        end = time.time() + timeout
        while time.time() < end:
            self.qt.processEvents()
            if predicate():
                return True
            time.sleep(0.02)
        return predicate()

    def test_download_dialog_accept_before_probe_and_probe_finished(self):
        dlg = dialogs.DownloadDialog(
            self.app, "T", [("http://127.0.0.1:9/v.m3u8", fresh_capture())], None)
        self.addCleanup(lambda: self._pump_until(dlg.probe_finished, 30))
        with DialogPatcher(dialogs) as shown:
            dlg.accept_with_current()
        if dlg.stream_combo.count() == 0:
            self.assertTrue(shown, "Download before a probe result was silent")
        self.assertTrue(self._pump_until(dlg.probe_finished, 30),
                        "the probe never finished")
        dlg.reject()

    def test_settings_dialog_accept_with_current_saves(self):
        dlg = SettingsDialog(self.app)
        out = os.path.join(self.work, "videos")
        os.makedirs(out)
        dlg.category_edits["Video"].setText(out)      # per category
        with DialogPatcher(sys.modules[SettingsDialog.__module__]):
            dlg.accept_with_current()
        self.assertEqual(self.app.settings.category_dirs["Video"], out)
        self.assertTrue(Path(self.work, "s.json").is_file())

    def test_resume_dialog_choose(self):
        job = _job(self.app, self.work, 5)
        dlg = ResumeDialog(job, ResumeInspection(matches=True))
        dlg.choose("cancel")
        self.assertEqual(dlg.choice, "cancel")
        self.assertEqual(dlg.result(), 0)

    def test_already_downloaded_dialog_choose(self):
        dlg = AlreadyDownloadedDialog("T", None, "")
        dlg.choose("again")
        self.assertEqual(dlg.choice, "again")
        self.assertEqual(dlg.result(), 1)


if __name__ == "__main__":
    unittest.main()
