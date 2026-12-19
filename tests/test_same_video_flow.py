"""Pressing Download again on a FULL video that already
has a download offers that download instead of starting a second one.
Real App/MainWindow, a local fixture stream, dialogs' exec patched."""

import http.server
import os
import shutil
import sys
import tempfile
import threading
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


from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from app.store import settings as cfg
from app.context import App, DetectionRequest
from app.hls.capture import Capture
from app.core.resume import ResumeInspection
from app.ipc.server import ExtensionServer
from app.ui import already_dialog
from app.ui import continue_dialog as resume_dialog
from app.ui.main_window import MainWindow
from test_pipeline import (HAVE_FFMPEG, SiteHandler, fresh_capture, make_site,
                           wait_for)

PAGE = "https://video.example.invalid/watch?v=abc123"


class ResumeDialogMismatchTest(unittest.TestCase):
    """Resume is disabled, with a one-line reason, when the stream differs."""

    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def _job(self):
        return App.__new__(App).create_job(
            stream_url="http://127.0.0.1:9/v.m3u8", capture=fresh_capture(),
            mode="full", start=None, end=None, exact=False, quality="",
            title="T", filename_base="Kept Name", out_dir="/tmp",
            page_url=PAGE, is_master=False)

    def test_mismatching_stream_disables_resume(self):
        dialog = resume_dialog.ContinueDialog(
            self._job(), ResumeInspection(matches=False, reasons=["Durations differ."]))
        self.addCleanup(dialog.deleteLater)
        self.assertFalse(dialog.resume_btn.isEnabled())
        self.assertTrue(dialog.start_btn.isEnabled())
        self.assertTrue(dialog.resume_reason.text())
        self.assertEqual(len(dialog.resume_reason.text().splitlines()), 1)

    def test_matching_stream_keeps_resume_enabled(self):
        dialog = resume_dialog.ContinueDialog(self._job(), ResumeInspection(matches=True))
        self.addCleanup(dialog.deleteLater)
        self.assertTrue(dialog.resume_btn.isEnabled())
        self.assertEqual(dialog.name_edit.text(), "Kept Name")


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class SameVideoFlowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])
        cls.work = tempfile.mkdtemp(prefix="sg-same-flow-")
        cls.site, cls.dur = make_site(cls.work, seconds=12)
        handler = type("H", (SiteHandler,), {"site_dir": cls.site})
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        cls.url = cls.base + "/out.m3u8"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        shutil.rmtree(cls.work, ignore_errors=True)

    def setUp(self):
        run = tempfile.mkdtemp(dir=self.work, prefix="run-")
        self.addCleanup(lambda: shutil.rmtree(run, ignore_errors=True))
        sandbox_paths(self, cache=run, db=Path(run, "t.db"), settings=Path(run, "s.json"))
        self.app = App()
        self.out = os.path.join(run, "out")
        os.makedirs(self.out, exist_ok=True)
        self.app.settings.output_dir = self.out
        server = ExtensionServer(self.app, path=Path(run, "s.sock"))
        server.start()
        self.addCleanup(server.stop)
        self.window = MainWindow(self.app, server)
        self.addCleanup(self.window.hide)
        self.boxes = []
        patcher = mock.patch.object(
            QMessageBox, "information",
            side_effect=lambda *a, **k: self.boxes.append(a[2] if len(a) > 2 else ""))
        patcher.start()
        self.addCleanup(patcher.stop)
        # a match needs a fingerprint on both sides; these clicks
        # carry no window measurement, so every click of this video gets one
        p = mock.patch("app.ui.window_flow.content_of", return_value="120:30=1000,60=2000")
        p.start()
        self.addCleanup(p.stop)
        # the window would pop itself up after every submit
        for name in ("_restore_window", "tray_show_message"):
            p = mock.patch.object(MainWindow, name, lambda *a, **k: None)
            p.start()
            self.addCleanup(p.stop)

    def _click(self, mode="full", start=None, end=None, name="Clip",
               capture=None, duration="probe"):
        req = DetectionRequest(title="Page Title", page_url=PAGE)
        data = {"mode": mode, "start": start, "end": end, "exact": False,
                "quality": "", "filename": name, "out_dir": self.out,
                "stream_url": self.url, "quality_uri": self.url,
                "quality_attrs": None, "quality_index": 0, "audio_key": None,
                "audio_name": "",
                "duration": self.dur if duration == "probe" else duration}
        streams = [(self.url, capture or fresh_capture())]
        self.window.submit_detection(req, data, streams)

    def _ids(self):
        return sorted(j.id for j in self.app.engine.jobs())

    def _ended(self, job, timeout=120):
        self.assertTrue(wait_for(
            lambda: job.state in ("done", "failed", "cancelled"), timeout),
            f"job never ended: {job.state}")

    def _cancelled_job(self):
        os.environ["SG_TEST_DELAY"] = "0.4"
        self.addCleanup(lambda: os.environ.pop("SG_TEST_DELAY", None))
        self._click()
        job = self.app.engine.jobs()[0]
        self.assertTrue(wait_for(lambda: job.segments_done >= 1, 60), job.state)
        self.app.engine.cancel(job.id)
        self.assertTrue(wait_for(lambda: job.state == "cancelled", 30))
        os.environ.pop("SG_TEST_DELAY", None)
        return job

    def _resume_choice(self, choice):
        shown = []

        def fake_exec(dialog):
            shown.append(dialog)
            dialog.choice = choice
            return QDialog.Accepted if choice != "cancel" else QDialog.Rejected

        return shown, mock.patch.object(resume_dialog.ContinueDialog, "exec", fake_exec)

    def _already_choice(self, choice):
        shown = []

        def fake_exec(dialog):
            shown.append(dialog)
            dialog.choice = choice
            return QDialog.Accepted if choice != "cancel" else QDialog.Rejected

        return shown, mock.patch.object(already_dialog.AlreadyDownloadedDialog,
                                        "exec", fake_exec)

    def test_duplicate_while_failed_shows_resume_and_no_new_job(self):
        # no browser headers: the protected fixture refuses -> failed
        self._click(capture=Capture(headers={}, user_agent="x",
                                    origin_host="127.0.0.1"))
        job = self.app.engine.jobs()[0]
        self._ended(job)
        self.assertEqual(job.state, "failed")
        shown, patch = self._resume_choice("cancel")
        with patch:
            self._click()
        self.assertEqual(len(shown), 1, "the Resume dialog was not shown")
        self.assertIs(shown[0].job, job)
        self.assertEqual(self._ids(), [job.id], "a second job was created")

    def test_resume_continues_the_same_job(self):
        job = self._cancelled_job()
        shown, patch = self._resume_choice("resume")
        with patch:
            self._click()
        self.assertEqual(len(shown), 1)
        self.assertEqual(self._ids(), [job.id])
        self._ended(job)
        self.assertEqual(job.state, "done", job.error)
        self.assertTrue(Path(self.out, "Clip.mp4").is_file(),   # no subfolder
                        sorted(os.listdir(self.out)))

    def test_start_over_replaces_the_kept_parts(self):
        job = self._cancelled_job()
        old_folder = job.tmp_dir
        shown, patch = self._resume_choice("start_over")
        with patch:
            self._click()
        self.assertEqual(self._ids(), [job.id])
        self.assertFalse(old_folder and Path(old_folder).exists(),
                         "start over must delete the kept parts")
        self._ended(job)
        self.assertEqual(job.state, "done", job.error)

    def _done_job(self):
        self._click()
        job = self.app.engine.jobs()[0]
        self._ended(job)
        self.assertEqual(job.state, "done", job.error)
        return job

    def test_duplicate_while_done_with_file_present(self):
        job = self._done_job()
        shown, patch = self._already_choice("cancel")
        with patch:
            self._click()
        self.assertEqual(len(shown), 1, "the Already downloaded dialog was not shown")
        self.assertTrue(shown[0].file_exists)
        self.assertTrue(shown[0].open_btn.isEnabled())
        self.assertIn(job.path, shown[0].path_label.text())
        self.assertEqual(self._ids(), [job.id])

    def test_open_hands_the_file_to_the_platform_opener(self):
        # Qt 6.12 opened it through the portal's "Open with" chooser
        from app.ui import window_flow
        job = self._done_job()
        shown, patch = self._already_choice("open")
        with patch, mock.patch.object(window_flow.reveal, "open_file") as opened:
            self._click()
        opened.assert_called_once_with(job.path)
        self.assertEqual(self._ids(), [job.id])

    def test_duplicate_while_done_with_file_missing(self):
        job = self._done_job()
        os.remove(job.path)
        shown, patch = self._already_choice("cancel")
        with patch:
            self._click()
        self.assertFalse(shown[0].file_exists)
        self.assertFalse(shown[0].open_btn.isEnabled())
        self.assertIn("missing", shown[0].state_label.text())

    def test_download_again_creates_a_new_job(self):
        job = self._done_job()
        shown, patch = self._already_choice("again")
        with patch:
            self._click(name="Clip again")
        self.assertEqual(len(self._ids()), 2)
        newest = self.app.engine.jobs()[0]
        self.assertNotEqual(newest.id, job.id)
        self.assertIsNotNone(newest.identity)

    def test_active_duplicate_keeps_the_already_downloading_notice(self):
        os.environ["SG_TEST_DELAY"] = "0.4"
        self.addCleanup(lambda: os.environ.pop("SG_TEST_DELAY", None))
        self._click()
        job = self.app.engine.jobs()[0]
        self.addCleanup(self.app.engine.cancel, job.id)
        self._click()
        self.assertEqual(self._ids(), [job.id])
        self.assertTrue(any("already in the queue" in (b or "") for b in self.boxes),
                        self.boxes)

    def test_cut_after_full_is_a_new_job_without_dialog(self):
        self._done_job()
        r_shown, r_patch = self._resume_choice("cancel")
        a_shown, a_patch = self._already_choice("cancel")
        with r_patch, a_patch:
            self._click(mode="range", start=2.0, end=6.0, name="Cut")
        self.assertEqual((r_shown, a_shown), ([], []))
        self.assertEqual(len(self._ids()), 2)

    def test_full_after_cut_is_a_new_job(self):
        self._click(mode="range", start=2.0, end=6.0, name="Cut")
        cut = self.app.engine.jobs()[0]
        self._ended(cut)
        r_shown, r_patch = self._resume_choice("cancel")
        a_shown, a_patch = self._already_choice("cancel")
        with r_patch, a_patch:
            self._click()
        self.assertEqual((r_shown, a_shown), ([], []))
        self.assertEqual(len(self._ids()), 2)

    def test_mismatching_stream_disables_resume_in_the_flow(self):
        job = self._cancelled_job()
        shown, patch = self._resume_choice("cancel")
        bad = ResumeInspection(matches=False, reasons=["Segment durations differ."])
        with patch, mock.patch.object(self.app.engine, "inspect_resume",
                                      return_value=bad):
            self._click()
        self.assertEqual(len(shown), 1)
        self.assertFalse(shown[0].resume_btn.isEnabled())
        self.assertTrue(shown[0].start_btn.isEnabled())
        self.assertEqual(self._ids(), [job.id])


if __name__ == "__main__":
    unittest.main()
