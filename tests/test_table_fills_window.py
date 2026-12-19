"""The Downloads and History tables fill the width
of their tab (user report: maximized at 1853 px the columns ended at about
1311 px), the extra width goes to Name and Status, a long Status sentence
is not elided once the window is wide enough, and hand-resized widths
survive a restart while the table still fills."""

import math
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import sandbox_paths, sandboxed_xdg  # noqa: E402

_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


from PySide6.QtWidgets import QApplication  # noqa: E402

from app.context import App  # noqa: E402
from app.hls.capture import Capture  # noqa: E402
from app.ipc.server import ExtensionServer  # noqa: E402
from app.store import settings as cfg  # noqa: E402
from app.ui import theme  # noqa: E402
from app.ui.jobs_model import JOB_COLUMNS  # noqa: E402
from app.ui.main_window import MainWindow  # noqa: E402

WIDTHS = (764, 1000, 1400, 1920)
# the sentence from the user's screenshot (159 parts kept)
KEPT = 159
SENTENCE = f"Stopped - {KEPT} parts kept. Press Continue to go on."
CELL_PADDING = 12      # the item view's text margins, both sides


def right_edge(view) -> int:
    header = view.horizontalHeader()
    last = max((i for i in range(header.count()) if not header.isSectionHidden(i)),
               key=header.sectionViewportPosition)
    return header.sectionViewportPosition(last) + header.sectionSize(last)


class TableFillsWindowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-fill-")
        self.addCleanup(shutil.rmtree, self.work, True)
        sandbox_paths(self, cache=self.work, db=Path(self.work) / "history.db",
                      settings=Path(self.work) / "settings.json")
        self.addCleanup(theme.apply, theme.LIGHT)

    def _window(self, sock="a.sock"):
        app = App()
        server = ExtensionServer(app, path=Path(self.work) / sock)
        server.start()
        self.addCleanup(server.stop)
        window = MainWindow(app, server)
        self.addCleanup(window.hide)
        self.addCleanup(app.history.close)
        return app, window

    def _stopped_job(self, app, history=True):
        job = app.create_job(
            stream_url="http://127.0.0.1:1/v.m3u8",
            capture=Capture(headers={"Referer": "https://page.test/x"},
                            user_agent="FF", origin_host="127.0.0.1"),
            mode="full", start=None, end=None, exact=False, quality="720p",
            title="An invented title", filename_base="An invented title",
            out_dir=self.work, page_url="https://page.test/x", is_master=False)
        job.id = 4300
        job.state = "cancelled"
        job.segments_done, job.segments_total = KEPT, 640
        app.engine.register(job)
        if not history:       # the same database as before a restart
            app.signals.job_event.emit(job)
            return job
        app.history.insert(4301, dict(
            title="An invented title", page_url="https://page.test/x",
            stream_url="https://cdn.test/a.m3u8", quality="720p",
            mode="full", start=None, end=None, exact=False, state="cancelled",
            path="", size=0, tmp_dir="", segments_total=640,
            segments_done=KEPT, error=None, keep=0))
        # a saved link, so the History row is a stopped one, not a legacy one
        twin = app.create_job(
            stream_url="http://127.0.0.1:1/v.m3u8", capture=job.capture,
            mode="full", start=None, end=None, exact=False, quality="720p",
            title="An invented title", filename_base="An invented title",
            out_dir=self.work, page_url="https://page.test/x", is_master=False)
        twin.id = 4301
        app.engine.links.save(twin)
        app.signals.job_event.emit(job)
        return job

    def _show(self, window, width):
        window.show()
        window.resize(width, 700)
        self.qt.processEvents()
        self.qt.processEvents()
        self.assertEqual(window.width(), max(width, window.minimumWidth()))

    def _status_fits(self, view, columns, row=0):
        index = view.model().index(row, columns.index("Status"))
        text = index.data()
        self.assertEqual(text, SENTENCE)
        need = view.fontMetrics().horizontalAdvance(text) + CELL_PADDING
        return view.columnWidth(columns.index("Status")) >= need, need

    def test_the_list_reaches_the_right_edge_at_every_width_and_theme(self):
        app, window = self._window()
        self._stopped_job(app)
        window.refresh()
        problems = []
        for mode in (theme.LIGHT, theme.DARK):
            theme.apply(mode)
            for width in WIDTHS:
                self._show(window, width)
                for tab, view, columns in ((0, window.table, JOB_COLUMNS),):
                    self.qt.processEvents()
                    edge, port = right_edge(view), view.viewport().width()
                    if edge < port:
                        problems.append(f"{mode} {width} tab {tab}: columns end at "
                                        f"{edge} of {port} px")
                    # the 220 px queue panel and the Queue
                    # column moved the full Status sentence from 1400 to 1920
                    if width >= 1920:
                        fits, need = self._status_fits(view, columns)
                        # in a font so wide that the bases and
                        # the sentence need more than 1920 px (Windows' offscreen
                        # run), the promise holds at the width they need
                        status = columns.index("Status")
                        enough = (window.width() - view.viewport().width()
                                  + sum(view.base_widths()) + math.ceil(
                                      (need - view.base_widths()[status])
                                      / (1 - view.share())) + 2)
                        if not fits and enough > width:
                            self._show(window, enough)
                            fits, need = self._status_fits(view, columns)
                        if not fits:
                            problems.append(
                                f"{mode} {width} tab {tab}: Status "
                                f"{view.columnWidth(columns.index('Status'))} px, "
                                f"the sentence needs {need}")
        self.assertEqual(problems, [], "\n".join(problems))

    def test_extra_width_goes_to_name_and_status_only(self):
        app, window = self._window()
        self._stopped_job(app)
        window.refresh()
        self._show(window, 1000)
        view = window.table
        # at 1000 px the columns are shrunk to fit; the
        # bases are what every column but Name and Status returns to
        before = view.base_widths()
        # 400 px more than the bases need, in this system's font (
        # the Size base follows its widest text, wider on Windows)
        frame = window.width() - view.viewport().width()
        self._show(window, max(1600, frame + sum(view.base_widths()) + 400))
        after = [view.columnWidth(i) for i in range(len(JOB_COLUMNS))]
        grown = {JOB_COLUMNS[i] for i in range(len(JOB_COLUMNS)) if after[i] != before[i]}
        self.assertEqual(grown, {"Name", "Status"}, (before, after))
        name, status = (after[JOB_COLUMNS.index(c)] - before[JOB_COLUMNS.index(c)]
                        for c in ("Name", "Status"))
        self.assertLess(name, status)        # 40 % / 60 % of the extra

    def test_hand_widths_survive_a_restart_and_the_table_still_fills(self):
        app, window = self._window()
        self._stopped_job(app)
        window.refresh()
        self._show(window, 1920)    # at 1400 the list scrolls sideways
        header = window.table.horizontalHeader()
        size = JOB_COLUMNS.index("Size")
        name = JOB_COLUMNS.index("Name")
        header.resizeSection(size, 200)              # by hand
        self.qt.processEvents()
        self.assertEqual(header.sectionSize(size), 200)
        header.resizeSection(name, header.sectionSize(name) + 30)
        self.qt.processEvents()
        name_width = header.sectionSize(name)
        self.assertGreaterEqual(right_edge(window.table), window.table.viewport().width())
        window._save_table_layout()
        self.assertEqual(cfg.Settings.load().column_widths["jobs"][size], 200)
        window.hide()

        app2, window2 = self._window("b.sock")
        self._stopped_job(app2, history=False)
        window2.refresh()
        self._show(window2, 1920)
        header2 = window2.table.horizontalHeader()
        # a saved width never cuts the Size column's widest text (batch
        # 5e-2): in a wider font (Windows) that floor is above 200
        self.assertEqual(header2.sectionSize(size),
                         max(200, window2.size_column_min(window2.table)))
        # the Name/Status split is saved as a whole percent: at 1920 px the
        # extra width (~300 px) rounds to within 2 px of the drag; what the
        # Size floor took from the extra (0 px on Linux) comes off Name's share
        floor_gain = header2.sectionSize(size) - 200
        self.assertAlmostEqual(header2.sectionSize(name),
                               name_width - window2.table.share() * floor_gain, delta=2)
        self.assertEqual(right_edge(window2.table), window2.table.viewport().width())

    def test_a_scaled_windows_screen_shows_every_column_without_scrolling(self):
        # 1920 px at 125 % / 150 % scaling is 1536 / 1280
        # logical px; the columns shrink to fit (each down to its title)
        # before the list scrolls, and the saved widths stay as they were
        app, window = self._window()
        self._stopped_job(app)
        window.refresh()
        view = window.table
        bases = view.base_widths()
        header = view.horizontalHeader()
        size = JOB_COLUMNS.index("Size")
        for width in (1536, 1280):
            self._show(window, width)
            self.qt.processEvents()
            self.assertEqual(view.horizontalScrollBar().maximum(), 0, f"{width}: scrolls")
            self.assertEqual(right_edge(view), view.viewport().width(), width)
            for i, title in enumerate(JOB_COLUMNS):
                self.assertGreaterEqual(header.sectionSize(i),
                                        min(bases[i], header.sectionSizeHint(i)),
                                        f"{width}: {title} below its title")
            self.assertGreaterEqual(header.sectionSize(size), window.size_column_min(view))
        self.assertEqual(view.base_widths(), bases)

    def test_the_added_column_fits_its_date_in_a_wide_font(self):
        # Windows' font was about twice as wide (the
        # 0.7.0 test: "130 not greater than or equal to 163")
        from PySide6.QtGui import QFont

        from app.ui.format import format_last_attempt

        saved = self.qt.font()
        self.addCleanup(self.qt.setFont, saved)
        self.qt.setFont(QFont("DejaVu Sans", 18))
        app, window = self._window()
        self._stopped_job(app)
        window.refresh()
        self._show(window, 1920)
        view, added = window.table, JOB_COLUMNS.index("Added")
        need = view.fontMetrics().horizontalAdvance(format_last_attempt(1730000000))
        self.assertGreaterEqual(view.columnWidth(added), need + CELL_PADDING + 12)

    def test_too_narrow_scrolls_sideways_and_keeps_the_bases(self):
        app, window = self._window()
        self._stopped_job(app)
        window.refresh()
        self._show(window, 1000)
        header = window.table.horizontalHeader()
        header.resizeSection(JOB_COLUMNS.index("Range"), 900)
        self.qt.processEvents()
        self.assertGreater(right_edge(window.table), window.table.viewport().width())
        self.assertEqual(header.sectionSize(JOB_COLUMNS.index("Range")), 900)


class ShrinkToFitTest(unittest.TestCase):
    """Review fixes: the shrink is exact to the pixel, a
    column dragged while shrunk keeps its width, and a fit inside a fit
    never takes Qt's own resizes for hand drags."""

    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def _view(self, columns=10):
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QStandardItemModel

        from app.ui.fill_table import FillTableView

        view = FillTableView()
        model = QStandardItemModel(1, columns)
        model.setHorizontalHeaderLabels([""] * columns)
        view.setModel(model)
        view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        view.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        view.resize(700, 200)
        view.show()
        self.addCleanup(view.close)
        self.qt.processEvents()
        return view

    def _set_viewport(self, view, width, height=200):
        view.resize(width + view.width() - view.viewport().width(), height)
        self.qt.processEvents()
        self.assertEqual(view.viewport().width(), width)

    def test_an_even_shrink_is_exact_and_never_widens_a_column(self):
        view = self._view()
        self._set_viewport(view, 985)          # 15 px short: 1.5 px a column
        view.set_base_widths([100] * 10)
        widths = [view.columnWidth(i) for i in range(10)]
        self.assertEqual(sum(widths), 985, widths)
        self.assertTrue(all(w <= 100 for w in widths), widths)
        self.assertEqual(view.base_widths(), [100] * 10)

    def test_a_column_dragged_while_shrunk_keeps_its_width_when_only_the_height_changes(self):
        view = self._view()
        self._set_viewport(view, 900)
        view.set_base_widths([100] * 10)
        view.horizontalHeader().resizeSection(0, 160)      # by hand
        self.qt.processEvents()
        self.assertEqual(view.columnWidth(0), 160)
        self._set_viewport(view, 900, height=260)          # e.g. a scroll bar came or went
        self.assertEqual(view.columnWidth(0), 160)

    def test_a_fit_inside_a_fit_keeps_the_bases(self):
        view = self._view(columns=3)
        self._set_viewport(view, 600)
        view.set_base_widths([100, 100, 100])
        view.set_stretch_columns(0, 2)
        header = view.horizontalHeader()
        original = header.resizeSection
        nested = []

        def resize_and_refit(i, w):
            original(i, w)
            if not nested:              # e.g. a viewport resize while fitting
                nested.append(True)
                view.fit()

        header.resizeSection = resize_and_refit
        self.addCleanup(delattr, header, "resizeSection")
        self._set_viewport(view, 700)
        self.assertTrue(nested)
        self.assertEqual(view.base_widths(), [100, 100, 100])


if __name__ == "__main__":
    unittest.main()
