"""Flicker fix: progress updates must not rebuild the tables.

These tests describe behaviour, not the table implementation, so a later rewrite
(the QAbstractTableModel view) keeps them as acceptance tests:
  a. a stream of progress updates creates or replaces no row widget, never
     clears the selection and never disables the Pause/Cancel buttons;
  b. a real mouse click on Pause/Cancel/Retry reacts on the first click, also
     when a refresh lands between mouse press and release;
  c. progress refreshes are coalesced (at most 4 table updates per second)
     while a state change is shown within 250 ms;
  d. the same for the History tab.
Real MainWindow, offscreen platform. They were ported to the
model/view window; a later change brought the BOTTOM action row back (acting on
the selected row), so the buttons are the bottom row's again: they may flip
only when the selection or the selected job's state changes; the
model's dataChanged replaces the table items, and the intent of every test
is unchanged (ledger).
"""

import os
import shutil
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

from PySide6.QtCore import QEvent, QObject, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QWidget

from app.context import App
from app.hls.capture import Capture
from app.ipc.server import ExtensionServer
from app.ui.main_window import MainWindow


class _EnabledWatch(QObject):
    """Counts EnabledChange events on the watched buttons."""

    def __init__(self):
        super().__init__()
        self.changes = 0

    def eventFilter(self, obj, event):
        if event.type() == QEvent.EnabledChange:
            self.changes += 1
        return False


def _mouse(button, kind):
    """A real left-button press or release on the button's centre, delivered
    through QApplication like a user's click (PySide6.QtTest is a separate
    distro package and may be missing; this is what its mousePress does)."""
    pos = QPointF(button.rect().center())
    QApplication.sendEvent(button, QMouseEvent(
        kind, pos, QPointF(button.mapToGlobal(button.rect().center())),
        Qt.LeftButton,
        Qt.LeftButton if kind == QEvent.MouseButtonPress else Qt.NoButton,
        Qt.NoModifier))


def _press(button):
    _mouse(button, QEvent.MouseButtonPress)


def _release(button):
    _mouse(button, QEvent.MouseButtonRelease)


def _click(button):
    _press(button)
    _release(button)


class NoFlickerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-flicker-")
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))
        sandbox_paths(self, cache=self.work, db=Path(self.work) / "history.db",
                      settings=Path(self.work) / "settings.json")
        self.app = App()
        self.server = ExtensionServer(self.app, path=Path(self.work) / "s.sock")
        self.server.start()
        self.addCleanup(self.server.stop)
        self.window = MainWindow(self.app, self.server)
        self.window.show()
        self.addCleanup(self._drop_window)
        self.qt.processEvents()

    def _drop_window(self):
        # delete the window so its delayed layout save (500 ms single-shot)
        # cannot fire later and write into the next test's settings file
        self.server.stop()
        self.qt.processEvents()        # queued connection-status events
        self.window.hide()
        self.window.deleteLater()
        self.qt.sendPostedEvents(None, QEvent.DeferredDelete)
        self.qt.processEvents()

    # ---- helpers -------------------------------------------------------------

    def _job(self, jid, state, total=400, done=0):
        job = self.app.create_job(
            stream_url="http://127.0.0.1:1/v.m3u8",
            capture=Capture(headers={"Referer": "https://page.test/x"},
                            user_agent="FF", origin_host="127.0.0.1"),
            mode="full", start=None, end=None, exact=False, quality="720p",
            title=f"Job {jid}", filename_base=f"job-{jid}", out_dir=self.work,
            page_url="https://page.test/x", is_master=False)
        job.id = jid
        job.state = state
        job.segments_total = total
        job.segments_done = done
        runner = None
        if state in ("queued", "preparing", "downloading", "paused", "merging"):
            # Pause/Resume/Cancel act on a live runner of this session
            stop = threading.Event()
            runner = threading.Thread(target=stop.wait, daemon=True)
            runner.start()
            self.addCleanup(stop.set)
        self.app.engine.register(job, runner)
        self.app.history.insert(jid, self.app.engine.history_row(job))
        self.app.history.update(jid, state)
        self.app.signals.job_event.emit(job)
        self.qt.processEvents()
        return job

    def _progress(self, job, step=2):
        """One engine progress event (the engine emits every 2 segments)."""
        job.segments_done = min(job.segments_total, job.segments_done + step)
        self.app.signals.job_event.emit(job)

    def _wait(self, ms):
        end = time.monotonic() + ms / 1000.0
        while time.monotonic() < end:
            self.qt.processEvents()
            time.sleep(0.002)

    @staticmethod
    def _widgets(table):
        return {id(w) for w in table.viewport().findChildren(QWidget)}

    def _watch_buttons(self, *buttons):
        watch = _EnabledWatch()
        for button in buttons:
            button.installEventFilter(watch)
            self.addCleanup(button.removeEventFilter, watch)
        return watch

    STATUS = 5      # the Status column of the Downloads table

    def _status_text(self, jid):
        row = self.window.job_row(jid)
        return self.window.table.model().index(row, self.STATUS).data()

    def _history_state(self, jid):
        from app.ui.jobs_model import STATE_ROLE

        row = self.window.job_row(jid)
        return self.window.table.model().index(row, 0).data(STATE_ROLE)

    def _model_changes(self, table):
        """A flag list that is set whenever the table's model changes."""
        flag = [False]

        def hit(*_):
            flag[0] = True
        model = table.model()
        for sig in (model.dataChanged, model.rowsInserted, model.rowsRemoved,
                    model.modelReset, model.layoutChanged):
            sig.connect(hit)
        return flag

    def _count_updates(self, table, emit_one, count=100, spread_ms=250,
                       tail_ms=750):
        """Send `count` updates over `spread_ms`, then idle `tail_ms`; return
        how many event-loop rounds changed the table (= table updates)."""
        flag = self._model_changes(table)
        updates = 0
        t0 = time.monotonic()
        for i in range(count):
            flag[0] = False
            emit_one(i)
            self.qt.processEvents()
            updates += flag[0]
            target = t0 + (i + 1) * spread_ms / 1000.0 / count
            while time.monotonic() < target:
                flag[0] = False
                self.qt.processEvents()
                updates += flag[0]
        end = time.monotonic() + tail_ms / 1000.0
        while time.monotonic() < end:
            flag[0] = False
            self.qt.processEvents()
            updates += flag[0]
            time.sleep(0.002)
        return updates

    def _shown_within(self, check, ms=250):
        end = time.monotonic() + ms / 1000.0
        while True:
            self.qt.processEvents()
            if check():
                return True
            if time.monotonic() >= end:
                return False
            time.sleep(0.002)

    # ---- a. no rebuild during progress ---------------------------------------

    def _selections(self, table):
        changes = []
        table.selectionModel().selectionChanged.connect(lambda *a: changes.append(1))
        return changes

    def test_progress_stream_rebuilds_no_row_widget(self):
        jobs = [self._job(jid, "downloading") for jid in (901, 902, 903)]
        self.window.table.selectRow(self.window.job_row(902))
        self.qt.processEvents()
        before = self._widgets(self.window.table)
        selections = self._selections(self.window.table)
        watch = self._watch_buttons(self.window.button("pause"),
                                    self.window.button("cancel"))
        for i in range(60):
            self._progress(jobs[i % 3])
            self.qt.processEvents()
            if i % 10 == 0:
                self.window.refresh()
        self._wait(400)
        self.assertEqual(self._widgets(self.window.table), before,
                         "row widgets were created or replaced during progress")
        self.assertEqual(selections, [], "the selection was cleared/reset")
        self.assertEqual(watch.changes, 0,
                         "Pause/Cancel were disabled and re-enabled")
        # the last progress is drawn by the coalescing timer, which always
        # fires but may fire late on a loaded machine (merge gate, hang
        # merge): wait for it, bounded, instead of a fixed 400 ms
        want = f"{jobs[1].segments_done} of 400 parts"
        self.assertTrue(self._shown_within(lambda: want in self._status_text(902), 3000),
                        f"{want!r} never shown: {self._status_text(902)!r}")

    def test_waiting_countdown_rebuilds_no_row_widget(self):
        self._job(904, "downloading")
        self._job(905, "needs_link")
        self.window.table.selectRow(self.window.job_row(904))
        self.qt.processEvents()
        before = self._widgets(self.window.table)
        watch = self._watch_buttons(self.window.button("pause"),
                                    self.window.button("cancel"))
        for _ in range(5):
            self.window.tick_waiting()
            self.qt.processEvents()
        self.assertEqual(self._widgets(self.window.table), before)
        self.assertEqual(watch.changes, 0)

    def test_widgets_follow_added_and_removed_jobs_only(self):
        self._job(906, "downloading")
        self._job(907, "downloading")
        model = self.window.table.model()
        self.assertEqual(model.rowCount(), 2)
        self._job(908, "queued")
        self.assertEqual(model.rowCount(), 3)
        job = self.app.engine.job(907)
        job.state = "cancelled"          # a running row is cancelled before Remove
        self.app.signals.job_event.emit(job)
        self.qt.processEvents()
        self.window.select_job(907)
        self.window.trigger("remove")
        self.qt.processEvents()
        self.assertEqual(model.rowCount(), 2)
        self.assertIsNone(self.window.job_row(907))

    # ---- b. first click works -------------------------------------------------

    def _first_click(self, name, state, engine_call, press_refresh):
        target = self._job(911, state)
        other = self._job(912, "downloading")
        self.window.table.selectRow(self.window.job_row(911))
        self.qt.processEvents()
        button = self.window.button(name)
        self.assertTrue(button.isEnabled() and button.isVisible(), name)
        with mock.patch.object(self.app.engine, engine_call) as called:
            self._progress(other)
            self.qt.processEvents()
            self.window.refresh()
            if press_refresh:
                _press(button)
                self._progress(other)
                self.qt.processEvents()
                self.window.refresh()
                self._progress(target if state == "downloading" else other)
                self._wait(300)
                _release(button)
            else:
                _click(button)
            self.qt.processEvents()
            self._progress(other)
            self.window.refresh()
            self.assertEqual(called.call_count, 1,
                             f"{name} did not react to the first click")
            self.assertEqual(called.call_args.args[0], 911)

    def test_pause_reacts_on_first_click(self):
        self._first_click("pause", "downloading", "pause", False)

    def test_pause_reacts_when_refresh_lands_between_press_and_release(self):
        self._first_click("pause", "downloading", "pause", True)

    def test_cancel_reacts_when_refresh_lands_between_press_and_release(self):
        self._first_click("cancel", "downloading", "cancel", True)

    def test_retry_reacts_when_refresh_lands_between_press_and_release(self):
        # the Retry button is the row's Continue button
        self._first_click("continue", "cancelled", "continue_job", True)

    # ---- c. coalescing ---------------------------------------------------------

    def test_progress_signals_are_coalesced(self):
        job = self._job(921, "downloading")
        at_last = {}

        def emit(i):
            self._progress(job, step=1)
            at_last["renders"] = self.window.render_count

        updates = self._count_updates(self.window.table, emit)
        self.assertLessEqual(updates, 4, f"{updates} table updates in 1 s")
        # wait for the EVENT that proves the last update was drawn - a
        # coalesced render after the last progress signal - not for time
        # (under load the timer fired after the counting window); 30 s is
        # only a safety net
        self.assertTrue(self._shown_within(
            lambda: self.window.render_count > at_last["renders"], 30_000),
            "the coalesced render after the last progress never came")
        self.assertIn("100 of 400 parts", self._status_text(921))

    def test_state_change_is_shown_within_250_ms(self):
        job = self._job(922, "downloading")
        for _ in range(20):
            self._progress(job)
        self.qt.processEvents()
        job.state = "cancelled"
        self.app.signals.job_event.emit(job)
        self.assertTrue(self._shown_within(
            lambda: (self._status_text(922) or "").startswith("Stopped")),
            f"state not shown in 250 ms: {self._status_text(922)!r}")
        self.window.select_job(922)      # the bottom row acts on the selection
        self.assertTrue(self.window.button("continue").isEnabled())

    # ---- d. the one list (was the History tab) ---------------

    def test_an_unrelated_row_is_not_rebuilt_by_progress_or_other_rows(self):
        running = self._job(931, "downloading")
        self._job(932, "failed")
        finishing = self._job(933, "downloading")
        table = self.window.table
        table.selectRow(self.window.job_row(932))
        self.qt.processEvents()
        rows_changed = []
        model = self.window.jobs_model
        model.dataChanged.connect(
            lambda tl, br, *a: rows_changed.extend(model.ids()[r]
                                                   for r in range(tl.row(), br.row() + 1)))
        selections = self._selections(table)
        watch = self._watch_buttons(self.window.button("continue"),
                                    self.window.button("remove"))
        self._count_updates(table, lambda i: self._progress(running, step=1), count=60)
        finishing.state = "failed"
        self.app.history.update(933, "failed")
        self.app.signals.job_event.emit(finishing)
        self.assertTrue(self._shown_within(lambda: self._history_state(933) == "failed"))
        self.assertNotIn(932, rows_changed,
                         "the row of an unrelated job was rebuilt")
        self.assertEqual(selections, [], "the selection was reset")
        self.assertEqual(watch.changes, 0, "Continue/Remove flickered")

    def test_history_retry_reacts_when_refresh_lands_between_press_and_release(self):
        running = self._job(941, "downloading")
        self.app.engine.links.save(self._job(942, "cancelled"))
        self.window.select_job(942)
        self.qt.processEvents()
        button = self.window.button("continue")
        self.assertTrue(button.isEnabled())
        with mock.patch.object(self.app.engine, "continue_job") as called:
            _press(button)
            self._progress(running)
            self.qt.processEvents()
            self.window.refresh()
            _release(button)
            self.qt.processEvents()
            self.assertEqual(called.call_count, 1)

if __name__ == "__main__":
    unittest.main()
