"""Resizable columns, persisted widths/order, tooltips."""

import json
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

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QHeaderView

from app.store import settings as cfg
from app.context import App
from app.hls.capture import Capture
from app.ipc.server import ExtensionServer
from app.ui.main_window import MIN_SIZE, MainWindow
from app.ui.jobs_model import JOB_COLUMNS as COLUMNS


class ColumnsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-cols-")
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))
        sandbox_paths(self, cache=self.work, db=Path(self.work) / "history.db", settings=Path(self.work) / "settings.json")
        self.app = self._app()
        self.window = self._window(self.app, "a.sock")
        self.window.show()
        self.qt.processEvents()

    def _app(self):
        return App()

    def _window(self, app, sock):
        server = ExtensionServer(app, path=Path(self.work) / sock)
        server.start()
        self.addCleanup(server.stop)
        window = MainWindow(app, server)
        self.addCleanup(window.hide)
        return window

    def test_every_section_is_interactive_including_the_last(self):
        for header, n in ((self.window.table.horizontalHeader(), len(COLUMNS)),):
            for section in range(n):
                self.assertEqual(header.sectionResizeMode(section),
                                 QHeaderView.Interactive, section)
            self.assertFalse(header.stretchLastSection())

    def test_window_resize_keeps_every_column_and_stops_at_the_minimum(self):
        # no stretch logic any more (columns keep their widths and the
        # view scrolls); the window never gets smaller than 760 x 420
        header = self.window.table.horizontalHeader()
        before = [header.sectionSize(i) for i in range(header.count())]
        self.window.resize(1200, 600)
        self.qt.processEvents()
        self.window.resize(100, 100)
        self.qt.processEvents()
        self.assertEqual([header.sectionSize(i) for i in range(header.count())], before)
        # at least MIN_SIZE, wider when the button row needs it
        self.assertGreaterEqual(self.window.minimumWidth(), MIN_SIZE[0])
        self.assertGreaterEqual(self.window.minimumHeight(), MIN_SIZE[1])
        self.assertEqual(self.window.width(), self.window.minimumWidth())
        self.assertGreaterEqual(self.window.width(), MIN_SIZE[0])
        self.assertGreaterEqual(self.window.height(), MIN_SIZE[1])

    def test_double_click_divider_auto_fits(self):
        header = self.window.table.horizontalHeader()
        header.resizeSection(1, 20)
        header.sectionHandleDoubleClicked.emit(1)
        self.qt.processEvents()
        self.assertGreater(header.sectionSize(1), 20)

    def test_widths_and_order_survive_a_new_window(self):
        header = self.window.table.horizontalHeader()
        header.resizeSection(1, 233)
        header.moveSection(6, 1)
        order = [header.logicalIndex(i) for i in range(header.count())]
        self.window._save_table_layout()
        loaded = cfg.Settings.load()
        self.assertEqual(loaded.column_widths["jobs"][1], 233)
        self.assertEqual(loaded.column_order["jobs"], order)

        app2 = self._app()
        window2 = self._window(app2, "b.sock")
        window2.show()
        self.qt.processEvents()
        header2 = window2.table.horizontalHeader()
        # column 1 is Size: never narrower than its widest text, in this
        # system's font (above 233 on Windows);
        # the saved width is the base, which a narrow window may shrink
        self.assertEqual(window2.table.base_widths()[1],
                         max(233, window2.size_column_min(window2.table)))
        self.assertGreaterEqual(header2.sectionSize(1), window2.size_column_min(window2.table))
        self.assertEqual([header2.logicalIndex(i) for i in range(header2.count())],
                         order)

    def test_corrupt_saved_widths_fall_back_to_defaults(self):
        path = Path(self.work) / "settings.json"
        path.write_text(json.dumps({
            "column_widths": {"jobs": [10, "oops"], "history": "bad"},
            "column_order": {"jobs": [99, 99], "history": None},
        }))
        cfg.Settings.load()          # parse the corrupt settings once
        app = App()
        window = self._window(app, "c.sock")
        window.show()
        self.qt.processEvents()
        for table in (window.table,):        # one list
            # the bases (a narrow window may shrink the columns)
            for section, width in enumerate(table.base_widths()):
                self.assertGreaterEqual(width, 56, section)

    def _submit_long_title(self):
        job = self.app.create_job(
            stream_url="http://127.0.0.1:1/v.m3u8",
            capture=Capture(headers={"Referer": "https://page.test/x"},
                            user_agent="FF", origin_host="127.0.0.1"),
            mode="full", start=None, end=None, exact=False, quality="720p",
            title="A very long title " * 8, filename_base="long",
            out_dir=self.work, page_url="https://page.test/x", is_master=False)
        job.id = 4100
        self.app.engine.register(job)
        self.app.signals.job_event.emit(job)
        return job

    def test_elided_cells_keep_the_full_text_in_their_tooltip(self):
        job = self._submit_long_title()
        # the Name cell shows the typed name, its tooltip the page title
        model = self.window.table.model()
        name = model.index(0, 0)
        self.assertEqual(name.data(), job.name)
        self.assertEqual(name.data(Qt.ToolTipRole), job.title)
        self.assertEqual(self.window.table.textElideMode(), Qt.ElideMiddle)
        rng = model.index(0, COLUMNS.index("Range"))
        self.assertEqual(rng.data(Qt.ToolTipRole), job.display_range())

    def test_history_cells_keep_the_full_text_in_their_tooltip(self):
        title = "Earlier " + "x" * 200
        self.app.history.insert(4200, dict(
            title=title, page_url="https://page.test/x",
            stream_url="https://cdn.test/a.m3u8", quality="720p",
            mode="full", start=None, end=None, exact=False, state="done",
            path="", size=1024, tmp_dir="", segments_total=4,
            segments_done=4, error=None, keep=0))
        self.window.refresh()
        model = self.window.table.model()          # the one list
        row = self.window.job_row(4200)
        self.assertEqual(model.index(row, 0).data(Qt.ToolTipRole), title)


if __name__ == "__main__":
    unittest.main()
