"""The line written when the window makes a stream
job says where its title came from and how its name was made (shape,
length, typed or proposed, cleaned or cut), never the title or name."""

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication  # noqa: E402

from helpers import sandbox_paths, sandboxed_xdg, stop_runners  # noqa: E402
from app.context import App, DetectedStream, DetectionRequest  # noqa: E402
from app.core.naming import default_filename  # noqa: E402
from app.hls.capture import Capture  # noqa: E402
from app.support.report import scrub_report  # noqa: E402

PAGE = "https://page.example.invalid/watch?v=secret-token"
URL = "http://127.0.0.1:1/master.m3u8"
_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


class JobLineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="hb-diag-")
        self.addCleanup(shutil.rmtree, self.work, True)
        sandbox_paths(self, cache=self.work, db=Path(self.work) / "h.db",
                      settings=Path(self.work) / "s.json")
        self.app = App()
        self.addCleanup(self.app.history.close)
        from app.ipc.server import ExtensionServer
        from app.ui.main_window import MainWindow

        self.server = ExtensionServer(self.app, path=Path(self.work) / "s.sock")
        self.window = MainWindow(self.app, self.server)
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(self.window.hide)
        self.app.engine.set_test_hooks(on_start=lambda j: None)
        self.addCleanup(stop_runners, self.app.engine)

    def line(self, title, filename=None, req=None):
        req = req or DetectionRequest(tab_id=1, title=title, page_url=PAGE,
                                      streams=[DetectedStream(playlist_url=URL, capture={})])
        data = {"stream_url": URL, "quality_uri": "", "quality": "", "mode": "full",
                "start": None, "end": None, "exact": False, "out_dir": self.work,
                "filename": filename if filename is not None else default_filename(title, None, None),
                "duration": 600.0}
        cap = Capture(headers={"Referer": PAGE}, origin_host="127.0.0.1")
        with self.assertLogs("app.diag", "INFO") as logs:
            self.window.submit_detection(req, data, [(URL, cap)])
        lines = [r.getMessage() for r in logs.records if "kind=hls" in r.getMessage()]
        self.assertEqual(len(lines), 1, logs.output)
        job = max(self.app.engine.jobs(), key=lambda j: j.id)
        self.assertTrue(lines[0].startswith(
            f"diag job {job.id}: kind=hls from request {req.request_id} "), lines[0])
        line = lines[0].split(f"{req.request_id} ", 1)[1]
        for secret in (title, filename or "", "page.example", "secret-token", "127.0.0.1"):
            if secret.strip():
                self.assertNotIn(secret, lines[0])
        self.assertEqual(scrub_report(lines[0], home="/home" + "/fakeuser", user="fakeuser",
                                      computer="fakebox"), lines[0])
        return line

    def test_the_proposed_name(self):
        self.assertEqual(self.line("My Holiday Film"),
                         "path=stream title shape=words len=15 name from=default "
                         "shape=words len=15 cleaned=no cut=no")

    def test_a_typed_name(self):
        self.assertEqual(self.line("My Holiday Film", filename="k8Fh2LxQ3z"),
                         "path=stream title shape=words len=15 name from=typed "
                         "shape=token len=10 cleaned=no cut=no")

    def test_a_token_title(self):
        self.assertEqual(self.line("aZk3pQw9Lm"),
                         "path=stream title shape=token len=10 name from=default "
                         "shape=token len=10 cleaned=no cut=no")

    def test_windows_characters_are_cleaned(self):
        self.assertEqual(self.line("Part 1/3: the end"),
                         "path=stream title shape=words len=17 name from=default "
                         "shape=words len=16 cleaned=yes cut=no")

    def test_a_long_title_is_cut(self):
        self.assertEqual(self.line("A very long title " * 10),
                         "path=stream title shape=words len=179 name from=default "
                         "shape=words len=119 cleaned=no cut=yes")

    def test_the_windows_pick_is_written_under_the_request(self):
        # the Download window's facts (fixed words) under the request id
        req = DetectionRequest(tab_id=1, title="T", page_url=PAGE,
                               streams=[DetectedStream(playlist_url=URL, capture={})])
        data = {"stream_url": URL, "quality_uri": "", "quality": "", "mode": "full",
                "start": None, "end": None, "exact": False, "out_dir": self.work,
                "filename": "T", "duration": 600.0,
                "pick": "picked s1 rule=first-ok gap=none player=unknown durations s1=600.0 "
                        "mode=full"}
        cap = Capture(headers={"Referer": PAGE}, origin_host="127.0.0.1")
        with self.assertLogs("app.diag", "INFO") as logs:
            self.window.submit_detection(req, data, [(URL, cap)])
        self.assertIn(f"diag request {req.request_id}: " + data["pick"],
                      [r.getMessage() for r in logs.records])

    def test_a_page_the_app_read_is_marked(self):
        # the page reader path, its title the address when the page had none
        from app.ui import main_window as mw
        got = []

        class Dialog:
            def __init__(self, *a, **k):
                self.result_data = None
                self.accept_with_current = None

        with mock.patch.object(mw, "DownloadDialog", Dialog), \
                mock.patch.object(mw, "add_queue_button"), \
                mock.patch.object(self.window, "_open_window",
                                  side_effect=lambda dlg, key, done: done(True)), \
                mock.patch.object(self.window, "_submit",
                                  side_effect=lambda req, data, pairs: got.append(req)):
            self.window.page_bridge().result.emit({"url": PAGE, "streams": [URL], "title": ""})
        self.assertEqual(len(got), 1)
        self.assertEqual(self.line(PAGE, req=got[0]).split(" name ")[0],
                         f"path=page-read title shape=address len={len(PAGE)}")

    def test_a_page_read_line_carries_the_request_id(self):
        # the page read's facts under the id the job line names later
        import time
        from app import file_jobs
        from app.ui import main_window as mw
        got = []

        class Dialog:
            def __init__(self, *a, **k):
                self.result_data = None
                self.accept_with_current = None

        read = {"url": PAGE, "streams": [URL], "error": "", "title": "Secret Show",
                "diag": "fetch status=200 html_title=words len=11 reader_title=not-run used=html"}
        with self.assertLogs("app.diag", "INFO") as logs, \
                mock.patch.object(file_jobs, "look_at", return_value=None), \
                mock.patch.object(self.app, "find_page_streams", return_value=read), \
                mock.patch.object(mw, "DownloadDialog", Dialog), \
                mock.patch.object(mw, "add_queue_button"), \
                mock.patch.object(self.window, "_open_window",
                                  side_effect=lambda dlg, key, done: done(True)), \
                mock.patch.object(self.window, "_submit",
                                  side_effect=lambda req, data, pairs: got.append(req)):
            self.window.add_link(PAGE)
            end = time.time() + 10
            while not got and time.time() < end:
                self.qt.processEvents()
        self.assertEqual(len(got), 1)
        self.assertIn(f"diag request {got[0].request_id}: page read fetch status=200 "
                      "html_title=words len=11 reader_title=not-run used=html",
                      [r.getMessage() for r in logs.records])

    def test_a_failing_line_never_touches_the_download(self):
        # review: a log line must never fail or misreport a started download
        from app.files import names
        from app.ui import main_window as mw
        req = DetectionRequest(tab_id=1, title="T", page_url=PAGE,
                               streams=[DetectedStream(playlist_url=URL, capture={})])
        data = {"stream_url": URL, "quality_uri": "", "quality": "", "mode": "full",
                "start": None, "end": None, "exact": False, "out_dir": self.work,
                "filename": "T", "duration": 600.0}
        cap = Capture(headers={"Referer": PAGE}, origin_host="127.0.0.1")
        errors = []
        with mock.patch.object(names, "shape", side_effect=RuntimeError("boom")), \
                mock.patch.object(mw.QMessageBox, "critical",
                                  side_effect=lambda *a, **k: errors.append(a[2])):
            self.window.submit_detection(req, data, [(URL, cap)])
        self.assertEqual(errors, [])
        self.assertEqual(len(self.app.engine.jobs()), 1)


if __name__ == "__main__":
    unittest.main()
