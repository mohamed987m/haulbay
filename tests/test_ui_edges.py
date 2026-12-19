"""UI edges: the dialog with 0, 1 and 20 streams, a failing stream, a
huge title, Settings with invalid values, History with 1,000 rows, and
closing the main window while a job runs - plain behavior everywhere, never
a crash or a hang.
"""

import http.server
import json
import os
import shutil
import socket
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

from app.store import settings as cfg
from app.platform import paths
from app.context import App, DetectionRequest, DetectedStream
from app.ipc.server import ExtensionServer
from app.ui import main_window as mw
from app.ui.main_window import MainWindow
from test_pipeline import HAVE_FFMPEG, SiteHandler, fresh_capture, make_site, wait_for
from test_ui_smoke import MASTER, make_master_site


def patched_boxes(module):
    shown = []

    def fake(kind):
        def show(parent, title, text, *a, **k):
            shown.append((kind, title, text))
            return 0
        return show

    patch = mock.patch.object(
        module, "QMessageBox",
        critical=fake("critical"), warning=fake("warning"),
        information=fake("information"))
    return shown, patch


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class DialogEdgeCasesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.qt = QApplication.instance() or QApplication([])
        cls.work = tempfile.mkdtemp(prefix="sg-edges-")
        cls.site = make_master_site(make_site(cls.work, seconds=12)[0])
        handler = type("H", (SiteHandler,), {"site_dir": cls.site})
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.master = f"{cls.base}/master.m3u8"
        cls.media = f"{cls.base}/out.m3u8"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        shutil.rmtree(cls.work, ignore_errors=True)

    def _window(self):
        work = tempfile.mkdtemp(prefix="sg-edge-run-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        sandbox_paths(self, cache=work, db=Path(work) / "t.db", settings=Path(work) / "s.json")
        app = App()
        sock = Path(work) / "s.sock"
        server = ExtensionServer(app, path=sock)
        server.start()
        window = MainWindow(app, server)
        window.show()
        self.addCleanup(window.hide)
        self.addCleanup(server.stop)
        return app, window, work

    def _req(self, urls, title="Edge"):
        req = DetectionRequest(title=title, page_url="https://page.test/x",
                               position=None, video_duration=12.0)
        req.streams = [DetectedStream(
            playlist_url=u,
            capture={"headers": {"Referer": "https://page.test/x",
                                 "Cookie": "session=abc", "User-Agent": "FF"},
                     "userAgent": "FF", "capturedAt": time.time()})
            for u in urls]
        return req

    def test_zero_streams_warns_without_crashing(self):
        _app, window, _work = self._window()
        shown, patch = patched_boxes(mw)
        with patch:
            window._open_detect_dialog(self._req([]))
        self.assertTrue(any("No stream" in t for _k, t, _x in shown),
                        f"no warning was shown: {shown}")

    def test_a_detected_stream_window_blocks_nothing_and_a_repeat_raises_it(self):
        # no nested event loop, no modality, one window
        # per stream; Download in it starts the job
        from PySide6.QtWidgets import QApplication
        from app.ui.dialogs import DownloadDialog

        app, window, _work = self._window()
        built = []

        class Counted(DownloadDialog):
            def __init__(self, *a, **k):
                super().__init__(*a, **k)
                built.append(self)

        with mock.patch.object(mw, "DownloadDialog", Counted):
            app.signals.detect_requested.emit(self._req([self.media]))
            app.signals.detect_requested.emit(self._req([self.media]))
        self.assertEqual(len(built), 1, "a repeat must raise the open window")
        self.assertEqual(window.open_window_count(), 1)
        self.assertIsNone(QApplication.activeModalWidget())
        dlg = built[0]
        self.assertTrue(wait_for(lambda: (self.qt.processEvents(), dlg.probe_finished()
                                          and dlg.stream_combo.count() > 0)[1], 30))
        dlg.accept_with_current()
        self.assertTrue(wait_for(lambda: (self.qt.processEvents(), bool(app.engine.jobs()))[1], 10))
        self.assertEqual(window.open_window_count(), 0)

    def test_add_to_queue_is_always_beside_download_and_adds_it_paused(self):
        # "Add to queue" beside Download:
        # the video's Download window, on its form, with no queue running
        from app.core import states
        from app.core.queues import MAIN
        from app.ui.dialogs import DownloadDialog

        app, window, _work = self._window()
        built = []

        class Counted(DownloadDialog):
            def __init__(self, *a, **k):
                super().__init__(*a, **k)
                built.append(self)

        with mock.patch.object(mw, "DownloadDialog", Counted):
            app.signals.detect_requested.emit(self._req([self.media], title="Stopped"))
        dialog, = built
        self.assertTrue(wait_for(lambda: (self.qt.processEvents(), dialog.probe_finished()
                                          and dialog.stream_combo.count() > 0)[1], 30))
        self.assertTrue(dialog.queue_button.isVisible(), "no queue runs: still there")
        dialog.queue_button.click()
        self.assertTrue(wait_for(lambda: (self.qt.processEvents(), bool(app.engine.jobs()))[1], 10))
        job = app.engine.jobs()[0]
        app.queues.settle()
        self.assertEqual((job.state, job.by_hand, job.queue_id), (states.PAUSED, False, MAIN))
        self.assertFalse(app.engine.runner_alive(job.id), "added paused")

    def test_twenty_streams_probe_without_crashing(self):
        from app.ui.dialogs import DownloadDialog

        app, _window, _work = self._window()
        urls = [f"{self.base}/v{i}.m3u8" for i in range(20)]
        # all point at real content: copy the fixture playlist under 20 names
        import shutil as _sh

        for i in range(20):
            _sh.copy(os.path.join(self.site, "out.m3u8"),
                     os.path.join(self.site, f"v{i}.m3u8"))
        streams = [(u, fresh_capture()) for u in urls]
        dlg = DownloadDialog(app, "Twenty", streams, None)
        try:
            end = time.time() + 120
            while time.time() < end:
                self.qt.processEvents()
                if dlg.stream_combo.count() >= 20:
                    break
                time.sleep(0.02)
            self.assertEqual(dlg.stream_combo.count(), 20)
        finally:
            dlg.close()
            end = time.time() + 60
            while time.time() < end:
                self.qt.processEvents()
                if dlg.probe_finished():
                    break
                time.sleep(0.02)

    def test_failing_stream_disables_download(self):
        from app.ui.dialogs import DownloadDialog

        app, _window, _work = self._window()
        bad = f"{self.base}/expired/token.m3u8"
        dlg = DownloadDialog(app, "Broken", [(bad, fresh_capture())], None)
        try:
            from test_pipeline import wait_qt

            self.assertTrue(wait_qt(
                self.qt,
                lambda: (self.qt.processEvents(),
                         dlg.stream_combo.count() > 0)[1], 60),
                "probing never finished")
            for _ in range(4):
                self.qt.processEvents()
                time.sleep(0.02)
            ok_button = dlg._buttons.button(
                dlg._buttons.__class__.Ok)
            self.assertFalse(ok_button.isEnabled(),
                             "Download must stay disabled for a failed probe")
        finally:
            dlg.close()
            end = time.time() + 60
            while time.time() < end:
                self.qt.processEvents()
                if dlg.probe_finished():
                    break
                time.sleep(0.02)

    def test_huge_title_stays_plain_text(self):
        from app.ui.dialogs import DownloadDialog

        app, _window, _work = self._window()
        title = ("<b>" + "A" * 20000 + "</b><img src=http://example.invalid/x> "
                 + "فيديو 🎬 " * 500)
        dlg = DownloadDialog(app, title, [(self.master, fresh_capture())], None)
        try:
            self.assertEqual(dlg.title_label.text(), title)
            self.assertEqual(dlg.windowTitle(), f"Download - {title}")
        finally:
            dlg.close()
            end = time.time() + 60
            while time.time() < end:
                self.qt.processEvents()
                if dlg.probe_finished():
                    break
                time.sleep(0.02)


class SettingsValidationTest(unittest.TestCase):
    def _settings_file(self, payload: str):
        work = tempfile.mkdtemp(prefix="sg-setval-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        sandbox_paths(self, cache=work, db=Path(work) / "t.db", settings=Path(work) / "s.json")
        Path(work, "s.json").write_text(payload)
        return work

    def test_garbage_file_gives_defaults(self):
        self._settings_file("{not json")
        s = cfg.Settings.load()
        self.assertEqual(s.concurrency, cfg.DEFAULT_CONCURRENCY)
        self.assertTrue(s.folder_for("Video"))       # a folder per category

    def test_out_of_range_concurrency_resets(self):
        self._settings_file('{"concurrency": 99}')
        self.assertEqual(cfg.Settings.load().concurrency,
                         cfg.DEFAULT_CONCURRENCY)

    def test_negative_keep_is_clamped_on_use(self):
        self._settings_file('{"keep_success": -5}')
        s = cfg.Settings.load()
        from app.store.history import History

        history = History(Path(paths.db_path()))
        history.prune_success(s.keep_success)  # must not raise or wipe wrongly


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class HistoryScaleTest(unittest.TestCase):
    def test_thousand_rows_refresh(self):
        work = tempfile.mkdtemp(prefix="sg-hist1k-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        sandbox_paths(self, cache=work, db=Path(work) / "t.db", settings=Path(work) / "s.json")
        from PySide6.QtWidgets import QApplication

        qt = QApplication.instance() or QApplication([])
        app = App()
        sock = Path(work) / "s.sock"
        server = ExtensionServer(app, path=sock)
        server.start()
        window = MainWindow(app, server)
        self.addCleanup(window.hide)
        self.addCleanup(server.stop)
        for i in range(1000):
            app.history.insert(50000 + i, dict(
                title=f"Video {i}", page_url="https://page.test/x",
                stream_url="https://cdn.test/a.m3u8", quality="720p",
                mode="full", start=None, end=None, exact=False,
                state="done", path="", size=1024, tmp_dir="",
                segments_total=4, segments_done=4, error=None, keep=0))
        t0 = time.time()
        app.settings.keep_success = 2000  # show all 1000, not the usual 150
        window.refresh()
        qt.processEvents()
        elapsed = time.time() - t0
        self.assertEqual(window.table.model().rowCount(), 1000)   # one list
        self.assertLess(elapsed, 30, f"1000 rows took {elapsed:.1f}s to show")


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class CloseWhileRunningTest(unittest.TestCase):
    def test_closing_the_window_while_a_job_runs(self):
        work = tempfile.mkdtemp(prefix="sg-closejob-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        sandbox_paths(self, cache=work, db=Path(work) / "t.db", settings=Path(work) / "s.json")
        from PySide6.QtWidgets import QApplication

        qt = QApplication.instance() or QApplication([])
        site, _dur = make_site(work, seconds=30)
        handler = type("H", (SiteHandler,), {"site_dir": site})
        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.shutdown)
        os.environ["SG_TEST_DELAY"] = "0.5"
        self.addCleanup(lambda: os.environ.pop("SG_TEST_DELAY", None))
        app = App()
        sock = Path(work) / "s.sock"
        server = ExtensionServer(app, path=sock)
        server.start()
        window = MainWindow(app, server)
        window.show()
        qt.processEvents()
        job = App.__new__(App).create_job(
            stream_url=base + "/out.m3u8", capture=fresh_capture(),
            mode="full", start=None, end=None, exact=False, quality="",
            title="Closing", filename_base="Closing",
            out_dir=os.path.join(work, "out"),
            page_url="https://page.test/x", is_master=False)
        os.makedirs(os.path.join(work, "out"), exist_ok=True)
        app.engine.submit(job)
        self.assertTrue(wait_for(lambda: job.state == "downloading", 60))
        window.close()  # must not crash, hang or raise with a job running
        qt.processEvents()
        time.sleep(0.5)
        qt.processEvents()


if __name__ == "__main__":
    unittest.main()
