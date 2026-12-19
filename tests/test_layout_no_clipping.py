"""No clipped text, no squeezed control.

Every dialog and the main window are measured by `layout_check.sweep`: in
the light and the dark theme, at font scales 100 %, 125 % and 150 %, at
widths from the window's minimum to 1.5x its default, at its smallest
height and at its default size. A wrapped note must get the height its
text needs, a button, field or label its width, the folder field at least
200 px, nothing may be cut off by its parent or the window, and a scroll
area's content must be as tall as its layout needs without scrolling
sideways. All data is invented.
"""

import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import sandbox_paths, sandboxed_xdg  # noqa: E402
from layout_check import cell_text_problems, set_font_scale, settle, sweep  # noqa: E402

from PySide6.QtCore import QEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.context import App  # noqa: E402
from app.core.resume import ResumeInspection  # noqa: E402
from app.hls.capture import Capture  # noqa: E402
from app.media import tools  # noqa: E402
from fixtures.signed_hls import SignedHlsSite, build_content  # noqa: E402

HAVE_FFMPEG = tools.find_tool("ffmpeg") is not None
LONG_TITLE = ("An invented page title that is long enough to wrap over two "
              "lines in a narrow dialog")
_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


class LayoutCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-layout-")
        self.addCleanup(shutil.rmtree, self.work, True)
        sandbox_paths(self, cache=self.work, db=Path(self.work) / "h.db",
                      settings=Path(self.work) / "s.json")
        self.app = App()
        self.app.settings.output_dir = "/data/Downloads/Haulbay"
        self.addCleanup(self.app.history.close)

    def drop(self, widget):
        widget.hide()
        widget.deleteLater()
        self.qt.sendPostedEvents(None, QEvent.DeferredDelete)
        settle(self.qt, 2)


class CheckerTest(LayoutCase):
    def test_a_clipped_button_in_a_nested_row_is_found(self):
        # the checker asks layouts for their widgets (never their items, which
        # crashed PySide 6.12); a button squeezed inside a nested row still counts
        from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QPushButton, QVBoxLayout
        from layout_check import clipping_problems
        dialog = QDialog()
        outer = QVBoxLayout(dialog)
        row = QHBoxLayout()
        outer.addLayout(row)
        squeezed = QPushButton("A button with a long label that cannot fit")
        squeezed.setMaximumWidth(40)
        row.addWidget(squeezed)
        row.addWidget(QPushButton("B"))
        outer.addWidget(QLabel("fine"))
        dialog.resize(300, 120)
        dialog.show()
        settle(self.qt, 2)
        problems = clipping_problems(dialog)
        self.drop(dialog)
        self.assertEqual(len(problems), 1, problems)
        self.assertIn("A button with a long label", problems[0])


class SettingsLayoutTest(LayoutCase):
    def test_settings_dialog_clips_nothing(self):
        from app.ui.settings import SettingsDialog

        dlg = SettingsDialog(self.app)
        self.addCleanup(self.drop, dlg)
        sweep(self, dlg, folder_fields=list(dlg.category_edits.values()), label="Settings")


class SmallDialogsLayoutTest(LayoutCase):
    def job(self):
        return SimpleNamespace(filename_base="My typed name", title=LONG_TITLE,
                               page_title=LONG_TITLE, segments_done=5,
                               segments_total=40, out_dir="/data/out", quality="720p")

    def test_continue_dialog_match_clips_nothing(self):
        from app.ui.continue_dialog import ContinueDialog

        dlg = ContinueDialog(self.job(), ResumeInspection(matches=True, segment_count=40))
        self.addCleanup(self.drop, dlg)
        sweep(self, dlg, label="Continue (match)")

    def test_continue_dialog_mismatch_clips_nothing(self):
        from app.ui.continue_dialog import ContinueDialog

        dlg = ContinueDialog(self.job(), ResumeInspection(
            matches=False, segment_count=40,
            reasons=["At least one part's duration changed.",
                     "The number of parts is different."]))
        self.addCleanup(self.drop, dlg)
        sweep(self, dlg, label="Continue (mismatch)")

    def test_already_downloaded_dialog_clips_nothing(self):
        from app.ui.already_dialog import AlreadyDownloadedDialog

        dlg = AlreadyDownloadedDialog(LONG_TITLE, 1_800_000_000,
                                      "/data/Downloads/Haulbay/an invented file name.mp4",
                                      quality="720p")
        self.addCleanup(self.drop, dlg)
        sweep(self, dlg, label="Already downloaded")


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class DownloadDialogLayoutTest(LayoutCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.dirs = [tempfile.mkdtemp(prefix="sg-layout-site-") for _ in range(2)]
        cls.contents = [build_content(cls.dirs[0], seconds=20, seg=2),
                        build_content(cls.dirs[1], seconds=12, seg=2)]

    @classmethod
    def tearDownClass(cls):
        for d in cls.dirs:
            shutil.rmtree(d, ignore_errors=True)

    def site(self, n):
        site = SignedHlsSite(self.contents[n]).start()
        self.addCleanup(site.stop)
        h = site.capture_headers()
        return site, Capture(headers=dict(h), user_agent=h["User-Agent"],
                             origin_host="127.0.0.1")

    def dialog(self, streams):
        from app.ui.dialogs import DownloadDialog

        dlg = DownloadDialog(self.app, LONG_TITLE, streams, position=None,
                             source_note="Found on the page you are watching.")
        end = time.time() + 60
        while time.time() < end and not (dlg.probe_finished()
                                         and dlg.stream_combo.count() > 0):
            self.qt.processEvents()
            time.sleep(0.02)
        self.assertTrue(dlg.probe_finished(), "the probe never finished")
        self.addCleanup(self.drop, dlg)
        return dlg

    def form(self, dlg):
        # the form is the second step, after a quality
        dlg.pick_current_quality()
        self.qt.processEvents()
        return dlg

    def test_download_dialog_quality_step_clips_nothing(self):
        site, capture = self.site(0)
        dlg = self.dialog([(site.master_url, capture)])
        self.assertTrue(dlg.on_quality_step())
        sweep(self, dlg, folder_fields=[], label="Download (quality step)")

    def test_download_dialog_one_stream_clips_nothing(self):
        site, capture = self.site(0)
        dlg = self.form(self.dialog([(site.master_url, capture)]))
        sweep(self, dlg, folder_fields=[dlg.folder_edit], label="Download (one stream)")

    def test_download_dialog_several_streams_clips_nothing(self):
        first, c1 = self.site(0)
        second, c2 = self.site(1)
        dlg = self.form(self.dialog([(first.master_url, c1), (second.master_url, c2)]))
        # no Stream row any more; the quality list chose the video
        self.assertFalse(dlg.stream_combo.isVisibleTo(dlg), "a Stream row is back")

        def part_mode():
            dlg.radio_part.setChecked(True)
            dlg.start_edit.setText("0:02")
            dlg.end_edit.setText("0:01")       # an invalid range shows its hint

        sweep(self, dlg, folder_fields=[dlg.folder_edit], prepare=part_mode,
              label="Download (several streams, part)")


class MainWindowLayoutTest(LayoutCase):
    def window(self, with_jobs: bool):
        from app.ipc.server import ExtensionServer
        from app.ui.main_window import MainWindow

        server = ExtensionServer(self.app, path=Path(self.work) / "s.sock")
        server.start()
        self.addCleanup(server.stop)
        self.server = server   # a subtest stops it first: a Windows pipe name is not reused while open
        window = MainWindow(self.app, server)
        self.addCleanup(self.drop, window)
        if with_jobs:
            for jid, state in ((801, "downloading"), (802, "failed"), (803, "done")):
                job = self.app.create_job(
                    stream_url="http://127.0.0.1:1/v.m3u8",
                    capture=Capture(headers={}, user_agent="FF", origin_host="127.0.0.1"),
                    mode="full", start=None, end=None, exact=False, quality="720p",
                    title=LONG_TITLE, filename_base=f"invented-{jid}", out_dir=self.work,
                    page_url="https://page.test/x", is_master=False)
                job.id = jid
                job.state = state
                job.segments_total, job.segments_done = 400, 120
                self.app.engine.register(job)
                self.app.history.insert(jid, self.app.engine.history_row(job))
                self.app.history.update(jid, state)
                self.app.signals.job_event.emit(job)
        return window

    def test_main_window_list_clips_nothing(self):
        # one list holds the running and the earlier rows
        window = self.window(with_jobs=True)
        sweep(self, window, prepare=lambda: window.table.selectRow(0),
              label="Main window (the list)")

    def test_the_size_column_fits_its_widest_text(self):
        # "1023 KiB / ~1023 MiB" (the widest the Size format makes)
        # is never elided: at the default layout, at a saved narrow one and
        # with a 1.5x font
        from app.ui import jobs_model as jm

        base_font = QApplication.font()
        self.addCleanup(QApplication.setFont, base_font)
        cases = (("default", None, 1.0), ("saved 120 px", 120, 1.0), ("1.5x font", None, 1.5))
        for label, saved, scale in cases:
            with self.subTest(label):
                set_font_scale(self.qt, base_font, scale)
                if saved:
                    widths = [100] * len(jm.JOB_COLUMNS)
                    widths[jm.JOB_COLUMNS.index("Size")] = saved
                    self.app.settings.column_widths = {"jobs": widths}
                window = self.window(with_jobs=True)
                try:
                    for jid in (801, 802):
                        job = self.app.engine.job(jid)
                        job.bytes_done, job.size_estimate = 1023 * 1024, 1023 * 1024 * 1024
                        self.app.signals.job_event.emit(job)
                    window.refresh()
                    window.show()
                    settle(self.qt)
                    column = jm.JOB_COLUMNS.index("Size")
                    self.assertIn("1023 KiB / ~1023 MiB",
                                  {window.table.model().index(r, column).data()
                                   for r in range(window.table.model().rowCount())})
                    self.assertEqual(cell_text_problems(window.table, column), [])
                finally:
                    self.server.stop()
                    for jid in (801, 802, 803):
                        self.app.engine.unregister(jid)
                        self.app.history.delete(jid)
                    self.app.settings.column_widths = {}

    def test_main_window_empty_state_clips_nothing(self):
        window = self.window(with_jobs=False)
        sweep(self, window, prepare=lambda: None, label="Main window (empty)")


if __name__ == "__main__":
    unittest.main()
