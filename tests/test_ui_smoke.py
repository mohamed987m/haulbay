"""UI smoke tests against the local fixture HLS server (offscreen Qt).

The real DownloadDialog must probe correctly for one and for many
streams: no IndexError/AttributeError, quality list and length filled in,
and each stream keeps its real Capture.
"""

import http.server
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import DialogPatcher, sandbox_paths, sandboxed_xdg
from tests.platform_skips import linux_only  # noqa: E402

_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)

from PySide6.QtCore import Qt

from unittest import mock

from app.platform import autostart
from app.store import settings as cfg
from app.context import App, DetectionRequest, DetectedStream
from app.hls.capture import Capture
from PySide6.QtWidgets import QMessageBox
from app.ipc.server import ExtensionServer
from app.ui import main_window
from app.ui import window_flow, window_selection
from app.ui.dialogs import DownloadDialog
from app.ui.main_window import MainWindow
from app.ui.settings import SettingsDialog
from test_pipeline import HAVE_FFMPEG, SiteHandler, fresh_capture, make_site, wait_qt

MASTER = """#EXTM3U
#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=640x360
v360.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=2400000,RESOLUTION=1280x720
v720.m3u8
"""


def make_master_site(media_site: str) -> str:
    """A master playlist next to two copies of the fixture's media playlist."""
    shutil.copy(os.path.join(media_site, "out.m3u8"),
                os.path.join(media_site, "v360.m3u8"))
    shutil.copy(os.path.join(media_site, "out.m3u8"),
                os.path.join(media_site, "v720.m3u8"))
    with open(os.path.join(media_site, "master.m3u8"), "w") as f:
        f.write(MASTER)
    return media_site


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class DownloadDialogSmokeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.qt = QApplication.instance() or QApplication([])
        cls.work = tempfile.mkdtemp(prefix="sg-ui-")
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

    def _app(self):
        work = tempfile.mkdtemp(prefix="sg-ui-run-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        sandbox_paths(self, cache=work, db=Path(work) / "t.db", settings=Path(work) / "s.json")
        return App()

    def _track(self, dlg):
        """Never drop a dialog while its probe thread is still running."""
        thread = getattr(dlg, "_probe_thread", None)

        def stop():
            deadline = time.time() + 60
            while time.time() < deadline:
                self.qt.processEvents()
                if dlg.probe_finished():
                    return
                time.sleep(0.02)

        self.addCleanup(stop)
        return dlg

    def _wait_probe(self, dlg, timeout=30):
        # the stream combo is only filled once a probe result has arrived
        def done():
            self.qt.processEvents()
            return dlg.stream_combo.count() > 0

        self.assertTrue(wait_qt(self.qt, done, timeout), "probing never finished")
        for _ in range(5):
            self.qt.processEvents()
            time.sleep(0.02)

    def test_single_stream_probes_without_crashing(self):
        dlg = self._track(DownloadDialog(self._app(), "Fixture Video",
                                         [(self.master, fresh_capture())],
                                         position=None))
        self._wait_probe(dlg)
        self.assertEqual(dlg.quality_combo.count(), 2)
        labels = [dlg.quality_combo.itemText(i) for i in range(2)]
        self.assertTrue(any("360p" in t for t in labels), labels)
        self.assertTrue(any("720p" in t for t in labels), labels)
        self.assertNotEqual(dlg.duration_label.text(), "reading the stream...")
        self.assertIn(":", dlg.duration_label.text())
        current = dlg._captures[0]          # the one stream's own Capture
        self.assertIsInstance(current, Capture, "the stream must keep the real Capture")
        self.assertEqual(current.replay(self.master).get("Cookie"), "session=abc")

    def test_two_streams_probe_independently(self):
        streams = [(self.master, fresh_capture()),
                   (self.media, fresh_capture())]
        dlg = self._track(DownloadDialog(self._app(), "Two Streams", streams,
                                         position=None))
        self._wait_probe(dlg)
        self.assertGreaterEqual(dlg.stream_combo.count(), 2)
        # the master (first ok row) is preselected and drives the qualities
        self.assertGreaterEqual(dlg.quality_combo.count(), 2)
        self.assertNotEqual(dlg.duration_label.text(), "reading the stream...")
        # switching to the media playlist row keeps the length filled
        dlg.stream_combo.setCurrentIndex(1)
        self.qt.processEvents()
        self.assertNotEqual(dlg.duration_label.text(), "reading the stream...")

    def test_page_title_is_plain_text(self):
        # a page title must never be interpreted as markup (it mangles the
        # dialog and pushes the title as an image request to an outside host)
        title = "<b>x</b><img src=http://example.invalid/a.png>"
        dlg = self._track(DownloadDialog(self._app(), title,
                                         [(self.master, fresh_capture())],
                                         position=None))
        self.assertEqual(dlg.title_label.text(), title)
        self.assertEqual(dlg.windowTitle(), f"Download - {title}")  # shown literally
        # the window title also goes through the OS un-marked-up
        self.assertEqual(dlg.title_label.textFormat(), Qt.PlainText)


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class SettingsDialogSmokeTest(unittest.TestCase):
    def test_settings_dialog_constructs(self):
        # the real SettingsDialog must build its layout (QDialogButtonBox
        # included) without raising
        from PySide6.QtWidgets import QApplication

        QApplication.instance() or QApplication([])
        work = tempfile.mkdtemp(prefix="sg-ui-set-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        sandbox_paths(self, cache=work, db=Path(work) / "t.db", settings=Path(work) / "s.json")
        app = App()
        dlg = SettingsDialog(app)
        self.addCleanup(dlg.deleteLater)
        # six folder rows; an empty one shows the system folder
        self.assertEqual(len(dlg.category_edits), 6)
        self.assertTrue(all(e.placeholderText() for e in dlg.category_edits.values()))
        self.assertEqual(dlg.conc_combo.currentData(), app.settings.concurrency)
        buttons = [b for b in dlg.findChildren(object)
                   if b.__class__.__name__ == "QDialogButtonBox"]
        self.assertTrue(buttons, "the settings dialog has no button box")

    @linux_only("the XDG .desktop autostart entry (the Windows Run value is refused in a sandbox)")
    def test_settings_dialog_saves_the_startup_switches(self):
        from PySide6.QtWidgets import QApplication

        QApplication.instance() or QApplication([])
        work = tempfile.mkdtemp(prefix="sg-ui-startup-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        sandbox_paths(self, cache=work, db=Path(work) / "t.db", settings=Path(work) / "s.json")
        app = App()
        dlg = SettingsDialog(app)
        self.addCleanup(dlg.deleteLater)
        dlg.autostart_check.setChecked(True)
        dlg.on_demand_check.setChecked(False)
        dlg.accept_with_current()
        self.assertTrue(autostart.is_enabled())
        self.assertTrue(app.settings.autostart_login)
        self.assertFalse(app.settings.autostart_on_demand)
        self.assertIn("X-Haulbay-Autostart=true", autostart.entry_path().read_text())
        dlg2 = SettingsDialog(app)
        self.addCleanup(dlg2.deleteLater)
        self.assertTrue(dlg2.autostart_check.isChecked())
        self.assertFalse(dlg2.on_demand_check.isChecked())

    def test_settings_dialog_saves_the_retries(self):
        # "Retries before giving up", 0-10, default 3
        from PySide6.QtWidgets import QApplication

        QApplication.instance() or QApplication([])
        work = tempfile.mkdtemp(prefix="sg-ui-retries-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        sandbox_paths(self, cache=work, db=Path(work) / "t.db", settings=Path(work) / "s.json")
        app = App()
        dlg = SettingsDialog(app)
        self.addCleanup(dlg.deleteLater)
        self.assertEqual((dlg.retries_spin.value(), dlg.retries_spin.minimum(),
                          dlg.retries_spin.maximum()), (3, 0, 10))
        dlg.retries_spin.setValue(5)
        dlg.accept_with_current()
        self.assertEqual(app.settings.retries, 5)


    def test_settings_dialog_saves_the_speed_limits(self):
        # "Speed limit, all downloads" and "..., each download", Off by default
        from PySide6.QtWidgets import QApplication

        QApplication.instance() or QApplication([])
        work = tempfile.mkdtemp(prefix="sg-ui-limits-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        sandbox_paths(self, cache=work, db=Path(work) / "t.db", settings=Path(work) / "s.json")
        app = App()
        dlg = SettingsDialog(app)
        self.addCleanup(dlg.deleteLater)
        for spin in (dlg.limit_all_spin, dlg.limit_each_spin):
            self.assertEqual(spin.value(), 0)
            self.assertEqual(spin.text(), "Off")
        dlg.limit_all_spin.setValue(4096)
        dlg.limit_each_spin.setValue(1024)
        dlg.accept_with_current()
        self.assertEqual((app.settings.limit_all_kib, app.settings.limit_each_kib), (4096, 1024))

    def test_settings_dialog_convert_to_mp4_is_on_and_names_the_chip(self):
        # the chip beside the Exact cut; "Convert
        # to MP4" is ON by default again (it was off, 0.6.5 D4)
        from PySide6.QtWidgets import QApplication

        QApplication.instance() or QApplication([])
        work = tempfile.mkdtemp(prefix="sg-ui-mp4-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        sandbox_paths(self, cache=work, db=Path(work) / "t.db", settings=Path(work) / "s.json")
        app = App()
        dlg = SettingsDialog(app)
        self.addCleanup(dlg.deleteLater)
        self.assertTrue(dlg.convert_check.isChecked())
        self.assertIn("graphics chip", dlg.chip_label.text().lower())
        dlg.convert_check.setChecked(False)
        dlg.accept_with_current()
        self.assertFalse(app.settings.convert_mp4)

@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class MainWindowSmokeTest(unittest.TestCase):
    def test_main_window_constructs(self):
        from PySide6.QtWidgets import QApplication, QSystemTrayIcon

        qt = QApplication.instance() or QApplication([])
        work = tempfile.mkdtemp(prefix="sg-ui-win-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        sandbox_paths(self, cache=work, db=Path(work) / "t.db", settings=Path(work) / "s.json")

        from app.ipc.server import ExtensionServer
        from app.ui.main_window import MainWindow

        app = App()
        sock = Path(work) / "s.sock"
        server = ExtensionServer(app, path=sock)
        server.start()
        window = MainWindow(app, server)
        self.addCleanup(window.hide)
        self.addCleanup(server.stop)
        window.show()
        qt.processEvents()

        self.assertEqual(window.table.model().rowCount(), 0)
        # the row buttons' column was dropped
        model = window.table.model()
        self.assertEqual(model.columnCount(), 10)
        self.assertEqual(model.headerData(0, Qt.Horizontal), "Name")
        self.assertEqual(model.headerData(1, Qt.Horizontal), "Size")
        self.assertEqual(model.headerData(5, Qt.Horizontal), "Status")
        self.assertEqual(model.headerData(6, Qt.Horizontal), "Queue")
        self.assertEqual(model.headerData(9, Qt.Horizontal), "Added")
        # one list, no tabs
        from PySide6.QtWidgets import QTabWidget
        self.assertEqual(window.findChildren(QTabWidget), [])
        # tray is optional on headless machines (FR-011 fallback is close-to-exit)
        tray = QSystemTrayIcon.isSystemTrayAvailable()
        if tray:
            self.assertTrue(window.tray.isVisible())

    def test_a_tray_message_carries_the_app_icon(self):
        # a 0.8.0 test: with no icon given, Qt's Linux tray shows its
        # blue "information" icon in place of Haulbay's while a message is up
        from PySide6.QtGui import QIcon
        from PySide6.QtWidgets import QApplication, QSystemTrayIcon

        QApplication.instance() or QApplication([])
        work = tempfile.mkdtemp(prefix="sg-ui-traymsg-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        sandbox_paths(self, cache=work, db=Path(work) / "t.db", settings=Path(work) / "s.json")

        from app.ipc.server import ExtensionServer
        from app.ui.main_window import MainWindow

        app = App()
        server = ExtensionServer(app, path=Path(work) / "s.sock")
        server.start()
        self.addCleanup(server.stop)
        window = MainWindow(app, server)
        self.addCleanup(window.hide)
        with mock.patch.object(QSystemTrayIcon, "isSystemTrayAvailable", return_value=True), \
                mock.patch.object(window.tray, "isVisible", return_value=True), \
                mock.patch.object(window.tray, "showMessage") as show:
            window.tray_show_message("Still running", "Haulbay stays in the tray.")
        icons = [a for a in show.call_args.args if isinstance(a, QIcon)]
        self.assertEqual(len(icons), 1, show.call_args)
        self.assertFalse(icons[0].isNull())


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class DialogCancelDuringProbeTest(unittest.TestCase):
    """Destroying the dialog while the probe thread runs must not
    abort the process ("QThread: Destroyed while thread is still running").

    The abort fires when the QThread is destroyed, so the check is a
    subprocess: it must exit 0, not 134 (SIGABRT).
    """

    REPRO_TMPL = """
import sys, socket
sys.path.insert(0, {root})
sys.path.insert(0, {tests})
from pathlib import Path
import tempfile
from test_ui_smoke import fresh_capture
from unittest import mock

from app.platform import autostart
from app.store import settings as cfg
from app.context import App, DetectionRequest, DetectedStream
from app.ui.dialogs import DownloadDialog
from PySide6.QtWidgets import QApplication
import shiboken6
qt = QApplication.instance() or QApplication([])
work = tempfile.mkdtemp(prefix="sg-cancel-")
# the child inherits the module's sandboxed XDG_* environment
app = App()
l = socket.socket(); l.bind(("127.0.0.1", 0)); l.listen(4)
port = l.getsockname()[1]
dlg = DownloadDialog(app, "BH",
                     [(f"http://127.0.0.1:{port}/out.m3u8", fresh_capture())], None)
assert not dlg.probe_finished(), "the probe thread should be running"
dlg.reject()
shiboken6.delete(dlg)
print("dialog destroyed while the probe thread runs")
"""

    def test_reject_while_probing_survives(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        tests = os.path.join(root, "tests")
        repro = self.REPRO_TMPL.replace("{root}", repr(root)).replace("{tests}", repr(tests))
        env = dict(os.environ)
        env["QT_QPA_PLATFORM"] = "offscreen"
        p = subprocess.run([sys.executable, "-c", repro],
                           capture_output=True, text=True, timeout=300,
                           env=env, cwd=root)
        self.assertEqual(p.returncode, 0,
                         f"the process aborted (rc={p.returncode}):\n"
                         f"{p.stderr[-1500:]}")
        self.assertIn("dialog destroyed while the probe thread runs", p.stdout)


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class SilentFailureGuardTest(unittest.TestCase):
    """An exception inside a Qt slot must reach the user as a
    message box, never fail silently."""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.qt = QApplication.instance() or QApplication([])

    def _window(self):
        work = tempfile.mkdtemp(prefix="sg-ui-guard-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        sandbox_paths(self, cache=work, db=Path(work) / "t.db", settings=Path(work) / "s.json")
        app = App()
        sock = Path(work) / "s.sock"
        server = ExtensionServer(app, path=sock)
        server.start()
        window = MainWindow(app, server)
        self.addCleanup(window.hide)
        self.addCleanup(server.stop)
        return app, window, work

    def test_exception_in_submit_is_reported(self):
        app, window, work = self._window()
        req = DetectionRequest(title="T", page_url="https://page.test/x")
        good = {"mode": "full", "start": None, "end": None, "exact": False,
                "quality": "", "filename": "T", "out_dir": os.path.join(work, "out"),
                "stream_url": "https://cdn.test/x.m3u8",
                "quality_uri": "https://cdn.test/x.m3u8"}
        patch = DialogPatcher(main_window, window_flow, window_selection, kinds=("critical", "warning"))
        shown = patch.shown
        with patch:
            # no capture matches -> the slot raises -> must not be silent
            window.submit_detection(req, good, [])
        self.assertTrue(shown, "no message box was shown on a silent failure")
        title, text = shown[0]
        self.assertIn("captured headers", text)

    def test_exception_in_submit_is_reported_when_create_job_raises(self):
        app, window, work = self._window()
        req = DetectionRequest(title="T", page_url="https://page.test/x")
        good = {"mode": "full", "start": None, "end": None, "exact": False,
                "quality": "", "filename": "T", "out_dir": work,
                "stream_url": "https://cdn.test/x.m3u8",
                "quality_uri": ""}
        from app.hls.capture import Capture

        streams = [("https://cdn.test/x.m3u8", Capture(headers={"Cookie": "a=1"},
                                                       user_agent="UA"))]
        patch = DialogPatcher(main_window, window_flow, window_selection, kinds=("critical", "warning"))
        shown = patch.shown
        with patch, mock.patch.object(app, "create_job",
                                      side_effect=RuntimeError("kaboom")):
            window.submit_detection(req, good, streams)
        self.assertTrue(shown, "an exception inside _submit was silent")
        title, text = shown[0]
        self.assertIn("kaboom", text)

    def test_exception_in_detect_slot_is_reported(self):
        app, window, work = self._window()
        from app.context import DetectedStream as _DS

        bad_stream = _DS(playlist_url="https://cdn.test/a.m3u8",
                         capture={"headers": {}})
        req = DetectionRequest(title="T", page_url="u")
        req.streams = [bad_stream]
        patch = DialogPatcher(main_window, window_flow, window_selection, kinds=("critical", "warning"))
        shown = patch.shown
        with patch, mock.patch.object(app, "capture_from",
                                      side_effect=RuntimeError("boom")):
            window._on_detect_request(req)
        self.assertTrue(shown, "no message box was shown for a broken stream")
        title, text = shown[0]
        self.assertIn("boom", text)

@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class CloseDuringProbeIsFastTest(unittest.TestCase):
    """Closing the dialog while it probes must not freeze the
    window for the whole network timeout - it must return within 2 seconds and
    the process must survive."""

    REPRO = """
import sys, time, socket
sys.path.insert(0, {root})
sys.path.insert(0, {tests})
from pathlib import Path
import tempfile
from test_ui_smoke import fresh_capture
from app.platform import autostart
from app.store import settings as cfg
from app.context import App
from app.ui.dialogs import DownloadDialog
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QTimer

qt = QApplication.instance() or QApplication([])
work = tempfile.mkdtemp(prefix="sg-fastclose-")
# the child inherits the module's sandboxed XDG_* environment
app = App()
l = socket.socket(); l.bind(("127.0.0.1", 0)); l.listen(4)
port = l.getsockname()[1]
dlg = DownloadDialog(app, "BH", [(f"http://127.0.0.1:{port}/out.m3u8", fresh_capture())], None)
assert not dlg.probe_finished()
t0 = time.monotonic()
QTimer.singleShot(0, dlg.close)          # close while it still probes
dlg.exec()
elapsed = time.monotonic() - t0

# production path: the app joins still-running probe threads on shutdown
from app.ui.dialogs import join_live_probes
join_live_probes()
qt.processEvents()

print("ELAPSED=%.3f" % elapsed)
sys.exit(0 if elapsed < 2.0 else 4)
"""

    def test_close_during_probe_returns_fast(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        tests = os.path.join(root, "tests")
        repro = self.REPRO.replace("{root}", repr(root)).replace("{tests}", repr(tests))
        env = dict(os.environ)
        env["QT_QPA_PLATFORM"] = "offscreen"
        p = subprocess.run([sys.executable, "-c", repro], capture_output=True,
                           text=True, timeout=120, env=env, cwd=root)
        elapsed = None
        for line in p.stdout.splitlines():
            if line.startswith("ELAPSED="):
                elapsed = float(line.split("=")[1])
        self.assertIsNotNone(elapsed, p.stdout + p.stderr[-1500:])
        self.assertLess(elapsed, 2.0,
                        f"closing the probing dialog took {elapsed:.2f}s")


if __name__ == "__main__":
    unittest.main()
