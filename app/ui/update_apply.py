"""The main window's side of an update that is downloaded and checked
: a bar at the top that cannot be closed and
a tray item, both "Restart to apply the update"; the restart never stops a
save (it waits), asks about running downloads (Restart when downloads finish
/ Restart now / Not now), checks the file once more and installs off the
window's thread. Failure leaves this version running and offers Open
download page. At start: the "updated" note and the ready file re-checked.
"""

from __future__ import annotations

import logging
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QMessageBox, QPushButton

from .. import __version__
from ..core import states
from ..platform import install_kind, paths, reveal, update_install
from ..support import updates
from .report_dialog import start_worker
from .update_flow import UpdateController

log = logging.getLogger("haulbay")

APPLY = "Restart to apply the update"
WAIT, NOW, NOT_NOW = "wait", "now", "not now"
PAUSED_NOTE = "Your downloads are paused; press Resume to continue them."
NOT_STARTED = "Haulbay was updated. Start it again from your applications menu."
BLOCKED = "A quit or a shutdown is under way, so the update is not applied now."
QUIT_WAITS = "An update is being installed. Quit again when it is done."


def ready_file(folder, kind: str | None, running: str = __version__):
    """(version, path, signed hash) of the ready update that still checks
    out AND is this install's file (the signature, a newer version, the hash,
    the expected name); else None and the folder is emptied."""
    ready = updates.ready_update(folder, running)
    if ready is None:
        return None
    if ready[1].name != install_kind.file_name(kind, ready[0]):
        updates.clear(folder)
        return None
    return ready


def work_folder(folder) -> Path:
    """Beside the checked folder, never in it: the unpacked archive, the
    setup's log and its `started` file would make the ready file fail its
    next check."""
    return Path(folder).parent / "update-work"


def install_ready(folder, kind: str | None, running: str = __version__) -> update_install.Outcome:
    """Checked again right before installing (plan 6.6), then this system's
    install (a package is checked once more by root, against the signed
    hash). Blocks: run off the window's thread. Never raises."""
    ready = ready_file(folder, kind, running)
    if ready is None:
        log.info("update: signature FAILED (before install)")
        return update_install.Outcome(False, updates.NOT_GENUINE, page=True)
    version, path, digest = ready
    outcome = None
    try:
        update_install.write_pending(version)
        work = work_folder(folder)
        paths.ensure_private_dir(work)
        if kind == "setup":
            outcome = update_install.start_setup(path, work)
        elif kind == "archive":
            outcome = update_install.install_archive(path, work, running)
        else:
            outcome = update_install.install_package(kind, path, running, digest)
    except Exception:  # noqa: BLE001 - reported in plain words below
        log.info("update: failed (could not run the install)")
    if outcome is None:
        outcome = update_install.Outcome(False, update_install.FAILED.format(v=running), page=True)
    if not outcome.ok:
        update_install.take_pending()          # nothing started: no note for the next start
    return outcome


def downloads_question(running: int, parent=None) -> tuple[QMessageBox, dict]:
    """Plan 6.4: the question when downloads are running; (box, {button: choice})."""
    # after the restart the row offers Continue, and an expired link Re-detect (checked by hand)
    if running == 1:
        what, it, each = "1 download is running.", "it", ""
    else:
        what, it, each = f"{running} downloads are running.", "them", " on each"
    box = QMessageBox(QMessageBox.Question, "Haulbay",
                      f"{what} A restart pauses {it}; after the restart, press Continue{each}. "
                      "If a site's link has expired by then, press Re-detect in browser.",
                      parent=parent)
    wait = box.addButton("Restart when downloads finish", QMessageBox.AcceptRole)
    now = box.addButton("Restart now", QMessageBox.DestructiveRole)
    later = box.addButton("Not now", QMessageBox.RejectRole)
    box.setDefaultButton(wait)
    return box, {wait: WAIT, now: NOW, later: NOT_NOW}


class UpdateApplyMixin:
    RECHECK_MS = 2000

    def _init_updates(self) -> None:
        """After the window and the tray exist (MainWindow.__init__)."""
        self.updates = UpdateController(self._app.settings, self)
        self._apply_state = None        # None | asking | waiting | installing | finishing
        self._apply_downloads = False   # also waits for the running downloads
        self.update_wait_box = None
        self.update_failure_box = None
        self._paused_for_update: list = []
        self.update_bar = QFrame()
        self.update_bar.setFrameShape(QFrame.StyledPanel)
        row = QHBoxLayout(self.update_bar)
        row.setContentsMargins(8, 4, 8, 4)
        self.update_label = QLabel()
        row.addWidget(self.update_label, 1)
        self.update_bar_button = QPushButton(APPLY)     # and no close button, by design
        self.update_bar_button.clicked.connect(self.apply_update)
        row.addWidget(self.update_bar_button)
        self.centralWidget().layout().insertWidget(0, self.update_bar)
        self.update_tray_action = QAction(APPLY, self)
        self.update_tray_action.triggered.connect(self.apply_update)
        menu = self.tray.contextMenu()
        menu.insertAction(menu.actions()[0], self.update_tray_action)
        self.updates.changed.connect(self._refresh_update_ui)
        self.updates.apply_requested.connect(self.apply_update)
        self._refresh_update_ui()
        self._after_update_start()

    def _update_kind(self):
        return self.updates.kind()

    def _after_update_start(self) -> None:
        """Plan 6.5/6.6 step 5: say once whether the last update finished;
        then the kept file is checked again (off the window's thread)."""
        version = update_install.take_pending()
        if version == __version__:
            self._notice(f"Haulbay was updated to {version}.")
            log.info("update: installed %s", version)
            updates.clear(self.updates.folder)
        elif version:
            self._notice(f"The update to {version} did not finish. Haulbay {__version__} "
                         "is still installed.")
        folder, kind = self.updates.folder, self._update_kind
        start_worker(lambda: ready_file(folder, kind()), self._ready_rechecked)

    def _ready_rechecked(self, result) -> None:
        if isinstance(result, tuple):
            self.updates.ready = result[:2]
            log.info("update: ready %s", result[0])
            self.updates.changed.emit()

    def _refresh_update_ui(self) -> None:
        ready = self.updates.ready
        self.update_bar.setVisible(ready is not None)
        self.update_tray_action.setVisible(ready is not None)
        if ready is not None:
            self.update_label.setText(f"Haulbay {ready[0]} is ready to install.")
            self.update_tray_action.setText(f"{APPLY} ({ready[0]})")
        busy = self._apply_state is not None
        self.updates.applying = busy        # no new download replaces the file meanwhile
        free = not busy and not self.updates.downloading    # a download empties the folder
        self.update_bar_button.setEnabled(free)
        self.update_tray_action.setEnabled(free)

    # ---- pressing "Restart to apply the update" (plan 6.4)
    def _quit_under_way(self) -> bool:
        """A Quit, a shutdown countdown or an after-finish action is running."""
        return (self._app.engine.closing or self.__dict__.get("_countdown") is not None
                or self.__dict__.get("_after") is not None)

    def apply_update(self) -> None:
        if (self.updates.ready is None or self._apply_state is not None
                or self.updates.downloading):
            return
        if self._quit_under_way():
            self._notice(BLOCKED)
            return
        running = self._update_downloads()
        self._apply_downloads = False
        if running:
            self._apply_state = "asking"        # a second press opens no second question
            self._refresh_update_ui()
            choice = self._ask_downloads(running)
            self._apply_state = None
            if choice == NOT_NOW or self._quit_under_way() or self.updates.ready is None:
                self._refresh_update_ui()
                return
            if choice == NOW:
                self._pause_for_update()
            self._apply_downloads = choice == WAIT
        self._apply_state = "waiting"
        self._refresh_update_ui()
        self._apply_when_free()

    def _update_downloads(self) -> int:
        """Downloads still fetching (a save is counted apart: never paused)."""
        engine = self._app.engine
        return sum(1 for j in engine.jobs() if j.state in states.RUNNING
                   and j.state != states.MERGING and engine.runner_alive(j.id))

    def _ask_downloads(self, running: int) -> str:
        box, choices = downloads_question(running, self)
        box.exec()
        return choices.get(box.clickedButton(), NOT_NOW)

    def _pause_for_update(self) -> None:
        engine = self._app.engine
        for job in engine.jobs():
            if (job.state in states.RUNNING and job.state != states.MERGING
                    and engine.runner_alive(job.id)):
                if self.perform("pause", job.id, history=False):   # the one gate
                    self._paused_for_update.append(job.id)

    def _apply_when_free(self) -> None:
        if self._apply_state != "waiting":
            return
        if self._quit_under_way():
            self.cancel_apply()
            return
        saving = self._saving_now()
        running = self._update_downloads() if self._apply_downloads else 0
        if saving or running:
            if self.update_wait_box is None:
                log.info("update: waiting for %d save(s) / %d download(s)", saving, running)
                what = ("the save in progress is finished" if not running
                        else "the downloads and saves are finished")
                self.update_wait_box = QMessageBox(QMessageBox.Information, "Haulbay",
                                              f"Haulbay restarts to update when {what}.",
                                              QMessageBox.Cancel, self)
                self.update_wait_box.rejected.connect(self.cancel_apply)
                self.update_wait_box.show()
            QTimer.singleShot(self.RECHECK_MS, self, self._apply_when_free)
            return
        self._close_apply_box()
        self._install_update()

    def _close_apply_box(self) -> None:
        box, self.update_wait_box = self.update_wait_box, None
        if box is not None:
            box.rejected.disconnect(self.cancel_apply)
            box.close()
            box.deleteLater()

    def cancel_apply(self) -> None:
        """Cancel while waiting: the bar stays; downloads paused for the
        restart continue."""
        if self._apply_state != "waiting":
            return
        self._apply_state = None
        self._close_apply_box()
        self._resume_paused()
        self._refresh_update_ui()

    def _resume_paused(self) -> None:
        ids, self._paused_for_update = self._paused_for_update, []
        for job_id in ids:
            job = self._app.engine.job(job_id)
            if job is not None and job.state == states.PAUSED:
                self.perform("resume", job_id, history=False)

    def _install_update(self) -> None:
        self._apply_state = "installing"
        self._refresh_update_ui()
        folder, kind = self.updates.folder, self._update_kind

        def job():
            k = kind()
            return k, install_ready(folder, k)
        start_worker(job, self._update_installed)

    def _update_installed(self, result) -> None:
        kind, outcome = result if isinstance(result, tuple) else (None, result)
        if isinstance(outcome, update_install.Outcome) and outcome.ok:
            self._installed_kind = kind
            self._apply_state = "finishing"
            self._finish_update()
            return
        if not isinstance(outcome, update_install.Outcome):
            outcome = update_install.Outcome(
                False, update_install.FAILED.format(v=__version__), page=True)
        self._apply_state = None
        if outcome.message in (updates.NOT_GENUINE,
                               update_install.CHANGED.format(v=__version__)):
            updates.clear(self.updates.folder)
            self.updates.ready = None       # the file is gone; the bar goes too
            self.updates.changed.emit()
        self._refresh_update_ui()
        text = outcome.message
        if self._paused_for_update:
            text += " " + PAUSED_NOTE
            self._paused_for_update = []
        self._show_update_failure(text, outcome.page)

    def _finish_update(self) -> None:
        """Installed: a save that began meanwhile is never stopped (plan
        6.4); then the new copy starts (Linux; on Windows the setup starts
        it) and this one quits."""
        if self._saving_now():
            log.info("update: installed; waiting for %d save(s)", self._saving_now())
            if self.update_wait_box is None:
                self.update_wait_box = QMessageBox(
                    QMessageBox.Information, "Haulbay", "Haulbay was updated and restarts "
                    "when the save in progress is finished.", QMessageBox.NoButton, self)
                self.update_wait_box.show()
            QTimer.singleShot(self.RECHECK_MS, self, self._finish_update)
            return
        box, self.update_wait_box = self.update_wait_box, None
        if box is not None:
            box.close()
            box.deleteLater()
        if self._installed_kind != "setup" and not update_install.relaunch():
            QMessageBox.information(self, "Haulbay", NOT_STARTED)
        self.quit_app()

    def _show_update_failure(self, text: str, page: bool) -> None:
        if self.update_failure_box is not None:
            self.update_failure_box.close()
        box = QMessageBox(QMessageBox.Warning, "Haulbay", text, QMessageBox.Close, self)
        box.setAttribute(Qt.WA_DeleteOnClose)
        box.destroyed.connect(self._failure_box_gone)
        if page and updates.page_url():
            box.addButton("Open download page", QMessageBox.ActionRole).clicked.connect(
                lambda: reveal.open_page(updates.page_url()))
        self.update_failure_box = box
        box.show()

    def _failure_box_gone(self) -> None:
        self.update_failure_box = None
