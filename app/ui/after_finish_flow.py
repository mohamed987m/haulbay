"""MainWindow's part of the after-finish actions.
The queue book reports a natural finish
(never a stop) through the bridge; this shows the summary bubble
 and, for Quit Haulbay or Shut down the computer, waits until no
other download runs, then counts down 30 s (on top, with a flash, a beep and a
notification; `countdown_dialog.py`). The choice is Notify me again
as soon as it is taken up. A download that starts cancels the
countdown. The rules are `core/after_finish.py`; the system call is
`platform/power.py`.
"""

from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from ..core import after_finish as af
from ..core import states
from ..platform import power
from . import countdown_dialog
from .countdown_dialog import CountdownDialog

_STARTED = frozenset({states.PREPARING, states.DOWNLOADING})


class AfterFinishMixin:
    COUNTDOWN_SECONDS = countdown_dialog.SECONDS
    RECHECK_MS = 2000       # a removed row sends no job event: the wait looks again

    def _connect_queue_signals(self) -> None:
        signals = self._app.signals
        signals.queue_note.connect(self._on_queue_note)
        # the book reports on its worker thread: through the bridge
        self._app.queues.on_finished.append(
            lambda q, saved, failed: signals.queue_finished.emit(q.id, saved, failed))
        signals.queue_finished.connect(self._on_queue_finished)
        self._app.queues.on_job_note.append(signals.job_event.emit)    # Q7 retry words
        self._after = None          # (choice, queue name) waiting to run
        self._after_told = False
        self._countdown = None
        self._recheck_armed = False     # one look-again timer at a time

    def _on_queue_finished(self, queue_id, saved: int, failed: int) -> None:
        book = self._app.queues
        q = book.queue(queue_id)
        name = q.name if q is not None else "A queue"
        text = af.summary(name, saved, failed)
        self.tray_show_message("Queue finished", text)
        self._notice(text)
        choice = af.action(q.after if q is not None else af.NOTIFY, headless=False)
        if choice == af.NOTIFY:
            return
        book.update_queue(q.id, af.reset)      # taken up: Notify me again
        if self._after is not None:
            self._notice(f"{name} finished too; Haulbay already waits to "
                         f"{'close' if self._after[0] == af.QUIT else 'shut down'}.")
            return
        self._after, self._after_told = (choice, name), False
        self._run_after()

    def _ask_quit(self) -> bool:
        """The user's own Quit (tray menu, closing the window without a tray):
        a save in progress (merging: join, trim, convert) is lost by a quit,
        so ask first. A stop by the system or
        another program (`quit_app`) is never asked. True: it quit."""
        engine = self._app.engine
        if (self.__dict__.get("_apply_state") == "installing"     # finishing: installed
                and not QApplication.instance().isSavingSession()):
            from .update_apply import QUIT_WAITS
            self._notice(QUIT_WAITS)
            return False
        saving = self._saving_now()
        # a quit already under way or the desktop ending its session: never asked
        if saving and not engine.closing and not QApplication.instance().isSavingSession():
            box = QMessageBox(QMessageBox.Warning, "Haulbay",
                              f"{saving} download is still being saved." if saving == 1
                              else f"{saving} downloads are still being saved.", parent=self)
            anyway = box.addButton("Quit anyway (the save is lost)", QMessageBox.DestructiveRole)
            box.setDefaultButton(box.addButton("Wait", QMessageBox.RejectRole))
            box.exec()
            if box.clickedButton() is not anyway:
                return False
        self._quit()
        return True

    def _saving_now(self) -> int:
        """Saves in progress (merging: join, trim, convert); never stopped by
        a Quit the user is asked about, nor by an update's restart."""
        engine = self._app.engine
        saving = sum(1 for j in engine.jobs()
                     if j.state == states.MERGING and engine.runner_alive(j.id))
        return saving + len(self.__dict__.get("_converting", ()))     # Convert to MP4 pressed

    def _running_downloads(self) -> int:
        engine = self._app.engine
        return sum(1 for j in engine.jobs()
                   if j.state in states.RUNNING and engine.runner_alive(j.id))

    def _run_after(self) -> None:
        if self._after is None or self._countdown is not None:
            return
        choice, name = self._after
        if af.must_wait(choice, self._running_downloads()):
            if not self._after_told:
                self._after_told = True
                self._notice(af.waiting_note(name, choice))
            if not self._recheck_armed:    # every job event comes here too
                self._recheck_armed = True
                QTimer.singleShot(self.RECHECK_MS, self, self._recheck)   # ends with the window
            return
        dialog = CountdownDialog(choice, name, self.COUNTDOWN_SECONDS, self)
        self._countdown = dialog
        dialog.finished.connect(
            lambda result: self._countdown_done(choice, result == QDialog.Accepted))
        dialog.show()
        # on Wayland the popup may sit behind other windows - flash
        # the taskbar (urgency on X11), beep once and say it in the tray too
        QApplication.alert(dialog)
        QApplication.beep()
        what = "Shutting down" if choice == af.SHUTDOWN else "Closing Haulbay"
        self.tray_show_message("Downloads complete",
                               f"{what} in {self.COUNTDOWN_SECONDS} s. Open Haulbay to cancel.")

    def _recheck(self) -> None:
        self._recheck_armed = False
        self._run_after()

    def _after_finish_job(self, job) -> None:
        """Every job event: a started download cancels the countdown; a
        finished one may let a waiting action run."""
        if self._countdown is not None and job.state in _STARTED:
            self._notice("A download started, so the countdown stopped.")
            self._countdown.reject()
        elif self._after is not None:
            self._run_after()

    def _countdown_done(self, choice: str, accepted: bool) -> None:
        if self._countdown is None:
            return
        self._countdown.deleteLater()
        self._countdown, self._after = None, None
        if not accepted:
            return
        if choice == af.QUIT:
            self.quit_app()
            return
        ok, why = power.power_off()    # the system then ends the session (SIGTERM: Quit)
        if not ok:
            self.tray_show_message("Shut down", why)
            self._notice(why)
