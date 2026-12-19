"""Last attempt persistence, migration and raw-value sorting."""

import os
import shutil
import sqlite3
import sys
import tempfile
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

from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QApplication

from app.store import settings as cfg
from app.context import App
from app.hls.capture import Capture
from app.store.history import History
from app.ipc.server import ExtensionServer
from app.ui import main_window as mw
from app.ui.format import format_last_attempt, quality_height
from app.ui.main_window import MainWindow
from app.ui.jobs_model import JOB_COLUMNS as COLUMNS


ROWS = [
    {"id": 1, "title": "Bravo", "start": 30, "quality": "720p",
     "progress": 10, "speed": 100, "left": 50, "state": "downloading",
     "size": 1000, "last_attempt": 100},
    {"id": 2, "title": "alpha", "start": 10, "quality": "1920x1080",
     "progress": 90, "speed": 500, "left": 5, "state": "done",
     "size": 200, "last_attempt": 200},
    {"id": 3, "title": "Charlie", "start": 20, "quality": "480p",
     "progress": 50, "speed": 200, "left": 20, "state": "failed",
     "size": 900, "last_attempt": 100},
]


class SortValueTest(unittest.TestCase):
    def test_quality_height_parses_labels(self):
        self.assertEqual(quality_height("720p"), 720)
        self.assertEqual(quality_height("1920x1080"), 1080)
        self.assertEqual(quality_height("2160p HDR"), 2160)
        self.assertEqual(quality_height(""), 0)


class MigrationTest(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-last-attempt-")
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))
        self.db = Path(self.work) / "old.db"

    def _old_db(self):
        db = sqlite3.connect(self.db)
        db.execute("""CREATE TABLE jobs(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT, page_url TEXT, stream_url TEXT, quality TEXT,
            mode TEXT, start REAL, end REAL, exact INTEGER,
            state TEXT, path TEXT, size INTEGER, tmp_dir TEXT,
            segments_total INTEGER DEFAULT 0, segments_done INTEGER DEFAULT 0,
            error TEXT, keep INTEGER DEFAULT 0,
            created REAL, updated REAL)""")
        db.execute("INSERT INTO jobs(id,title,state,created,updated) "
                   "VALUES(1,'old-updated','done',10,20)")
        db.execute("INSERT INTO jobs(id,title,state,created,updated) "
                   "VALUES(2,'old-created','done',30,NULL)")
        db.commit()
        db.close()

    def test_old_schema_is_migrated_without_losing_rows(self):
        self._old_db()
        h = History(self.db)
        rows = {r["id"]: r for r in h.recent(10)}
        self.assertEqual(set(rows), {1, 2})
        self.assertEqual(rows[1]["last_attempt"], 20)
        self.assertEqual(rows[2]["last_attempt"], 30)

    def test_state_updates_touch_last_attempt_but_progress_does_not(self):
        h = History(self.db)
        h.insert(5, dict(title="new", state="queued"))
        first = h.recent(1)[0]["last_attempt"]
        time.sleep(0.02)
        h.update(5, "downloading")
        second = h.recent(1)[0]["last_attempt"]
        self.assertGreater(second, first)
        time.sleep(0.02)
        h.update(5, segments_done=3)
        self.assertEqual(h.recent(1)[0]["last_attempt"], second)


class SortingWindowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-sort-win-")
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))
        sandbox_paths(self, cache=self.work, db=Path(self.work) / "history.db", settings=Path(self.work) / "settings.json")
        self.app = App()
        self.server = ExtensionServer(self.app, path=Path(self.work) / "a.sock")
        self.server.start()
        self.addCleanup(self.server.stop)
        self.window = MainWindow(self.app, self.server)
        self.window.show()
        self.addCleanup(self.window.hide)
        self.qt.processEvents()

    def _seed_history(self):
        for jid, ts, title in ((1, 100, "oldest"), (2, 300, "newest"),
                               (3, 200, "middle")):
            apps = self.app.history
            with mock.patch.object(apps, "_db") as db:
                pass
            apps.insert(jid, dict(title=title, state="done", mode="full",
                                  quality="720p", size=jid * 100,
                                  segments_total=2, segments_done=2))
            apps._db.execute("UPDATE jobs SET last_attempt=?, created=?, updated=? "
                             "WHERE id=?", (ts, ts, ts, jid))
            apps._db.commit()

    def _titles(self, table=None, col=0):
        # the tables are model views; read the Name column in view order
        model = (table or self.window.table).model()      # the one list
        return [model.index(i, col).data() for i in range(model.rowCount())]

    def _submit(self, jid, title, last):
        job = self.app.create_job(
            stream_url="http://127.0.0.1:1/v.m3u8",
            capture=Capture(headers={"Referer": "https://page.test/x"},
                            user_agent="FF", origin_host="127.0.0.1"),
            mode="full", start=None, end=None, exact=False, quality="720p",
            title=title, filename_base=title, out_dir=self.work,
            page_url="https://page.test/x", is_master=False)
        job.id = jid
        job.last_attempt = last
        job.created = last
        self.app.engine.register(job)
        self.app.signals.job_event.emit(job)

    # "Last attempt" is the "Added" column (the date a job was last
    # started), "Title" is "Name" and "State"/"Status" is "Status".

    def test_last_attempt_column_is_in_the_list(self):
        self.assertEqual(COLUMNS[-1], "Added")

    def test_default_order_is_newest_last_attempt_first(self):
        self._seed_history()
        self.window.refresh()
        self.assertEqual(self._titles(), ["newest", "middle", "oldest"])

        self._submit(10, "live-old", 50)
        self._submit(11, "live-new", 500)
        # running and earlier rows sort together in the one list
        self.assertEqual(self._titles(), ["live-new", "newest", "middle", "oldest", "live-old"])

    def _size_section(self, header):
        return next(i for i in range(header.count())
                    if header.model().headerData(i, Qt.Horizontal) == "Size")

    def test_header_click_toggles_and_uses_raw_size(self):
        self._seed_history()
        self.window.refresh()
        header = self.window.table.horizontalHeader()
        section = self._size_section(header)
        header.sectionClicked.emit(section)
        self.qt.processEvents()
        self.assertEqual(self._titles(), ["middle", "newest", "oldest"])
        header.sectionClicked.emit(section)
        self.qt.processEvents()
        self.assertEqual(self._titles(), ["oldest", "newest", "middle"])

    def test_sort_choice_survives_a_new_window(self):
        self._seed_history()
        self.window.refresh()
        header = self.window.table.horizontalHeader()
        header.sectionClicked.emit(self._size_section(header))   # size, descending
        self.qt.processEvents()
        app2 = App()
        server2 = ExtensionServer(app2, path=Path(self.work) / "b.sock")
        server2.start()
        self.addCleanup(server2.stop)
        window2 = MainWindow(app2, server2)
        window2.show()
        self.addCleanup(window2.hide)
        self.qt.processEvents()
        self.assertEqual(window2.sort_state()[0], "size")
        self.assertTrue(window2.sort_state()[1])
        window2.refresh()
        self.assertEqual(self._titles(window2.table),
                         ["middle", "newest", "oldest"])

    def _seed(self, rows):
        for jid, title, extra in rows:
            self.app.history.insert(jid, dict(title=title, state="failed", size=0,
                                              segments_total=2, segments_done=1,
                                              **{"mode": "full", "quality": "720p", **extra}))
        self.window.refresh()

    def test_quality_sorts_by_height_not_text(self):
        # "1080p" sorted before "720p"
        self._seed([(1, "q1080", {"quality": "1080p"}), (2, "q480", {"quality": "480p"}),
                    (3, "q720", {"quality": "720p"})])
        self.window.sort_by("Quality", False)
        self.assertEqual(self._titles(), ["q480", "q720", "q1080"])

    def test_range_sorts_by_its_start(self):
        # "1:00:00 - end" sorted before "59:00 - end"
        self._seed([(1, "hour", {"mode": "range", "start": 3600.0, "end": None}),
                    (2, "whole", {}),
                    (3, "59min", {"mode": "range", "start": 3540.0, "end": None})])
        self.window.sort_by("Range", False)
        self.assertEqual(self._titles(), ["whole", "59min", "hour"])

    def test_the_queue_sort_is_kept(self):
        # "queue" was missing from the known sort keys
        self.window.sort_by("Queue", False)
        self.assertEqual(self.window.sort_state(), ("queue", False))

    def test_right_click_reset_returns_to_last_attempt_newest(self):
        self._seed_history()
        self.window.refresh()
        header = self.window.table.horizontalHeader()
        header.sectionClicked.emit(self._size_section(header))
        self.qt.processEvents()
        self.assertEqual(header.contextMenuPolicy(), Qt.CustomContextMenu)
        menu = self.window._make_header_menu()
        reset = next(a for a in menu.actions() if a.text() == "Reset sort")
        reset.trigger()
        self.assertEqual(self.window.sort_state(), ("added", True))
        self.assertEqual(self._titles(), ["newest", "middle", "oldest"])

    def test_last_attempt_is_formatted_with_a_full_tooltip(self):
        self._submit(20, "one", 1730000000)
        added = COLUMNS.index("Added")      # the Queue column moved it
        idx = self.window.table.model().index(0, added)
        text = idx.data()
        self.assertEqual(text, format_last_attempt(1730000000))
        self.assertRegex(text, r"^[A-Z][a-z]{2} \d{2} \d{2}:\d{2}$")
        self.assertEqual(idx.data(Qt.ToolTipRole),
                         time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(1730000000)))
        self.assertGreaterEqual(
            self.window.table.horizontalHeader().sectionSize(added),
            self.window.table.sizeHintForColumn(added) + 12)

    def test_status_label_maps_to_state(self):
        self.assertEqual(COLUMNS[5], "Status")
        self.window.table.horizontalHeader().sectionClicked.emit(5)
        self.assertEqual(self.window.sort_state()[0], "status")

    def test_status_header_click_sorts_and_flips(self):
        self.window.table.horizontalHeader().sectionClicked.emit(5)
        self.assertEqual(self.window.sort_state()[0], "status")
        first = self.window.sort_state()[1]
        self.window.table.horizontalHeader().sectionClicked.emit(5)
        self.assertEqual(self.window.sort_state()[0], "status")
        self.assertEqual(self.window.sort_state()[1], not first)

    def test_sort_indicator_on_status_column(self):
        self.window.table.horizontalHeader().sectionClicked.emit(5)
        header = self.window.table.horizontalHeader()
        self.assertTrue(header.isSortIndicatorShown())
        self.assertEqual(header.sortIndicatorSection(), 5)
        want = Qt.DescendingOrder if self.window.sort_state()[1] else Qt.AscendingOrder
        self.assertEqual(header.sortIndicatorOrder(), want)
        self.assertFalse(self.window.table.isSortingEnabled(),
                         "Qt's own sorting must stay off")

    def test_sort_indicator_shown_at_startup(self):
        header = self.window.table.horizontalHeader()
        self.assertTrue(header.isSortIndicatorShown())
        self.assertEqual(header.sortIndicatorSection(), COLUMNS.index("Added"))

if __name__ == "__main__":
    unittest.main()
