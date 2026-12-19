"""State colours stay readable (>= 4.5:1) on light/dark
rows and on selected rows."""

import os
import shutil
import sys
import tempfile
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

from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication

from app.store import settings as cfg
from app.context import App
from app.hls.capture import Capture
from app.ipc.server import ExtensionServer
from app.ui.theme import (   # the colours moved from format.py
    ROW_BACKGROUND_DARK, ROW_BACKGROUND_LIGHT, SELECTED_ROW_BACKGROUND,
    STATUS_COLORS, STATUS_COLORS_DARK, STATUS_COLORS_SELECTED,
    contrast_ratio, state_color,
)
from app.ui.main_window import MainWindow

STATES = ("cancelled", "failed", "done", "paused", "downloading")


class ContrastTest(unittest.TestCase):
    def test_known_ratio(self):
        self.assertAlmostEqual(contrast_ratio("#000000", "#ffffff"), 21.0, places=2)

    def test_every_state_passes_on_light_and_dark_rows(self):
        for state in STATES:
            self.assertGreaterEqual(
                contrast_ratio(STATUS_COLORS[state], ROW_BACKGROUND_LIGHT), 4.5,
                f"{state} on light")
            self.assertGreaterEqual(
                contrast_ratio(STATUS_COLORS_DARK[state], ROW_BACKGROUND_DARK), 4.5,
                f"{state} on dark")

    def test_every_state_passes_on_a_selected_row(self):
        for state in STATES:
            self.assertGreaterEqual(
                contrast_ratio(STATUS_COLORS_SELECTED[state],
                               SELECTED_ROW_BACKGROUND), 4.5, state)
            self.assertEqual(state_color(state, selected=True),
                             STATUS_COLORS_SELECTED[state])

    def test_state_color_switches_with_the_background(self):
        self.assertEqual(state_color("done"), STATUS_COLORS["done"])
        self.assertEqual(state_color("done", dark=True), STATUS_COLORS_DARK["done"])


class ColorsInWindowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-colors-")
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))
        sandbox_paths(self, cache=self.work, db=Path(self.work) / "history.db", settings=Path(self.work) / "settings.json")
        self.app = App()
        self.server = ExtensionServer(self.app, path=Path(self.work) / "s.sock")
        self.server.start()
        self.addCleanup(self.server.stop)
        self.window = MainWindow(self.app, self.server)
        self.window.show()
        self.addCleanup(self.window.hide)
        self.qt.processEvents()

    def _submit(self, jid, state):
        job = self.app.create_job(
            stream_url="http://127.0.0.1:1/v.m3u8",
            capture=Capture(headers={"Referer": "https://page.test/x"},
                            user_agent="FF", origin_host="127.0.0.1"),
            mode="full", start=None, end=None, exact=False, quality="720p",
            title=f"Job {jid}", filename_base=f"job-{jid}", out_dir=self.work,
            page_url="https://page.test/x", is_master=False)
        job.id = jid
        job.state = state
        job.last_attempt = 1000 + jid
        self.app.engine.register(job)
        self.app.signals.job_event.emit(job)
        return job

    STATUS = 5    # the Status column of the Downloads table

    def _color(self, jid, selected=False):
        """The colour the Status delegate gives this row's text."""
        from PySide6.QtWidgets import QStyleOptionViewItem

        view = self.window.table
        index = view.model().index(self.window.job_row(jid), self.STATUS)
        opt = QStyleOptionViewItem()
        opt.palette = view.palette()
        view.itemDelegateForColumn(self.STATUS).initStyleOption(opt, index)
        role = QPalette.HighlightedText if selected else QPalette.Text
        return opt.palette.color(role).name()

    def test_selected_row_uses_the_selected_palette(self):
        for i, state in enumerate(STATES):
            self._submit(600 + i, state)
        for i, state in enumerate(STATES):
            self.window.table.selectRow(self.window.job_row(600 + i))
            self.qt.processEvents()
            self.assertEqual(self._color(600 + i, selected=True),
                             QColor(STATUS_COLORS_SELECTED[state]).name(), state)
        selected_bg = self.window.table.palette().color(QPalette.Highlight).name()
        self.assertEqual(selected_bg, SELECTED_ROW_BACKGROUND)

    def test_unselected_rows_use_the_light_theme_palette(self):
        self._submit(700, "failed")
        palette = self.window.table.palette()
        palette.setColor(QPalette.Base, QColor(ROW_BACKGROUND_LIGHT))
        self.window.table.setPalette(palette)
        self.assertEqual(self._color(700), QColor(STATUS_COLORS["failed"]).name())

    def test_dark_theme_rows_use_the_dark_palette(self):
        self._submit(710, "done")
        palette = self.window.table.palette()
        palette.setColor(QPalette.Base, QColor(ROW_BACKGROUND_DARK))
        self.window.table.setPalette(palette)
        self.window.table.clearSelection()
        self.assertEqual(self._color(710), QColor(STATUS_COLORS_DARK["done"]).name())

if __name__ == "__main__":
    unittest.main()
