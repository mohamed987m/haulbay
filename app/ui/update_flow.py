"""Checking for and downloading a Haulbay update on screen:
the "A new update is available" window (the button's and
the automatic check's), "What's new" folded shut as plain text, Download
update with a progress bar and Cancel, and the automatic check's timers.

The work runs off the window's thread through report_dialog.start_worker
(joined at quit, app/main.py). Only `UpdateController` starts a check: from
Settings > About's button, the start-up check and the weekly timer."""

from __future__ import annotations

import logging
import threading
import time

from PySide6.QtCore import QObject, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QApplication, QDialog, QHBoxLayout, QLabel, QPlainTextEdit, QProgressBar,
    QPushButton, QToolButton, QVBoxLayout, QWidget,
)
from shiboken6 import isValid

from .. import __version__
from ..platform import install_kind, paths, reveal
from ..support import updates
from .report_dialog import start_worker

log = logging.getLogger("haulbay")

BUTTON = "button"
START_DELAY_MS = 30_000            # the start-up check, after the window is up
WEEK_TICK_MS = 6 * 3600 * 1000     # "once a week" looks again every 6 hours
WEEK_SECONDS = 7 * 86400
TITLE_NEWER = "A new update is available"


def updates_folder():
    return paths.cache_dir() / "updates"


class UpdateController(QObject):
    """The update state of this run: the newer version offered, the
    downloaded and checked one (`ready`), and the work under way."""

    changed = Signal()
    progress = Signal(int, int)
    download_finished = Signal(object)
    apply_requested = Signal()

    def __init__(self, settings, parent=None, check=None, download=None, kind=None,
                 folder=None):
        super().__init__(parent)
        self.settings = settings
        self._check = check or updates.check
        self._download = download or updates.download_update
        self.kind = kind or install_kind.kind     # how Haulbay is installed (6.1)
        self._folder = folder
        self.offer: updates.Check | None = None
        self.ready: tuple | None = None          # (version, path), plan 6.4
        self.checking = False
        self.downloading = False
        self.applying = False       # the window is applying the ready update
        self.dialog: UpdateDialog | None = None
        self._why = BUTTON
        self._widget = None
        self.cancel_event = threading.Event()
        self.start_timer: QTimer | None = None
        self.week_timer: QTimer | None = None
        self.now = time.time
        app = QApplication.instance()
        if app is not None:     # before main's 5 s join: a download stops at Quit
            app.aboutToQuit.connect(self.cancel_download)

    @property
    def folder(self):
        return self._folder if self._folder is not None else updates_folder()

    # ---- the check
    def check_now(self, widget=None, why: str = BUTTON) -> bool:
        """Start one check; False (nothing started) while one runs."""
        if self.checking:
            return False
        self.checking, self._why, self._widget = True, why, widget
        self.changed.emit()
        check = self._check
        start_worker(lambda: check(__version__, why=why), self._checked)
        return True

    def _checked(self, result) -> None:
        self.checking = False
        if not isinstance(result, updates.Check):     # never a traceback on screen
            log.info("update check: %s", type(result).__name__)
            result = updates.Check(updates.BAD_ANSWER, updates.MESSAGES[updates.BAD_ANSWER])
        if result.outcome == updates.NEWER:
            self.offer = result
        self.changed.emit()
        if self._why == BUTTON:
            widget = self._widget
            if widget is not None and (not isValid(widget) or not widget.isVisible()):
                return                                # its window has closed
            self.show_result(result, parent=widget)
        elif (result.outcome == updates.NEWER
              and result.version != self.settings.update_cancelled
              and not self._dialog_open()):          # never over a window being read
            self.show_result(result, automatic=True)

    def _dialog_open(self) -> bool:
        return self.dialog is not None and isValid(self.dialog) and self.dialog.isVisible()

    def show_result(self, result, parent=None, automatic: bool = False) -> "UpdateDialog":
        if result.outcome == updates.NEWER:
            self.offer = result
        if self.dialog is not None and isValid(self.dialog) and self.downloading:
            self.dialog.show()
            self.dialog.raise_()
            self.dialog.activateWindow()
            return self.dialog
        if self.dialog is not None and isValid(self.dialog):
            self.dialog.close()
            self.dialog.deleteLater()           # one window at a time, never piling up
        if parent is None and isinstance(self.parent(), QWidget):
            parent = self.parent()
        self.dialog = UpdateDialog(self, result, automatic, parent)
        self.dialog.show()
        self.dialog.raise_()
        self.dialog.activateWindow()
        if automatic:
            QApplication.alert(self.dialog)
        return self.dialog

    # ---- Download update (step 1, plan 6.3)
    def start_download(self) -> bool:
        """Start Download update for the offered version; False when there
        is none or one runs. The answer comes through `download_finished`."""
        offer = self.offer
        if offer is None or self.downloading or self.applying:
            return False
        self.downloading = True
        self.ready = None               # the download empties the folder of the old one
        self._downloading_version = offer.version     # a later check never changes it
        self.cancel_event.clear()
        self.changed.emit()
        download, folder, cancel, kind = self._download, self.folder, self.cancel_event, self.kind

        def job():
            name = install_kind.file_name(kind(), offer.version)   # runs dpkg-query & co.
            if name is None:
                return updates.Download(False, install_kind.FROM_SOURCE)
            if name not in offer.assets:
                return updates.Download(False, f"{offer.message} Install it from the "
                                               "download page.")
            size, digest = offer.assets[name]
            return download(updates.RELEASES_REPO, offer.version, name, size, digest, folder,
                            cancel=cancel, progress=self.progress.emit)

        start_worker(job, self._downloaded)
        return True

    def cancel_download(self) -> None:
        self.cancel_event.set()

    def _downloaded(self, result) -> None:
        self.downloading = False
        if not isinstance(result, updates.Download):
            result = updates.Download(False, updates.DOWNLOAD_FAILED)
        if result.ok:
            self.ready = (self._downloading_version, result.path)
        self.changed.emit()
        self.download_finished.emit(result)

    # ---- the automatic check (plan 3.6)
    def start_auto(self) -> None:
        """Arm the start-up check and the weekly look; each does nothing
        while the switch is off."""
        if self.start_timer is not None:
            return
        self.start_timer = QTimer(self)
        self.start_timer.setSingleShot(True)
        self.start_timer.setInterval(START_DELAY_MS)
        self.start_timer.timeout.connect(lambda: self.auto_tick(first=True))
        self.start_timer.start()
        self.week_timer = QTimer(self)
        self.week_timer.setInterval(WEEK_TICK_MS)
        self.week_timer.timeout.connect(lambda: self.auto_tick(first=False))
        self.week_timer.start()

    def auto_tick(self, first: bool) -> None:
        s = self.settings
        if not s.update_auto:
            return
        if s.update_when == "start":
            if first:
                self.check_now(None, why="start-up")
            return
        now = self.now()
        if 0 <= now - s.update_last < WEEK_SECONDS:      # a clock set back checks too
            return
        s.update_last = now
        s.save(automatic=True)
        self.check_now(None, why="weekly")


class UpdateDialog(QDialog):
    """One check's answer (plan 3.3); for a newer version Update / Cancel,
    "What's new" and Open download page; Update downloads in place."""

    def __init__(self, controller: UpdateController, result, automatic: bool, parent=None):
        super().__init__(parent)
        self._controller = controller
        self._result = result
        self._automatic = automatic
        newer = result.outcome == updates.NEWER
        self.setWindowTitle(TITLE_NEWER if newer else "Haulbay - Updates")
        layout = QVBoxLayout(self)
        self.message = QLabel(result.message)
        self.message.setTextFormat(Qt.PlainText)
        self.message.setWordWrap(True)
        layout.addWidget(self.message)

        self.notes_button = QToolButton()
        self.notes_button.setText("What's new")
        self.notes_button.setCheckable(True)
        self.notes_button.setArrowType(Qt.RightArrow)
        self.notes_button.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.notes_button.setAutoRaise(True)
        self.notes = QPlainTextEdit()
        self.notes.setReadOnly(True)
        self.notes.setPlainText(result.notes)      # cleaned by updates.clean_notes
        self.notes.hide()
        self.notes_button.toggled.connect(self._fold)
        self.notes_button.setVisible(newer and bool(result.notes))
        layout.addWidget(self.notes_button)
        layout.addWidget(self.notes, 1)

        self.bar = QProgressBar()
        self.bar.hide()
        layout.addWidget(self.bar)

        row = QHBoxLayout()
        self.page_button = QPushButton("Open download page")
        self.page_button.setFlat(True)
        self.page_button.clicked.connect(self._open_page)
        row.addWidget(self.page_button)
        row.addStretch(1)
        self.update_button = QPushButton("Update")
        self.update_button.clicked.connect(self.start_update)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.clicked.connect(self._cancel)
        self.close_button = QPushButton("Close")
        self.close_button.clicked.connect(self.accept)
        for button in (self.update_button, self.cancel_button, self.close_button):
            row.addWidget(button)
        layout.addLayout(row)
        self.update_button.setVisible(newer)
        self.cancel_button.setVisible(newer)
        self.close_button.setVisible(not newer)
        self.page_button.setVisible(result.outcome in updates.OFFER_PAGE)
        (self.update_button if newer else self.close_button).setDefault(True)
        controller.progress.connect(self._on_progress)
        controller.download_finished.connect(self._on_downloaded)
        self.resize(460, 160)

    def _fold(self, open_: bool) -> None:
        self.notes.setVisible(open_)
        self.notes_button.setArrowType(Qt.DownArrow if open_ else Qt.RightArrow)

    def _open_page(self) -> None:
        url = updates.page_url()
        if url:
            reveal.open_page(url)

    def _finish(self, text: str, page: bool) -> None:
        self.message.setText(text)
        self.bar.hide()
        self.update_button.hide()
        self.cancel_button.hide()
        self.close_button.show()
        self.close_button.setDefault(True)
        self.page_button.setVisible(page)

    def start_update(self) -> None:
        """Update (= Download update): nothing is installed here."""
        if not self._controller.start_download():
            return
        self.message.setText(f"Downloading Haulbay {self._result.version}…")
        self.update_button.hide()
        self.bar.setRange(0, 0)
        self.bar.show()

    def _cancel(self) -> None:
        if self._controller.downloading:
            self._controller.cancel_download()      # the window says so when it stops
            return
        self.reject()

    def reject(self) -> None:
        """Cancel, Escape or the window's X: on the automatic pop-up this
        version is not shown by the automatic check again (the button still
        shows it); a running download keeps going and the window comes back
        from About."""
        if (self._automatic and self._result.outcome == updates.NEWER
                and not self._controller.downloading and self._controller.ready is None):
            settings = self._controller.settings
            settings.update_cancelled = self._result.version
            settings.save(automatic=True)
        super().reject()

    def _on_progress(self, done: int, total: int) -> None:
        self.bar.setRange(0, max(total, 1))
        self.bar.setValue(min(done, total))

    def _on_downloaded(self, result) -> None:
        self._finish(result.message, page=not result.ok)
