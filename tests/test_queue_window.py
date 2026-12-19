"""The one
list (no Downloads / History tabs), the queue panel and its gate, the Queue
column and the waiting words, Start now / Move to queue / Remove from
queue, and "Add to queue" in the Download file window. The real MainWindow
and the real queue book; nothing reaches a real site."""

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
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from helpers import sandbox_paths, sandboxed_xdg, stop_runners  # noqa: E402
import test_file_jobs  # noqa: E402
from test_file_jobs import FileJobCase  # noqa: E402
from test_pipeline import wait_for  # noqa: E402

_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


from PySide6.QtCore import QEvent, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QTabWidget  # noqa: E402

from app.context import App  # noqa: E402
from app.core import states  # noqa: E402
from app.core.queues import MAIN  # noqa: E402
from app.hls.capture import Capture  # noqa: E402
from app.ipc.server import ExtensionServer  # noqa: E402
from app.ui import view_model as vm  # noqa: E402
from app.ui.main_window import MainWindow  # noqa: E402


class QueueWindowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="hb-queuewin-")
        self.addCleanup(shutil.rmtree, self.work, True)
        sandbox_paths(self, cache=self.work, db=Path(self.work) / "history.db",
                      settings=Path(self.work) / "settings.json")
        self.app = App()
        self.addCleanup(stop_runners, self.app.engine)
        self.server = ExtensionServer(self.app, path=Path(self.work) / "s.sock")
        self.server.start()
        self.window = MainWindow(self.app, self.server)
        self.window.show()
        self.addCleanup(self._drop_window)
        self.notices = []
        notice = mock.patch.object(self.window, "_notice", side_effect=self.notices.append)
        notice.start()
        self.addCleanup(notice.stop)
        # Q6 guard: no test here ever reaches the real shutdown call
        from app.platform import power
        guard = mock.patch.object(power, "power_off",
                                  side_effect=AssertionError("the real power_off was reached"))
        guard.start()
        self.addCleanup(guard.stop)

    def _drop_window(self):
        self.server.stop()
        self.qt.processEvents()
        self.window.hide()
        self.window.deleteLater()
        self.qt.sendPostedEvents(None, QEvent.DeferredDelete)
        self.qt.processEvents()

    def earlier_row(self, jid, state="cancelled", queue_id=MAIN, pos=None, reason="recovered"):
        """A row of an earlier session (no live download stands for it)."""
        self.app.history.insert(jid, dict(
            title=f"Earlier {jid}", page_url="https://page.test/x",
            stream_url="https://cdn.test/a.m3u8", quality="720p", mode="full",
            start=None, end=None, exact=False, state=state, path="", size=0,
            tmp_dir="", segments_total=4, segments_done=1, keep=0))
        self.app.history.update(jid, state, reason=reason, queue_id=queue_id,
                                queue_pos=float(pos if pos is not None else jid))

    def waiting_job(self, title="Waiting"):
        """A download added to the (stopped) main queue: it waits for its turn."""
        job = self.app.create_job(
            stream_url="http://127.0.0.1:9/v.m3u8",
            capture=Capture(headers={"Referer": "https://page.test/x"}, user_agent="FF"),
            mode="full", start=None, end=None, exact=False, quality="720p", title=title,
            filename_base=title.lower(), out_dir=self.work, page_url="https://page.test/x",
            is_master=False)
        self.app.queues.place_new(job, by_hand=False, queue_id=MAIN)
        self.app.engine.submit(job, start=False)
        self.qt.processEvents()
        return job

    def cell(self, jid, column):
        model = self.window.table.model()
        row = self.window.job_row(jid)
        self.assertIsNotNone(row, f"row {jid} is not shown")
        col = list(self.window.jobs_model.COLUMNS).index(column)
        return model.index(row, col).data()

    def settled(self):
        self.app.queues.settle()
        self.window.refresh()

    # ---- the one list ----------------------------------------------------

    def test_one_list_holds_the_earlier_rows_and_the_live_ones_once(self):
        self.earlier_row(801)
        self.earlier_row(802, state="done", queue_id=None)
        job = self.waiting_job()
        self.window.refresh()
        self.assertEqual(self.window.findChildren(QTabWidget), [], "no Downloads/History tabs")
        ids = [self.window.jobs_proxy.job_id_at(r)
               for r in range(self.window.jobs_proxy.rowCount())]
        self.assertEqual(sorted(ids), sorted([801, 802, job.id]))

    def test_a_waiting_download_says_its_place_in_its_queue(self):
        self.earlier_row(801)
        job = self.waiting_job()
        self.window.refresh()
        self.assertEqual(self.cell(801, "Queue"), "Main queue #1")
        self.assertEqual(self.cell(job.id, "Queue"), "Main queue #2")
        self.assertEqual(self.cell(job.id, "Status"), "Waiting, #2 in Main queue.")

    # ---- the queue panel ---------------------------------------------------

    def test_choosing_a_queue_shows_only_its_members_in_queue_order(self):
        night = self.window.add_queue("Night")
        self.earlier_row(801, queue_id=night.id, pos=2)
        self.earlier_row(802, queue_id=night.id, pos=1)
        self.earlier_row(803)
        self.window.refresh()
        self.window.queue_panel.choose(night.id)
        proxy = self.window.jobs_proxy
        self.assertEqual([proxy.job_id_at(r) for r in range(proxy.rowCount())], [802, 801])
        texts = [self.window.queue_panel.list.item(i).text()
                 for i in range(self.window.queue_panel.list.count())]
        self.assertEqual(texts, ["All downloads (3)", "Main queue (1)", "Night (2)"])
        self.window.queue_panel.choose(None)
        self.assertEqual(proxy.rowCount(), 3)

    def test_the_queue_gate_refuses_what_is_off_with_its_reason(self):
        self.earlier_row(801, state="cancelled", reason="user_cancel")   # the user's own Cancel
        self.window.refresh()
        self.window.queue_panel.choose(MAIN)
        self.assertFalse(self.window.perform_queue(vm.START_QUEUE))
        self.assertFalse(self.window.perform_queue(vm.STOP_QUEUE))
        self.assertFalse(self.window.perform_queue(vm.DELETE_QUEUE))
        self.assertEqual(self.notices, ["Nothing to start in this queue.",
                                        "This queue is not running.",
                                        "The main queue cannot be deleted."])
        self.assertFalse(self.window.queue_panel.buttons[vm.START_QUEUE].isEnabled())
        self.assertFalse(self.app.queues.running(MAIN))

    def test_start_queue_runs_its_member_and_stop_queue_stops_it(self):
        job = self.waiting_job()
        self.window.refresh()
        self.window.queue_panel.choose(MAIN)
        self.assertTrue(self.window.queue_panel.buttons[vm.START_QUEUE].isEnabled())
        self.assertTrue(self.window.perform_queue(vm.START_QUEUE))
        self.app.queues.settle()
        self.assertTrue(wait_for(lambda: job.state != states.QUEUED
                                 or self.app.engine.runner_alive(job.id), 10))

    def test_deleting_a_queue_asks_first_and_moves_its_downloads_to_main(self):
        from PySide6.QtWidgets import QMessageBox
        night = self.window.add_queue("Night")
        self.earlier_row(801, queue_id=night.id, pos=1)
        self.window.refresh()
        self.window.queue_panel.choose(night.id)
        asked = []
        with mock.patch.object(QMessageBox, "question",
                               side_effect=lambda *a, **k: (asked.append(a[2]), QMessageBox.Yes)[1]):
            self.assertTrue(self.window.perform_queue(vm.DELETE_QUEUE))
        self.settled()
        self.assertIn("Move its 1 download to the main queue", asked[0])
        self.assertIsNone(self.app.queues.queue(night.id))
        self.assertEqual(self.cell(801, "Queue"), "Main queue #1")
        self.assertIsNone(self.window.queue_panel.current())

    def test_queue_settings_opens_the_queue_window_and_saves_it(self):
        # "Queue settings..." beside Start / Stop / Delete
        from app.ui.queue_dialog import QueueDialog
        night = self.window.add_queue("Night")
        self.assertTrue(self.window.queue_panel.buttons[vm.SETTINGS_QUEUE].isEnabled())
        self.assertTrue(self.window.perform_queue(vm.SETTINGS_QUEUE))
        dialogs = self.window.findChildren(QueueDialog)
        self.assertEqual(len(dialogs), 1)
        dialogs[0].name_edit.setText("Night owl")
        dialogs[0].running_check.setChecked(True)
        dialogs[0].running_spin.setValue(4)
        dialogs[0].accept()
        self.qt.processEvents()
        q = self.app.queues.queue(night.id)
        self.assertEqual((q.name, q.max_running), ("Night owl", 4))
        self.assertIn("Night owl saved.", self.notices)
        # the same queue again raises its open window instead of a second one
        self.assertTrue(self.window.perform_queue(vm.SETTINGS_QUEUE))
        self.assertTrue(self.window.perform_queue(vm.SETTINGS_QUEUE))
        self.assertEqual(len([d for d in self.window.findChildren(QueueDialog)
                              if d.isVisible()]), 1)

    def test_double_click_opens_a_finished_live_download_like_enter(self):
        # double-click read only the stored rows, so a
        # download that had just finished did not open
        from app.platform import reveal
        job = self.waiting_job("Done now")
        path = Path(self.work, "done-now.mp4")
        path.write_bytes(b"x")
        job.path, job.state = str(path), states.DONE
        self.window.refresh()
        self.window.select_job(job.id)
        opened = []
        with mock.patch.object(reveal, "open_file",
                               side_effect=lambda p: opened.append(Path(p))):
            self.window.table.doubleClicked.emit(self.window.table.currentIndex())
        self.assertEqual(opened, [path])

    def test_every_stopped_row_is_listed_however_many(self):
        # only keep_success + 50 rows were read, so the
        # oldest stopped rows of a long queue could not be seen or removed
        self.app.settings.keep_success = 0
        for jid in range(900, 1100):
            self.earlier_row(jid)
        self.settled()
        self.assertIsNotNone(self.window.job_row(900), "the oldest stopped row is hidden")
        self.assertEqual(self.window.jobs_model.rowCount(), 200)

    def test_a_users_action_is_one_log_line_without_the_link(self):
        # the transitions were logged, the user's own acts not
        job = self.waiting_job("Logged")
        with self.assertLogs("haulbay", "INFO") as logs:
            self.window.perform(vm.CANCEL, job.id)
        line = next(x for x in logs.output if "action " in x)
        self.assertIn(f"action cancel on job {job.id}", line)
        self.assertNotIn("http", line)

    def test_an_action_error_box_shows_no_link_token_and_no_class_name(self):
        # the box showed the raw exception text
        from PySide6.QtWidgets import QMessageBox
        job = self.waiting_job()
        shown = []
        boom = RuntimeError("could not open https://cdn.test/v.m3u8?token=SECRET99")
        with mock.patch.object(self.app.engine, "cancel", side_effect=boom), \
                mock.patch.object(self.app.engine, "request_cancel", side_effect=boom), \
                mock.patch.object(QMessageBox, "critical",
                                  side_effect=lambda *a, **k: shown.append(a[2])):
            self.window.perform(vm.CANCEL, job.id)
        self.assertEqual(len(shown), 1)
        self.assertNotIn("SECRET99", shown[0])
        self.assertNotIn("RuntimeError", shown[0])

    def test_a_new_place_in_the_chosen_queue_reorders_the_list_at_once(self):
        # a pause or a move inside one queue
        # changed "#" but the rows stayed in their old order
        a, b = self.waiting_job("First"), self.waiting_job("Second")
        self.window.queue_panel.choose(MAIN)
        self.settled()
        self.assertLess(self.window.job_row(a.id), self.window.job_row(b.id))
        a.queue_pos = b.queue_pos + 1.0          # it went behind (as a pause does)
        self.window.refresh()
        self.assertGreater(self.window.job_row(a.id), self.window.job_row(b.id))

    def test_ok_keeps_a_change_the_schedule_made_while_the_window_was_open(self):
        # OK saved the window's old copy and switched a one-time
        # schedule that had just run back on
        from dataclasses import replace

        from app.ui.queue_dialog import QueueDialog
        night = self.window.add_queue("Night")
        self.app.queues.save_queue(replace(night, enabled=True, start_at="2099-01-01T01:00"))
        self.assertTrue(self.window.perform_queue(vm.SETTINGS_QUEUE))
        dialog = self.window.findChildren(QueueDialog)[0]
        ran = replace(self.app.queues.queue(night.id), enabled=False, start_at=None)
        self.app.queues.save_queue(ran)              # the schedule ran meanwhile
        dialog.name_edit.setText("Night owl")        # the user changes only the name
        dialog.accept()
        self.qt.processEvents()
        q = self.app.queues.queue(night.id)
        self.assertEqual((q.name, q.enabled, q.start_at), ("Night owl", False, None))

    def test_the_row_hover_names_the_connections_it_uses(self):
        # a queue's own "Connections per download" shows on its rows
        job = self.waiting_job()
        q = self.app.queues.queue(MAIN)
        q.connections = 4
        self.app.queues.save_queue(q)
        self.window.refresh()
        model = self.window.table.model()
        col = list(self.window.jobs_model.COLUMNS).index("Speed")
        tip = model.index(self.window.job_row(job.id), col).data(Qt.ToolTipRole)
        self.assertIn("Uses 4 connections", tip)

    def test_a_schedule_note_reaches_the_status_line(self):
        self.app.signals.queue_note.emit("Night", "Started late: Haulbay was not running "
                                                  "(or the computer was asleep) at 01:00.")
        self.qt.processEvents()
        self.assertIn("Night: Started late", self.notices[-1])

    # ---- after-finish ----------------------------------------------------

    def finish(self, after, saved=2, failed=1):
        q = self.app.queues.queue(MAIN)
        q.after = after
        self.app.queues.save_queue(q)
        self.bubbles = []
        tray = mock.patch.object(self.window, "tray_show_message",
                                 side_effect=lambda t, m: self.bubbles.append(m))
        tray.start()
        self.addCleanup(tray.stop)
        self.app.signals.queue_finished.emit(MAIN, saved, failed)
        self.qt.processEvents()

    def countdowns(self):
        from app.ui.countdown_dialog import CountdownDialog
        return [d for d in self.window.findChildren(CountdownDialog) if d.isVisible()]

    def test_notify_me_is_one_summary_bubble_and_nothing_else(self):
        self.finish("notify")
        self.assertEqual(self.bubbles, ["Main queue finished: 2 saved, 1 failed."])
        self.assertEqual(self.countdowns(), [])

    def test_quit_counts_down_then_quits_and_the_choice_is_notify_again(self):
        quit_app = mock.patch.object(self.window, "quit_app")
        quitting = quit_app.start()
        self.addCleanup(quit_app.stop)
        self.finish("quit")
        self.assertEqual(self.app.queues.queue(MAIN).after, "notify")
        (countdown,) = self.countdowns()
        self.assertFalse(quitting.called)
        countdown.now_button.click()
        self.qt.processEvents()
        self.assertEqual(quitting.call_count, 1)

    def test_it_waits_for_a_running_download_and_a_new_one_cancels_the_countdown(self):
        job = self.waiting_job()
        job.state = states.DOWNLOADING
        release = threading.Event()
        self.addCleanup(release.set)
        runner = threading.Thread(target=release.wait, daemon=True)
        runner.start()
        self.app.engine.register(job, runner)
        self.finish("quit")
        self.assertEqual(self.countdowns(), [], "it waits while a download runs")
        self.assertIn("when the other downloads are done", self.notices[-1])
        job.state = states.DONE
        release.set()
        runner.join(2)
        self.app.signals.job_event.emit(job)
        self.qt.processEvents()
        (countdown,) = self.countdowns()
        other = self.waiting_job("Other")
        other.state = states.PREPARING
        self.app.signals.job_event.emit(other)
        self.qt.processEvents()
        self.assertEqual(self.countdowns(), [])
        self.assertIn("A download started", self.notices[-1])

    def test_progress_while_it_waits_keeps_one_look_again_timer(self):
        # every job event (progress too) armed another 2 s chain
        job = self.waiting_job()
        job.state = states.DOWNLOADING
        release = threading.Event()
        self.addCleanup(release.set)
        runner = threading.Thread(target=release.wait, daemon=True)
        runner.start()
        self.app.engine.register(job, runner)
        armed = []
        timer = mock.patch("app.ui.after_finish_flow.QTimer")
        timer.start().singleShot.side_effect = lambda ms, ctx, fn: armed.append(fn)
        self.addCleanup(timer.stop)
        self.finish("quit")
        for _ in range(20):
            self.app.signals.job_event.emit(job)
        self.qt.processEvents()
        self.assertEqual(len(armed), 1)
        armed.pop()()                  # it fires: it looks again and arms the next one
        self.assertEqual(len(armed), 1)
        self.assertEqual(self.countdowns(), [])

    def test_the_countdown_is_30_s_with_a_beep_a_flash_and_a_notification(self):
        # the popup may sit behind other windows on
        # Wayland, so it also flashes, beeps once and says so in the tray
        self.assertEqual(self.window.COUNTDOWN_SECONDS, 30)
        for choice, words in (("quit", "Closing Haulbay in 30 s"), ("shutdown", "Shutting down in 30 s")):
            with mock.patch("app.ui.after_finish_flow.QApplication.beep") as beep, \
                    mock.patch("app.ui.after_finish_flow.QApplication.alert") as alert, \
                    mock.patch("app.ui.after_finish_flow.power.power_off", return_value=(True, "")):
                self.finish(choice)
                (countdown,) = self.countdowns()
                self.assertEqual(beep.call_count, 1, choice)
                alert.assert_called_once_with(countdown)
                self.assertIn(f"{words}. Open Haulbay to cancel.", self.bubbles, choice)
                countdown.cancel_button.click()
                self.qt.processEvents()

    def test_cancel_quits_nothing_and_the_time_running_out_goes_ahead(self):
        quit_app = mock.patch.object(self.window, "quit_app")
        quitting = quit_app.start()
        self.addCleanup(quit_app.stop)
        self.finish("quit")
        (countdown,) = self.countdowns()
        countdown.cancel_button.click()
        self.qt.processEvents()
        self.assertFalse(quitting.called)
        self.assertEqual(self.app.queues.queue(MAIN).after, "notify")
        self.finish("quit")
        (countdown,) = self.countdowns()
        for _ in range(self.window.COUNTDOWN_SECONDS):
            countdown.tick()
        self.qt.processEvents()
        self.assertEqual(quitting.call_count, 1)

    def test_a_removed_download_does_not_leave_the_wait_stuck(self):
        # no job event comes for a removed row; the wait re-checks
        job = self.waiting_job()
        job.state = states.DOWNLOADING
        release = threading.Event()
        self.addCleanup(release.set)
        runner = threading.Thread(target=release.wait, daemon=True)
        runner.start()
        self.app.engine.register(job, runner)
        self.finish("quit")
        self.assertEqual(self.countdowns(), [])
        release.set()
        runner.join(2)
        self.assertTrue(wait_for(lambda: (self.qt.processEvents(), bool(self.countdowns()))[1],
                                 10), "the wait never ended")

    def test_a_second_finish_while_one_waits_is_told_and_reset(self):
        night = self.app.queues.create_queue("Night")
        night.after = "shutdown"
        self.app.queues.save_queue(night)
        self.finish("quit")
        self.app.signals.queue_finished.emit(night.id, 1, 0)
        self.qt.processEvents()
        self.assertEqual(len(self.countdowns()), 1)
        self.assertEqual(self.app.queues.queue(night.id).after, "notify")
        self.assertIn("already", self.notices[-1])

    def test_a_refused_shutdown_is_told_in_plain_words(self):
        from app.platform import power
        refused = (False, "Haulbay could not shut down the computer: "
                          "another program is blocking it.")
        with mock.patch.object(power, "power_off", return_value=refused) as off:
            self.finish("shutdown")
            (countdown,) = self.countdowns()
            countdown.now_button.click()
            self.qt.processEvents()
        self.assertEqual(off.call_count, 1)
        self.assertIn(refused[1], self.bubbles)
        self.assertIn(refused[1], self.notices)

    def test_a_retrys_own_run_never_asks_the_browser_for_a_link(self):
        # a retried run that meets an expired link
        # goes to "needs link"; the window must not ask Firefox for one. Here
        # the window's handler runs first (on this thread); it leaves the wait
        # to the queue thread, so the two never both end it (a refused
        # failed -> failed in the log)
        job = self.waiting_job()
        job.state = states.FAILED
        retries = self.app.queues.retries
        retries.failed(job.id, "The connection dropped (ProtocolError).", limit=3, now=0.0)
        self.assertEqual(retries.take_due(10_000.0), [job.id])
        with mock.patch.object(self.app, "ask_redetect") as ask, \
                mock.patch.object(self.app, "stop_redetect") as stop, \
                mock.patch.object(self.server, "has_clients", return_value=True), \
                mock.patch.object(self.app.engine, "has_capture", return_value=False):
            self.app.engine.continue_job(job.id)    # no usable link: it waits for one
            self.qt.processEvents()
            self.app.queues.settle()
        self.assertFalse(ask.called)
        self.assertFalse(stop.called, "the queue thread ends a retry's wait, not the window")
        self.assertEqual(job.state, states.FAILED)
        self.assertIn("expired", job.error)

    def test_a_retrys_wait_ends_even_when_the_queue_thread_runs_first(self):
        # the engine's runner starts the wait on a worker thread, so the queue
        # thread's state step can run before the window's handler; the retry's
        # mark must not be gone by then (it was flaky in the full suite)
        job = self.waiting_job()
        job.state = states.FAILED
        retries = self.app.queues.retries
        retries.failed(job.id, "The connection dropped (ProtocolError).", limit=3, now=0.0)
        self.assertEqual(retries.take_due(10_000.0), [job.id])
        with mock.patch.object(self.app, "ask_redetect") as ask, \
                mock.patch.object(self.server, "has_clients", return_value=True), \
                mock.patch.object(self.app.engine, "has_capture", return_value=False):
            # the retry's Continue finds no usable link: it waits for one
            runner = threading.Thread(target=self.app.engine.continue_job, args=(job.id,))
            runner.start()
            runner.join(5)
            self.app.queues.settle()        # the queue thread first, then the window
            self.qt.processEvents()
            self.app.queues.settle()
        self.assertFalse(ask.called)
        self.assertEqual(job.state, states.FAILED)
        self.assertIn("expired", job.error)
        self.assertFalse(retries.pending(job.id))
        self.assertFalse(retries.ours(job.id))

    # ---- the row's queue actions ---------------------------------------------

    def test_move_to_queue_and_remove_from_queue(self):
        night = self.window.add_queue("Night")
        self.earlier_row(801)
        self.window.refresh()
        with mock.patch.object(self.window, "_pick_queue", return_value=night.id):
            self.assertTrue(self.window.perform(vm.MOVE_TO_QUEUE, 801))
        self.settled()
        self.assertEqual(self.cell(801, "Queue"), "Night #1")
        self.assertTrue(self.window.perform(vm.REMOVE_FROM_QUEUE, 801))
        self.settled()
        self.assertIsNone(self.window.job_row(801))    # it left the Night view
        self.window.queue_panel.choose(None)
        self.assertEqual(self.cell(801, "Queue"), "")
        self.assertFalse(self.window.perform(vm.REMOVE_FROM_QUEUE, 801))
        self.assertEqual(self.notices[-1], "It is in no queue.")

    def test_start_now_runs_a_waiting_download_by_hand(self):
        job = self.waiting_job()
        self.window.refresh()
        self.window.select_job(job.id)
        self.assertTrue(self.window.button(vm.START_NOW).isEnabled())
        self.assertFalse(self.window.button(vm.PAUSE).isEnabled())
        self.assertTrue(self.window.perform(vm.START_NOW, job.id))
        self.app.queues.settle()
        self.assertTrue(job.by_hand)
        self.assertTrue(wait_for(lambda: job.state != states.QUEUED
                                 or self.app.engine.runner_alive(job.id), 10))
        self.assertFalse(self.app.queues.running(MAIN), "the queue itself stays stopped")


class AddToQueueTest(FileJobCase):
    """"Add to queue" is always
    beside Download and adds the download paused; a running queue starts it
    on its turn, Resume or Start queue otherwise."""
    window = test_file_jobs.FileWindowTest.window

    def open_window(self, running: bool):
        app, window = self.window()
        if running:
            # the main queue runs (as after Start queue); what it runs is not this test's
            patch = mock.patch.object(app.queues, "running", side_effect=lambda q: q == MAIN)
            patch.start()
            self.addCleanup(patch.stop)
        return app, window

    def add(self, window, press):
        from app.ui.file_dialog import FileDialog
        seen = []

        def shown(dialog):
            button = getattr(dialog, "queue_button", None)
            seen.append(button is not None)
            self.asked = len(self.site.requests)     # the look at the link is done
            (button.click() if press and button is not None else dialog.accept_with())

        with mock.patch.object(FileDialog, "show", shown):
            window.add_link(self.site.url("/f/movie.mp4"))
            self.assertTrue(wait_for(lambda: (self.qt.processEvents(), bool(seen))[1], 15))
        return seen[0]

    def file_jobs(self, app):
        self.qt.processEvents()
        return [j for j in app.engine.jobs() if j.kind == "file"]

    def test_download_beside_the_button_still_starts_at_once(self):
        app, window = self.open_window(running=False)
        self.assertTrue(self.add(window, press=False), "the button is always there")
        self.assertTrue(wait_for(lambda: bool(self.file_jobs(app)), 10))
        job = self.file_jobs(app)[0]
        self.assertTrue(job.by_hand)
        self.assertEqual(job.queue_id, MAIN)

    def test_add_to_queue_with_no_queue_running_adds_it_paused(self):
        app, window = self.open_window(running=False)
        self.assertTrue(self.add(window, press=True))
        self.assertTrue(wait_for(lambda: bool(self.file_jobs(app)), 10))
        job = self.file_jobs(app)[0]
        app.queues.settle()
        self.assertEqual((job.state, job.by_hand, job.queue_id),
                         (states.PAUSED, False, MAIN))
        self.assertFalse(app.engine.runner_alive(job.id))
        self.assertEqual(len(self.site.requests), self.asked, "nothing fetched while paused")
        self.assertNotIn("started now", window.status_label.text())
        # Resume on its row starts it by hand
        self.assertTrue(window.perform("resume", job.id, False))
        self.assertTrue(wait_for(lambda: job.state in states.RESTING
                                 or app.engine.runner_alive(job.id), 15))
        self.assertTrue(job.by_hand)

    def test_add_to_queue_in_a_running_queue_adds_it_paused_at_the_end(self):
        app, window = self.open_window(running=True)
        self.assertTrue(self.add(window, press=True))
        self.assertTrue(wait_for(lambda: bool(self.file_jobs(app)), 10))
        job = self.file_jobs(app)[0]
        app.queues.settle()
        self.assertEqual((job.state, job.by_hand, job.queue_id),
                         (states.PAUSED, False, MAIN))
        self.assertEqual(len(self.site.requests), self.asked, "nothing fetched while it waits")

    def test_a_running_queue_never_starts_it_before_it_is_paused(self):
        # review: the queue's thread may look at the line while the new
        # download is being written (before its paused step); it must not
        # take it then. After its paused step it is started on its turn.
        from app import file_jobs
        app, window = self.open_window(running=False)
        app.settings.max_running = 2            # one place stays free
        self.site.slow_delay = 0.05
        self.addCleanup(setattr, self.site, "slow_delay", 0.0)
        url = self.site.url("/slow/big.bin")
        busy = file_jobs.new_file_job(url, capture=file_jobs.capture_for(url),
                                      out_dir=self.base)
        app.engine.submit(busy, start=False, paused=True)
        app.queues.start_queue(MAIN)            # it starts the busy one
        app.queues.settle()
        self.assertTrue(wait_for(lambda: app.engine.runner_alive(busy.id), 10))
        starts, save = [], app.engine.links.save
        app.engine.set_test_hooks(on_start=lambda j: starts.append((j.id, j.reason)))
        self.addCleanup(app.engine.set_test_hooks)

        def save_then_look(j, **kw):        # the queue looks in the middle
            save(j, **kw)
            app.queues.add_waiting(MAIN)
            app.queues.settle()
        with mock.patch.object(app.engine.links, "save", side_effect=save_then_look):
            self.assertTrue(self.add(window, press=True))
        self.assertTrue(wait_for(lambda: len(self.file_jobs(app)) == 2, 10))
        added = next(j for j in self.file_jobs(app) if j.id != busy.id)
        app.queues.settle()
        early = [r for i, r in starts if i == added.id and r != "user_resume"]
        self.assertEqual(early, [], "the queue started it before its paused step")

    def test_with_several_queues_it_asks_which_among_all_of_them(self):
        app, window = self.open_window(running=False)
        night = app.queues.create_queue("Night")
        asked = []

        def pick(_parent, _title, _label, names, *_a):
            asked.append(list(names))
            return "Night", True
        with mock.patch("app.ui.queue_panel.QInputDialog.getItem", side_effect=pick):
            self.assertTrue(self.add(window, press=True))
        self.assertTrue(wait_for(lambda: bool(self.file_jobs(app)), 10))
        job = self.file_jobs(app)[0]
        self.assertEqual(len(asked), 1)
        self.assertIn("Night", asked[0])
        self.assertEqual(len(asked[0]), 2, "every queue, running or not")
        self.assertEqual((job.state, job.queue_id), (states.PAUSED, night.id))


if __name__ == "__main__":
    unittest.main()
