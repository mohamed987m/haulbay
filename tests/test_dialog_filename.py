"""The file name typed in the download dialog must be
the name of the saved file - through the real DownloadDialog, MainWindow and
engine, against a local fixture stream (no network). The Resume dialog's
name field must start from that name, not from the page title."""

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

from helpers import sandbox_paths, sandboxed_xdg

_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


from PySide6.QtWidgets import QApplication

from app.store import settings as cfg
from app.context import App, DetectionRequest
from app.core.resume import ResumeInspection
from app.ipc.server import ExtensionServer
from app.ui.dialogs import DownloadDialog
from app.ui.main_window import MainWindow
from app.ui.continue_dialog import ContinueDialog as ResumeDialog
from app.core.naming import default_filename
from test_pipeline import HAVE_FFMPEG, SiteHandler, fresh_capture, make_site

PAGE_TITLE = "Page Title From Browser"


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class TypedNameEndToEndTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])
        cls.work = tempfile.mkdtemp(prefix="sg-typed-name-")
        cls.site, cls.dur = make_site(cls.work, seconds=12)
        handler = type("H", (SiteHandler,), {"site_dir": cls.site})
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        shutil.rmtree(cls.work, ignore_errors=True)

    def _window(self):
        work = tempfile.mkdtemp(dir=self.work, prefix="run-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        sandbox_paths(self, cache=work, db=Path(work, "t.db"), settings=Path(work, "s.json"))
        app = App()
        app.settings.output_dir = os.path.join(work, "out")
        os.makedirs(app.settings.output_dir, exist_ok=True)
        server = ExtensionServer(app, path=Path(work, "s.sock"))
        server.start()
        self.addCleanup(server.stop)
        window = MainWindow(app, server)
        window.show()
        self.addCleanup(window.hide)
        return app, window

    def _pump_until(self, predicate, timeout):
        end = time.time() + timeout
        while time.time() < end:
            self.qt.processEvents()
            if predicate():
                return True
            time.sleep(0.02)
        return False

    def _download(self, typed: str | None, part: tuple | None = None):
        """Open the real dialog, type a name like a user, press Download."""
        app, window = self._window()
        url = self.base + "/out.m3u8"
        streams = [(url, fresh_capture())]
        req = DetectionRequest(title=PAGE_TITLE,
                               page_url="https://page.example.invalid/watch")
        dlg = DownloadDialog(app, PAGE_TITLE, streams, position=None,
                             video_duration=self.dur)
        self.addCleanup(lambda: self._pump_until(
            lambda: dlg.probe_finished(), 30))
        self.assertTrue(self._pump_until(
            lambda: dlg.stream_combo.count() > 0, 60), "probing never finished")
        for _ in range(5):
            self.qt.processEvents()
            time.sleep(0.02)
        if part is not None:
            dlg.radio_part.setChecked(True)
            dlg.start_edit.setText(part[0])
            dlg.end_edit.setText(part[1])
            self.qt.processEvents()
        if typed is not None:
            # select-all + typing, one character at a time like a keyboard
            dlg.name_edit.selectAll()
            for ch in typed:
                dlg.name_edit.insert(ch)
                self.qt.processEvents()
            self.qt.processEvents()
            self.assertEqual(dlg.name_edit.text(), typed)
        dlg.accept_with_current()
        self.assertTrue(dlg.result_data, "the dialog did not produce a result")
        window.submit_detection(req, dlg.result_data, streams)
        job = app.engine.jobs()[0]
        self.assertTrue(self._pump_until(
            lambda: job.state in ("done", "failed", "cancelled"), 240),
            f"job never ended: {job.state}")
        self.assertEqual(job.state, "done", job.error)
        return app, job

    def _saved_names(self, app):
        # every download goes into its category folder
        return sorted(p.name for p in Path(app.settings.output_dir).iterdir())

    def test_typed_name_full_download(self):
        app, job = self._download("My Clip")
        self.assertEqual(self._saved_names(app), ["My Clip.mp4"])

    def test_typed_name_with_slash(self):
        app, job = self._download("a/b")
        self.assertEqual(self._saved_names(app), ["a b.mp4"])

    def test_typed_name_part_download_kept(self):
        app, job = self._download("My Part", part=("3", "7"))
        self.assertEqual(self._saved_names(app), ["My Part.mp4"])

    def test_default_name_part_still_grows(self):
        # untouched default name: the file is named for what was really saved
        app, job = self._download(None, part=("3", "7"))
        self.assertIsNotNone(job.saved_range)
        want = default_filename(PAGE_TITLE, *job.saved_range) + ".mp4"
        self.assertEqual(self._saved_names(app), [want])


class ResumeDialogNameTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def test_resume_dialog_keeps_typed_name(self):
        job = App.__new__(App).create_job(
            stream_url="http://127.0.0.1:9/v.m3u8", capture=fresh_capture(),
            mode="full", start=None, end=None, exact=False, quality="",
            title=PAGE_TITLE, filename_base="My Clip", out_dir="/tmp",
            page_url="https://page.example.invalid/watch", is_master=False)
        dialog = ResumeDialog(job, ResumeInspection(matches=True))
        self.addCleanup(dialog.deleteLater)
        self.assertEqual(dialog.name_edit.text(), "My Clip")
        self.assertEqual(dialog.job_name(), "My Clip")


class ApplyResumeNameTest(unittest.TestCase):
    """The Resume dialog's name is cleaned like a
    typed dialog name (safe_basename): path parts go; since the Windows port
    colons go too."""

    def _apply(self, typed):
        from app.context import RedetectOffer

        work = tempfile.mkdtemp(prefix="sg-apply-name-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        sandbox_paths(self, cache=work, db=Path(work, "t.db"), settings=Path(work, "s.json"))
        app = App()
        job = app.create_job(
            stream_url="http://127.0.0.1:9/v.m3u8", capture=fresh_capture(),
            mode="full", start=None, end=None, exact=False, quality="",
            title=PAGE_TITLE, filename_base="Old", out_dir=work,
            page_url="https://page.example.invalid/watch", is_master=False)
        job.id = 950
        job.state = "needs_link"
        app.engine.register(job)
        offer = RedetectOffer(job=job, capture=fresh_capture(),
                              stream_url="http://127.0.0.1:9/v.m3u8",
                              page_url="", inspection=ResumeInspection(matches=True),
                              key_changed=False)
        app.apply_resume(offer, typed, start_over=False)
        return job

    def test_a_range_name_saved_before_the_dots_stays_the_default(self):
        # a job saved by 0.6.x keeps "Title [00:05:00-00:10:00]"; OK on the
        # Resume dialog cleans its colons, and the name must still count as
        # the default (a fast cut that grows the range renames the file)
        from app.core.naming import default_filename
        job = self._apply(default_filename(PAGE_TITLE, None, None) + " [00:05:00-00:10:00]")
        self.assertTrue(job.name_is_default, job.filename_base)

    def test_a_range_name_survives_and_typed_colons_are_cleaned(self):
        # the default range name uses dots; a colon typed by
        # the user becomes a space, like every character Windows forbids
        job = self._apply("Title [00.05.00-00.10.00]")
        self.assertEqual(job.filename_base, "Title [00.05.00-00.10.00]")
        job = self._apply("Title [00:05:00-00:10:00]")
        self.assertEqual(job.filename_base, "Title [00 05 00-00 10 00]")

    def test_path_parts_are_removed(self):
        job = self._apply("../a/b")
        self.assertEqual(job.filename_base, "a b")


if __name__ == "__main__":
    unittest.main()
