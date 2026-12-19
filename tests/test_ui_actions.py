"""Every button follows the selected row's real state and
every enabled button has an observable effect (real MainWindow, offscreen)."""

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

from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication

try:
    from PySide6.QtTest import QTest
except ImportError:  # PySide6 QtTest is a separate distro package
    QTest = None

from app.store import settings as cfg
from app.context import App
from app.hls.capture import Capture
from app.ipc.server import ExtensionServer
from app.ui import main_window as mw
from app.ui.main_window import MainWindow
from app.ui import view_model as vm

BTNS = ("pause", "cancel", "retry", "redetect", "open", "folder", "remove")
STATES_ACTIVE = ("queued", "preparing", "downloading", "merging")


class ActionsForTest(unittest.TestCase):
    """The window's actions come from the view model (old `actions_for`
    replaced; the full matrix is tests/test_view_model.py)."""

    @staticmethod
    def enabled(state, **kw):
        base = dict(job_id=1, state=state, live=True, has_link=True, file_exists=True,
                    # a runner of this session works on the live states
                    runner_alive=state in vm.states.RUNNING | {"paused", "cancelling"})
        base.update(kw)
        return {a.name for a in vm.actions_for(vm.RowFacts(**base)) if a.enabled}

    def test_live_states(self):
        # Remove needs a stopped row; Start over is in the Continue dialog
        # Move to queue on every row not saved or stopping
        for state in ("queued", "preparing", "downloading"):
            self.assertEqual(self.enabled(state), {"pause", "cancel", "move_to_queue"})
        self.assertEqual(self.enabled("paused"), {"resume", "cancel", "move_to_queue"})
        for state in ("failed", "cancelled"):
            self.assertEqual(self.enabled(state),
                             {"continue", "redetect", "remove", "move_to_queue"})

    def test_done_needs_a_real_file(self):
        self.assertEqual(self.enabled("done"), {"open_file", "open_folder", "remove"})
        self.assertEqual(self.enabled("done", live=False), {"open_file", "open_folder", "remove"})
        self.assertEqual(self.enabled("done", file_exists=False), {"remove"})

    def test_history_failed_needs_a_saved_link(self):
        self.assertEqual(self.enabled("failed", live=False),
                         {"continue", "redetect", "remove", "move_to_queue"})
        self.assertEqual(self.enabled("failed", live=False, has_link=False),
                         {"remove", "move_to_queue"})

    def test_nothing_selected_is_nothing(self):
        self.assertEqual(self.enabled("cancelling"), set())


class ActionsWindowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-actions-")
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))
        sandbox_paths(self, cache=self.work, db=Path(self.work) / "history.db", settings=Path(self.work) / "settings.json")
        self.app = App()
        self.server = ExtensionServer(self.app, path=Path(self.work) / "s.sock")
        self.server.start()
        self.addCleanup(self.server.stop)
        self.window = MainWindow(self.app, self.server)
        self.window.show()
        self.addCleanup(self._drop_window)

    def _drop_window(self):
        # delete the window so its delayed layout save (500 ms single-shot)
        # cannot fire in a later test and overwrite that test's settings
        self.server.stop()
        self.qt.processEvents()        # queued connection-status events
        self.window.hide()
        self.window.deleteLater()
        self.qt.sendPostedEvents(None, QEvent.DeferredDelete)
        self.qt.processEvents()

    def _submit(self, state, jid, path="", tmp="", error="", capture=True,
                runner=False):
        job = self.app.create_job(
            stream_url="http://127.0.0.1:1/v.m3u8",
            capture=Capture(headers={"Referer": "https://page.test/x"},
                            user_agent="FF", origin_host="127.0.0.1") if capture
            else Capture(),
            mode="full", start=None, end=None, exact=False, quality="720p",
            title=f"Job {jid}", filename_base=f"job-{jid}", out_dir=self.work,
            page_url="https://page.test/x", is_master=False)
        job.id = jid
        job.state = state
        job.path = path
        job.tmp_dir = tmp
        job.error = error
        self.app.engine.register(job, self._idle_runner() if runner else None)
        self.app.history.insert(jid, self.app.engine.history_row(job))
        self.app.history.update(jid, state, error=error or None)
        self.app.signals.job_event.emit(job)
        return job

    def _idle_runner(self):
        """A live thread standing in for the job's runner (resume and
        cancel act differently when no runner is alive)."""
        stop = threading.Event()
        t = threading.Thread(target=stop.wait, daemon=True)
        t.start()
        self.addCleanup(stop.set)
        return t

    def _select_live(self, jid):
        self.window.table.selectRow(self.window.job_row(jid))
        self.qt.processEvents()

    # the bottom button row is gone; the old button names map to the
    # view-model actions of the selected row (row buttons + context menu)
    OLD = {"pause": ("pause", "resume"), "cancel": ("cancel",), "retry": ("continue",),
           "redetect": ("redetect",), "open": ("open_file",),
           "folder": ("open_folder",), "remove": ("remove",)}

    def _selected(self):
        return self.window._selected()

    def _enabled(self):
        job_id, history = self._selected()
        if job_id is None:
            return set()
        return {old for old, names in self.OLD.items()
                if any(self.window.action_state(job_id, n, history).enabled for n in names)}

    def _assert_enabled(self, wanted):
        self.assertEqual(self._enabled(), set(wanted))

    def _reason(self, old):
        job_id, history = self._selected()
        return self.window.action_state(job_id, self.OLD[old][0], history).reason

    def _click(self, name):
        job_id, history = self._selected()
        for action in self.OLD[name]:
            if self.window.action_state(job_id, action, history).enabled:
                self.window.trigger(action)
                break
        self.qt.processEvents()

    def test_no_selection_disables_everything(self):
        self._assert_enabled(set())

    def test_active_rows_offer_pause_and_cancel(self):
        for i, state in enumerate(STATES_ACTIVE):
            self._submit(state, 700 + i, runner=True)   # a live runner
        for i, state in enumerate(STATES_ACTIVE):
            self._select_live(700 + i)
            # a running row is cancelled before Remove; merging
            # cannot be paused, nor cancelled
            self._assert_enabled(set() if state == "merging"
                                 else {"pause", "cancel"})
            self.assertEqual(self.window.button("pause").isEnabled(), state != "merging")

    def test_pause_works_for_every_active_state(self):
        # ffmpeg cannot be paused, so a merging job keeps merging
        for i, state in enumerate(STATES_ACTIVE):
            self._submit(state, 705 + i, runner=True)
        for i, state in enumerate(STATES_ACTIVE):
            self._select_live(705 + i)
            self._click("pause")
            want = "merging" if state == "merging" else "paused"
            self.assertEqual(self.app.engine.job(705 + i).state, want, state)

    def test_a_save_in_progress_is_never_cancelled_from_the_window(self):
        # a stopped save can destroy the downloaded file
        self._submit("merging", 712, runner=True)
        self._select_live(712)
        self.assertFalse(self.window.perform("cancel", 712, False))
        self.assertEqual(self.app.engine.job(712).state, "merging")

    def test_pause_then_resume(self):
        self._submit("downloading", 710, runner=True)
        self._select_live(710)
        self._click("pause")
        self.assertEqual(self.app.engine.job(710).state, "paused")
        self._assert_enabled({"pause", "cancel"})      # "pause" = the Resume button here
        self.assertTrue(self.window.button("resume").isEnabled())
        self._click("pause")
        self.assertEqual(self.app.engine.job(710).state, "downloading")

    def test_cancel_changes_state(self):
        self._submit("downloading", 720, runner=True)
        self._select_live(720)
        self._click("cancel")
        self.assertEqual(self.app.engine.job(720).state, "cancelling")

    def test_retry_changes_state(self):
        job = self._submit("failed", 730, error="expired")
        self._select_live(730)
        started = []
        job._capture_deadline = time.monotonic() + 60
        with mock.patch.object(self.app.engine, "_start", side_effect=started.append):
            self._click("retry")
        self.assertEqual(job.state, "queued")
        self.assertEqual(started, [job])

    def test_redetect_asks_for_the_selected_job(self):
        self._submit("failed", 740)
        self._select_live(740)
        asked = []
        with mock.patch.object(self.server, "has_clients", return_value=True), \
                mock.patch.object(self.app, "ask_redetect",
                                  side_effect=lambda jid, push: asked.append(jid)):
            self._click("redetect")
        self.assertEqual(asked, [740])

    def test_open_and_show_in_folder_use_the_real_path(self):
        path = os.path.join(self.work, "Video.mp4")
        Path(path).write_bytes(b"x")
        self._submit("done", 750, path=path)
        self._select_live(750)
        opened = []
        # Show in folder asks the file manager for the FILE
        with mock.patch.object(mw.reveal, "open_file",
                               side_effect=lambda p: opened.append(Path(p))), \
                mock.patch.object(mw.reveal, "show_in_folder",
                                  side_effect=lambda p: opened.append(("shown", Path(p)))):
            self._click("open")
            self._click("folder")
        self.assertEqual(opened, [Path(path), ("shown", Path(path))])

    def test_done_missing_file_disables_open_and_explains(self):
        self._submit("done", 760, path=os.path.join(self.work, "gone.mp4"))
        self._select_live(760)
        self._assert_enabled({"remove"})
        self.assertEqual(self._reason("open"), "The file was moved or deleted.")
        self.assertEqual(self._reason("folder"), "The file was moved or deleted.")

    def test_remove_deletes_row_and_kept_folder(self):
        tmp = Path(self.work) / "jobs" / "770-abc"
        tmp.mkdir(parents=True)
        (tmp / "resume.json").write_text("{}")
        self._submit("failed", 770, tmp=str(tmp))
        self._select_live(770)
        # Re-detect is offered also without the browser
        self._assert_enabled({"retry", "redetect", "remove"})
        self._click("remove")
        self.assertIsNone(self.app.engine.job(770))
        self.assertEqual(self.window.table.model().rowCount(), 0)
        self.assertFalse(tmp.exists())
        self._assert_enabled(set())

    def _history_row(self, jid, state, path="", tmp="", error=""):
        self.app.history.insert(jid, dict(
            title=f"Old {jid}", page_url="https://page.test/x",
            stream_url="https://cdn.test/a.m3u8", quality="720p",
            mode="full", start=None, end=None, exact=False, state=state,
            path=path, size=1024, tmp_dir=tmp, segments_total=4,
            segments_done=4, error=error or None, keep=0))
        self.app.history.update(jid, state, error=error or None)
        self.window.refresh()                 # earlier rows are in the one list
        self.window.select_job(jid)

    def _history_index(self, jid):
        rows = self.app.history.recent(self.app.settings.keep_success + 50)
        return next(i for i, r in enumerate(rows) if r["id"] == jid)

    def test_history_done_opens_file(self):
        path = os.path.join(self.work, "old.mp4")
        Path(path).write_bytes(b"x")
        self._history_row(780, "done", path=path)
        self._assert_enabled({"open", "folder", "remove"})
        opened = []
        with mock.patch.object(mw.reveal, "open_file",
                               side_effect=lambda p: opened.append(Path(p))):
            self._click("open")
        self.assertEqual(opened, [Path(path)])

    def test_history_failed_without_link_is_legacy(self):
        # a row with no saved link file started before
        # older versions; Re-detect cannot rebuild it, so it is no longer offered
        self._history_row(800, "failed")
        self._assert_enabled({"remove"})
        self.assertEqual(self._reason("retry"), vm.LEGACY_NOTE)
        self.assertEqual(self._reason("redetect"), vm.LEGACY_NOTE)

    def _save_link(self, jid):
        job = self.app.create_job(
            stream_url="http://127.0.0.1:1/v.m3u8",
            capture=Capture(headers={"Referer": "https://page.test/x"},
                            user_agent="FF", origin_host="127.0.0.1"),
            mode="full", start=None, end=None, exact=False, quality="720p",
            title=f"Old {jid}", filename_base=f"old-{jid}", out_dir=self.work,
            page_url="https://example.invalid/watch?v=abc123", is_master=False)
        job.id = jid
        self.app.engine.links.save(job)
        return job

    def test_legacy_history_row_disables_retry_and_redetect(self):
        self._history_row(801, "cancelled")
        self.assertNotIn("retry", self._enabled())
        self.assertNotIn("redetect", self._enabled())
        self.assertEqual(
            vm.LEGACY_NOTE,
            "Made with an older version - open the video page and download it again.")
        self.assertEqual(self._reason("retry"), vm.LEGACY_NOTE)
        self.assertEqual(self._reason("redetect"), vm.LEGACY_NOTE)

    def test_history_row_with_link_file_enables_both(self):
        self._save_link(802)
        self._history_row(802, "failed")
        with mock.patch.object(self.server, "has_clients", return_value=True):
            self._assert_enabled({"retry", "redetect", "remove"})
        self._assert_enabled({"retry", "redetect", "remove"})   # also offline

    def test_history_redetect_enters_the_same_waiting_flow(self):
        # needs a saved link file (legacy rows
        # without one no longer offer Re-detect)
        self._save_link(790)
        self._history_row(790, "failed")
        asked = []
        with mock.patch.object(self.server, "has_clients", return_value=True), \
                mock.patch.object(self.app, "ask_redetect",
                                  side_effect=lambda jid, push: asked.append(jid)):
            self._assert_enabled({"retry", "redetect", "remove"})
            self._click("redetect")
        self.assertEqual(asked, [790])
        job = self.app.engine.job(790)
        self.assertIsNotNone(job)
        self.assertEqual(job.state, "needs_link")

    def test_history_retry_uses_the_saved_link(self):
        job = self.app.create_job(
            stream_url="http://127.0.0.1:1/v.m3u8",
            capture=Capture(headers={"Referer": "https://page.test/x"},
                            user_agent="FF", origin_host="127.0.0.1"),
            mode="full", start=None, end=None, exact=False, quality="720p",
            title="Old 820", filename_base="old-820", out_dir=self.work,
            page_url="https://page.test/x", is_master=False)
        job.id = 820
        self.app.engine.links.save(job, remember=True)
        self._history_row(820, "failed")
        self.assertIsNone(self.app.engine.job(820))
        self._assert_enabled({"retry", "redetect", "remove"})   # also offline
        retried = []
        # the Retry button is Continue (renamed)
        with mock.patch.object(self.app.engine, "continue_job",
                               side_effect=lambda jid: retried.append(jid)):
            self._click("retry")
        self.assertEqual(retried, [820])
        adopted = self.app.engine.job(820)
        self.assertIsNotNone(adopted)
        self.assertTrue(self.app.engine.has_capture(adopted))

    # Retry and Re-detect for a new-style history row
    # use the saved FULL page URL (query included), never the scrubbed one

    FULL_PAGE = "https://example.invalid/watch?v=abc123"

    def test_history_redetect_asks_for_the_full_saved_page_url(self):
        self._save_link(830)
        self._history_row(830, "failed")
        self.assertNotIn("v=abc123", self.app.history.recent(50)[0]["page_url"] or "")
        pushed = []
        with mock.patch.object(self.server, "has_clients", return_value=True), \
                mock.patch.object(self.server, "push",
                                  side_effect=lambda msg: pushed.append(msg)):
            self._click("redetect")
        requests = [m for m in pushed if m.get("type") == "redetect.request"]
        self.assertEqual(len(requests), 1, pushed)
        self.assertEqual(requests[0]["page_url"], self.FULL_PAGE)

    def test_history_retry_keeps_the_full_saved_page_url(self):
        self._save_link(831)
        self._history_row(831, "failed")
        with mock.patch.object(self.app.engine, "_start", lambda job: None):
            self._click("retry")
        job = self.app.engine.job(831)
        self.assertEqual(job.stream.page_url, self.FULL_PAGE)
        # a refused retry escalates to waiting and asks the browser for this URL
        pushed = []
        self.app.ask_redetect(831, pushed.append)
        self.assertEqual(pushed[0]["page_url"], self.FULL_PAGE)

    def test_history_remove_deletes_row_folder_and_link(self):
        tmp = Path(self.work) / "jobs" / "810-abc"
        tmp.mkdir(parents=True)
        job = self.app.create_job(
            stream_url="http://127.0.0.1:1/v.m3u8",
            capture=Capture(headers={"Referer": "https://page.test/x"},
                            user_agent="FF", origin_host="127.0.0.1"),
            mode="full", start=None, end=None, exact=False, quality="720p",
            title="Old 810", filename_base="old-810", out_dir=self.work,
            page_url="https://page.test/x", is_master=False)
        job.id = 810
        self.app.engine.links.save(job, remember=True)
        self._history_row(810, "failed", tmp=str(tmp))
        self._click("remove")
        rows = self.app.history.recent(100)
        self.assertFalse(any(r["id"] == 810 for r in rows))
        self.assertFalse(tmp.exists())
        self.assertFalse(self.app.engine.links.exists(810))
        self.assertIsNone(self.window.job_row(810))


if __name__ == "__main__":
    unittest.main()
