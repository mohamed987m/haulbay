"""The "Send a report" window.

The user picks "I have a problem" or "Just helping improve Haulbay", reads
the exact text that would be sent, and presses Send, Save to a file or
Cancel. Opening the window sends nothing. The report is prepared and sent
off the UI thread; the text sent is the text in the preview.
"""

from __future__ import annotations

import logging
import os
import threading
import time

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication, QButtonGroup, QDialog, QHBoxLayout, QLabel, QPlainTextEdit,
    QPushButton, QRadioButton, QVBoxLayout,
)

from .. import logging_setup
from ..platform import paths, reveal
from ..support import gather, report, upload

log = logging.getLogger("haulbay")

CONSENT = ("This sends the report shown above to the Haulbay developer, over an "
           "encrypted connection. Haulbay has removed links, site names, file names, "
           "cookies, passwords, your name and your computer's name; the removal is "
           "automatic, so read it before you press Send. "
           "It is kept for 30 days and then deleted. Sending is your choice; "
           "Haulbay works the same if you don't. Nothing is sent until you press "
           "Send. PRIVACY.md in Haulbay's source says what happens to reports.")
PROBLEM_PROMPT = "What happened? What did you expect?"
FEEDBACK_PROMPT = ("Give us your feedback (optional): an idea, something you "
                   "liked, or something that bothered you.")
THANKS = ("Thank you. This helps us find problems before they reach anyone. "
          "You don't need to have a problem to send it.")
PREPARING = "Preparing the report…"
NOT_PREPARED = ("The report could not be prepared. Try again, or use Open logs "
                "folder in Settings and attach the log yourself.")
SENDING = "Sending…"

# a running worker must never be destroyed (Qt aborts): kept here until
# done, and joined at quit (join_report_workers, app/main.py)
_RUNNING: list = []
_RUNNING_LOCK = threading.Lock()


def running_workers() -> list:
    with _RUNNING_LOCK:
        return list(_RUNNING)


def _forget(worker) -> None:
    with _RUNNING_LOCK:
        if worker in _RUNNING:
            _RUNNING.remove(worker)


def join_report_workers(timeout_ms: int = 5000) -> None:
    """Call on app quit: waits for workers still preparing or sending, so Qt
    never destroys a running QThread. A send gives up after 20 s by itself."""
    deadline = time.monotonic() + timeout_ms / 1000
    for worker in running_workers():
        if worker.isRunning():
            worker.wait(max(100, int((deadline - time.monotonic()) * 1000)))


class _Worker(QThread):
    done = Signal(object)    # the job's result, or the exception it raised

    def __init__(self, job):
        super().__init__()
        self._job = job

    def run(self) -> None:
        try:
            result = self._job()
        except Exception as e:  # noqa: BLE001 - shown to the user in plain words
            result = e
        self.done.emit(result)


def start_worker(job, on_done) -> _Worker:
    """Run `job` off the window's thread, then `on_done(result or exception)`
    on it; kept in the joined-at-quit list (the update check uses it too)."""
    worker = _Worker(job)
    worker.done.connect(on_done)
    worker.finished.connect(lambda: _forget(worker))
    with _RUNNING_LOCK:
        _RUNNING.append(worker)
    worker.start()
    return worker


class ReportDialog(QDialog):
    def __init__(self, settings, parent=None, kind: str = "problem",
                 report_url: str | None = None, collect=None, send=None):
        super().__init__(parent)
        self.setWindowTitle("Send a report to the Haulbay developer")
        self.resize(720, 640)
        self._settings = settings
        self._url = upload.REPORT_URL if report_url is None else report_url
        self._collect = collect or gather.gather
        self._send = send or upload.send
        self._parts: dict | None = None
        self._report = ""
        self._report_id = ""
        self._sending = False
        self._sent = False
        self.ready = False

        layout = QVBoxLayout(self)
        self.problem_choice = QRadioButton("I have a problem")
        self.help_choice = QRadioButton("Just helping improve Haulbay")
        group = QButtonGroup(self)
        group.addButton(self.problem_choice)
        group.addButton(self.help_choice)
        (self.help_choice if kind == "help" else self.problem_choice).setChecked(True)
        layout.addWidget(self.problem_choice)
        layout.addWidget(self.help_choice)

        self.description = QPlainTextEdit()
        self.description.setMaximumHeight(110)
        layout.addWidget(self.description)
        self.thanks = QLabel(THANKS)
        self.thanks.setWordWrap(True)
        layout.addWidget(self.thanks)

        layout.addWidget(QLabel("This is exactly what will be sent:"))
        self.preview = QPlainTextEdit(PREPARING)
        self.preview.setReadOnly(True)
        layout.addWidget(self.preview, 1)

        self.consent = QLabel(CONSENT)
        self.consent.setWordWrap(True)
        layout.addWidget(self.consent)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.status)

        buttons = QHBoxLayout()
        self.copy_button = QPushButton("Copy the ID")
        self.copy_button.setVisible(False)
        self.copy_button.clicked.connect(self._copy_id)
        self.send_button = QPushButton("Send")
        self.send_button.clicked.connect(self._on_send)
        self.save_button = QPushButton("Save to a file")
        self.save_button.clicked.connect(self._on_save)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.clicked.connect(self.reject)
        buttons.addWidget(self.copy_button)
        buttons.addStretch(1)
        for b in (self.send_button, self.save_button, self.cancel_button):
            buttons.addWidget(b)
        layout.addLayout(buttons)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(300)
        self._timer.timeout.connect(self.rebuild_now)
        self.description.textChanged.connect(self._timer.start)
        self.problem_choice.toggled.connect(self._on_kind)

        self._on_kind()
        self._update_buttons()
        settings_now = self._settings
        collect_now = self._collect
        start_worker(lambda: collect_now(settings_now), self._on_gathered)

    # ---- building ------------------------------------------------------

    def kind(self) -> str:
        return "problem" if self.problem_choice.isChecked() else "help"

    def _on_kind(self, *_args) -> None:
        problem = self.kind() == "problem"
        self.description.setPlaceholderText(
            PROBLEM_PROMPT if problem else FEEDBACK_PROMPT)
        # Qt redraws the box only when the hint appears or goes, not when its words change
        self.description.viewport().update()
        self.thanks.setVisible(not problem)
        self.rebuild_now()

    def _on_gathered(self, result) -> None:
        if not isinstance(result, dict):
            log.warning("the report could not be prepared (%s)", type(result).__name__)
            self.preview.setPlainText("")
            self.status.setText(NOT_PREPARED)
        else:
            self._parts = result
            self.rebuild_now()
            self.ready = True
            if not self._url:
                self.status.setText(upload.NOT_SET_UP)
        self._update_buttons()

    def rebuild_now(self) -> None:
        """Build the report from the current choice and description and show
        it; Send and Save use exactly this text."""
        self._timer.stop()
        if self._parts is None or self._sending or self._sent:
            return      # during and after a send the report stays what was sent
        self._report = report.build_report(
            self.kind(), self.description.toPlainText(), self._parts.get("log_text", ""),
            self._parts.get("checks", ""), self._parts.get("versions", {}),
            self._settings, self._parts.get("size_records", ""))
        self.preview.setPlainText(self._report)

    def _update_buttons(self) -> None:
        idle = self.ready and not self._sending
        self.send_button.setEnabled(idle and bool(self._url) and not self._sent)
        self.save_button.setEnabled(idle)
        self.cancel_button.setEnabled(not self._sending)
        self.cancel_button.setText("Close" if self._sent else "Cancel")
        frozen = self._sending or self._sent
        for widget in (self.problem_choice, self.help_choice, self.description):
            widget.setEnabled(not frozen)

    # ---- the three ways out --------------------------------------------

    def _on_send(self) -> None:
        if not self.ready or self._sending or self._sent or not self._url:
            return
        self.rebuild_now()
        text, url, send = self._report, self._url, self._send
        self._sending = True
        self.status.setText(SENDING)
        self._update_buttons()
        start_worker(lambda: send(text, url=url), self._on_sent)

    def _on_sent(self, result) -> None:
        self._sending = False
        if isinstance(result, upload.Result) and result.ok:
            self._sent = True
            self._report_id = result.id
            self.status.setText(f"Sent. Report ID: {result.id}. Quote it if you write to "
                                "us about this, or to ask us to delete the report.")
            self.copy_button.setVisible(True)
            log.info("a report was sent")
        else:
            message = result.message if isinstance(result, upload.Result) else upload.SERVER_ERROR
            self.status.setText(message)
            log.info("a report was not sent (%s)", type(result).__name__)
        self._update_buttons()

    def _copy_id(self) -> None:
        QApplication.clipboard().setText(self._report_id)

    def _on_save(self) -> None:
        if not self.ready or self._sending:
            return
        self.rebuild_now()
        try:
            path = _save(self._report)
        except OSError as e:
            log.warning("the report could not be saved (%s)", type(e).__name__)
            self.status.setText("The report could not be saved in the logs folder. "
                                "Check the free space, then try again.")
            return
        self.status.setText("Saved in the logs folder. Attach the file to an e-mail "
                            "or an issue if you want to send it yourself.")
        reveal.show_in_folder(str(path))

    def reject(self) -> None:
        if self._sending:
            return          # a send in flight finishes first (20 s at most)
        super().reject()

    def closeEvent(self, event) -> None:
        if self._sending:
            event.ignore()
            return
        super().closeEvent(event)


def _save(text: str):
    """The report as a new private file in the logs folder; never overwrites."""
    folder = logging_setup.logs_dir()
    paths.ensure_private_dir(folder)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for n in range(1, 100):
        path = folder / (f"report-{stamp}.txt" if n == 1 else f"report-{stamp}-{n}.txt")
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            continue
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        return path
    raise FileExistsError("no free report file name")


def open_report(parent, settings, kind: str = "problem", existing=None) -> ReportDialog:
    """Open the window without blocking (the entry points' one call); a
    window already open is raised instead, so one report is sent once."""
    try:
        if existing is not None and existing.isVisible():
            existing.raise_()
            existing.activateWindow()
            return existing
    except RuntimeError:
        pass        # the old window's Qt object is gone
    dialog = ReportDialog(settings, parent, kind=kind)
    dialog.setModal(True)
    dialog.show()
    return dialog
