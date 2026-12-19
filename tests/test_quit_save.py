"""A save in progress (join, trim, convert)
is lost when Haulbay quits, so the user's own Quit asks first: "Quit
anyway (the save is lost)" or "Wait". A stop by the system or another
program (the stop signal, the session's end) is never asked: it stays as
before. Real MainWindow, a job held in its save by a live stand-in runner."""

import os
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from app.context import App  # noqa: E402
from app.core import states  # noqa: E402
from app.hls.capture import Capture  # noqa: E402
from app.ipc.server import ExtensionServer  # noqa: E402
from app.ui.main_window import MainWindow  # noqa: E402
from helpers import sandbox_paths, sandboxed_xdg  # noqa: E402

QUIT_ANYWAY = "Quit anyway (the save is lost)"


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


class QuitDuringSaveTest(unittest.TestCase):
    def setUp(self):
        self.qt = QApplication.instance() or QApplication([])
        self.work = tempfile.mkdtemp(prefix="hb-quitsave-")
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))
        sandbox_paths(self, cache=self.work, db=Path(self.work, "t.db"),
                      settings=Path(self.work, "s.json"))
        self.app = App()
        self.app.settings.close_to_tray = False
        self.quits = []
        patcher = mock.patch("app.ui.main_window.QApplication.quit",
                             side_effect=lambda: self.quits.append(1))
        patcher.start()
        self.addCleanup(patcher.stop)
        server = ExtensionServer(self.app, path=Path(self.work, "s.sock"))
        server.start()
        self.addCleanup(server.stop)
        self.window = MainWindow(self.app, server)
        self.addCleanup(self.window.deleteLater)
        self.asked = []

    def job(self, state):
        job = self.app.create_job(
            stream_url="http://127.0.0.1:1/v.m3u8",
            capture=Capture(headers={"Referer": "https://page.test/x"},
                            user_agent="FF", origin_host="127.0.0.1"),
            mode="full", start=None, end=None, exact=False, quality="720p",
            title="Saving", filename_base="saving", out_dir=self.work,
            page_url="https://page.test/x", is_master=False)
        job.id, job.state = 900, state
        stop = threading.Event()
        runner = threading.Thread(target=stop.wait, daemon=True)
        runner.start()
        self.addCleanup(stop.set)
        self.app.engine.register(job, runner)
        self.app.history.insert(job.id, self.app.engine.history_row(job))
        return job

    def answer(self, label):
        """Press `label` in the box once it shows (a real QMessageBox)."""
        def press():
            box = QApplication.activeModalWidget()
            if not isinstance(box, QMessageBox):
                QTimer.singleShot(20, press)
                return
            self.asked.append(box.text())
            for button in box.buttons():
                if button.text() == label:
                    button.click()
                    return
        QTimer.singleShot(20, press)

    def tray_quit(self):
        quit_action = next(a for a in self.window.tray.contextMenu().actions()
                           if a.text() == "Quit")
        quit_action.trigger()
        self.qt.processEvents()

    def test_wait_keeps_haulbay_and_the_save_running(self):
        job = self.job(states.MERGING)
        self.answer("Wait")
        self.tray_quit()
        self.assertEqual(self.asked, ["1 download is still being saved."])
        self.assertEqual(self.quits, [])
        self.assertEqual(job.state, states.MERGING)
        self.assertFalse(job.cancel_flag.is_set())

    def test_quit_anyway_quits_as_before(self):
        job = self.job(states.MERGING)
        self.answer(QUIT_ANYWAY)
        self.tray_quit()
        self.assertEqual(len(self.asked), 1)
        self.assertEqual(self.quits, [1])
        self.assertEqual(job.state, states.CANCELLED)

    def test_closing_the_window_without_a_tray_asks_too(self):
        self.job(states.MERGING)
        self.window.show()
        self.answer("Wait")
        self.window.close()
        self.qt.processEvents()
        self.assertEqual(len(self.asked), 1)
        self.assertEqual(self.quits, [])
        self.assertTrue(self.window.isVisible())

    def test_no_save_running_quits_without_asking(self):
        self.job(states.DOWNLOADING)
        self.tray_quit()
        self.assertEqual(self.asked, [])
        self.assertEqual(self.quits, [1])

    def test_a_convert_to_mp4_pressed_on_a_saved_row_asks_too(self):
        job = self.job(states.DONE)
        job.path = os.path.join(self.work, "clip.mkv")
        Path(job.path).write_bytes(b"\x00" * 188)
        release = threading.Event()
        self.addCleanup(release.set)
        held = mock.patch("app.ui.window_convert.convert_later.convert_saved",
                          side_effect=lambda *a, **k: (release.wait(30), job.path)[1])
        held.start()                # the convert's thread reads it any time
        self.addCleanup(held.stop)
        self.assertTrue(self.window.perform("convert", job.id, False))
        self.answer("Wait")
        self.tray_quit()
        self.assertEqual(self.asked, ["1 download is still being saved."])
        self.assertEqual(self.quits, [])

    def test_a_quit_already_under_way_is_never_asked_again(self):
        self.job(states.MERGING)
        self.app.engine.refuse_new_work()      # the system's quit has begun
        self.tray_quit()
        self.assertEqual(self.asked, [])
        self.assertEqual(self.quits, [1])

    def test_a_stop_by_the_system_is_never_asked(self):
        # the stop signal and the session's end call quit_app: as before
        job = self.job(states.MERGING)
        self.window.quit_app()
        self.qt.processEvents()
        self.assertEqual(self.asked, [])
        self.assertEqual(self.quits, [1])
        self.assertEqual(job.state, states.CANCELLED)


if __name__ == "__main__":
    unittest.main()
