"""Main window: Downloads and History
tabs over in-place table models, per-row action buttons and a context menu
whose disabled items say why, three connection indicators where the live
connection wins, a status line derived from the job states, keyboard
shortcuts, the tray (FR-011) and the page-link entry.

Every decision about what is shown or allowed comes from the pure view
model (`view_model.py`); no code writes free text into the status line that
outlives its cause."""

from __future__ import annotations

import logging
import time
import traceback

from PySide6.QtCore import QEvent, QTimer, Qt, Signal, QObject
from PySide6.QtGui import QAction, QShortcut
from PySide6.QtWidgets import (QApplication, QHBoxLayout, QLabel, QLineEdit,
    QMainWindow, QMenu, QMessageBox, QPushButton, QSystemTrayIcon,
    QVBoxLayout, QWidget)

from ..browser_info import BrowserInfo
from ..core import lifecycle, states
from ..platform import foreground, reveal
from ..context import DetectionRequest, DetectedStream
from . import view_model as vm
from .dialogs import DownloadDialog
from .format import display_text
from .icon import make_icon
from . import layout as fit
from . import theme
from .jobs_model import JOB_COLUMNS, JobsModel, JobsProxy
from .queue_panel import QueuePanel, QueuesMixin, add_queue_button
from .settings import SettingsDialog
from .update_apply import UpdateApplyMixin
from .window_tables import TablesMixin, DEFAULT_SORT
from .window_selection import SelectionMixin
from .window_flow import FlowMixin
from .window_convert import ConvertMixin

log = logging.getLogger("haulbay")

# Progress-only job events redraw at most this often; a state change at once
# (flicker fix; kept on the models)
RENDER_COALESCE_MS = 250
MIN_SIZE = (760, 420)
# the sort keys a saved setting may name: every column label, lower case
SORT_KEYS = {c.lower() for c in JOB_COLUMNS}
# sort keys saved by the batch-4 window
OLD_SORT_KEYS = {"last_attempt": "added", "state": "status", "title": "name",
                 "left": "eta"}


class _PageBridge(QObject):
    result = Signal(dict)


class MainWindow(TablesMixin, SelectionMixin, FlowMixin, QueuesMixin, ConvertMixin,
                 UpdateApplyMixin, QMainWindow):
    def __init__(self, app, server):
        super().__init__()
        self._app = app
        self._server = server
        # the saved theme for the whole app (main.py builds no
        # palette); Settings applies a new choice on OK
        theme.apply(getattr(app.settings, "theme", theme.SYSTEM))
        self._dismissed: set[int] = set()
        self._places: dict | None = None       # job id -> queue place, last render
        self._row_state: dict[int, str] = {}
        self._history_rows: dict[int, dict] = {}
        self._button_state: dict[str, tuple] = {}   # what each button shows now
        self._stopping: set[int] = set()      # Continue refused: old run stopping
        self._ask_when_connected: set[int] = set()
        self._was_connected = False
        self._notices = vm.Notices(clock=time.monotonic)
        self._windows: dict = {}     # the open confirm windows
        self._render_timer = QTimer(self)
        self._render_timer.setSingleShot(True)
        self._render_timer.setInterval(RENDER_COALESCE_MS)
        self._render_timer.timeout.connect(self._render_jobs)
        self.render_count = 0                  # test hook: model refreshes
        key = str(getattr(app.settings, "sort_key", DEFAULT_SORT[0]) or "")
        key = OLD_SORT_KEYS.get(key, key)
        self._sort_key = key if key in SORT_KEYS else DEFAULT_SORT[0]
        self._sort_desc = bool(getattr(app.settings, "sort_desc", DEFAULT_SORT[1]))
        # a child of the window: deleted with it on the GUI thread,
        # never by the page probe thread that holds it
        self._page_bridge = _PageBridge(self)
        self._page_bridge.result.connect(self._on_page_result)
        self._browser_info = BrowserInfo()
        self.setWindowTitle("Haulbay")
        self.resize(1020, 560)
        self.setWindowIcon(make_icon())

        app.signals.detect_requested.connect(self._on_detect_request)
        app.signals.job_event.connect(self._on_job_event)
        app.signals.browser_status_changed.connect(self._refresh_browser_status)
        app.signals.waiting_for_browser.connect(self._on_waiting_for_browser)
        # a second launch asks for the window (through the bridge)
        app.signals.focus_requested.connect(self._restore_window)
        app.signals.file_requested.connect(self._on_file_request)
        app.signals.page_requested.connect(self.page_from_browser)   # the page's button
        app.signals.resume_ready.connect(self._on_resume_ready)
        app.signals.redetect_problem.connect(self._on_redetect_problem)
        app.signals.kept_scanned.connect(self._refresh_history)
        app.signals.converted.connect(self._on_converted)
        self._connect_queue_signals()

        self._last_resume_dialog = None
        self._build_ui()
        self._build_tray()
        self._init_updates()        # bar, tray item, re-check
        self._refresh_browser_status()
        self._render_jobs()
        self._refresh_history()
        self._browser_timer = QTimer(self)
        self._browser_timer.timeout.connect(self._refresh_browser_status)
        self._browser_timer.start(2000)
        self._waiting_timer = QTimer(self)
        self._waiting_timer.timeout.connect(self._tick_waiting)
        self._waiting_timer.start(1000)

    # ---- ui ----------------------------------------------------------------

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(8, 8, 8, 8)

        bar = QHBoxLayout()
        # one button instead of the address line
        add_btn = QPushButton("&Add link")
        add_btn.setToolTip("Download from any address: a file, a video page or a playlist (Ctrl+N)")
        add_btn.clicked.connect(self._add_link)
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Filter by name")
        self.filter_edit.setAccessibleName("Filter by name")
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.textChanged.connect(self._apply_filter)
        s_btn = QPushButton("&Settings")
        s_btn.clicked.connect(self._open_settings)
        bar.addWidget(add_btn)
        bar.addWidget(self.filter_edit, 2)
        bar.addWidget(s_btn)
        layout.addLayout(bar)

        pills = QHBoxLayout()
        self.app_pill = QLabel("App: running")
        self.browser_pill = QLabel("")
        self.extension_pill = QLabel("")
        for pill in (self.app_pill, self.browser_pill, self.extension_pill):
            pill.setObjectName("connection-pill")
            pill.setAccessibleName(pill.text() or "connection")
            pills.addWidget(pill)
        pills.addStretch(1)
        layout.addLayout(pills)
        self.connection_explain = QLabel("")
        self.connection_explain.setWordWrap(True)
        layout.addWidget(self.connection_explain)
        # kept name: tests and the doctor wording read the browser line here
        self.browser_label = self.extension_pill

        # one list of every download (no Downloads/History tabs)
        downloads = QWidget()
        dl = QVBoxLayout(downloads)
        dl.setContentsMargins(0, 0, 0, 0)
        self.empty_label = QLabel(
            "No downloads yet.\n1. Open Firefox and play a video.\n"
            "2. Press the Download button that appears on the video.\n"
            "3. Choose the whole video or a part, then press Download.")
        self.empty_label.setAlignment(Qt.AlignCenter)
        dl.addWidget(self.empty_label)
        self.jobs_model = JobsModel(self)
        self.jobs_proxy = JobsProxy(self)
        self.jobs_proxy.setSourceModel(self.jobs_model)
        self.table = self._make_view(self.jobs_proxy, "jobs", history=False)
        self.table.doubleClicked.connect(self._open_history_item)
        dl.addWidget(self.table)
        self.list_area = downloads
        # the queues left of the list filter it
        self.queue_panel = QueuePanel(self)
        self.queue_panel.chosen.connect(self._choose_queue)
        self.queue_panel.action.connect(self.perform_queue)
        self.queue_panel.new_queue.connect(self._new_queue)
        middle = QHBoxLayout()
        middle.addWidget(self.queue_panel)
        middle.addWidget(downloads, 1)
        layout.addLayout(middle, 1)

        # the bottom action row: always visible, enabled only
        # from view_model.actions_for(the selected row of the ACTIVE tab)
        actions_row = QHBoxLayout()
        self.buttons: dict[str, QPushButton] = {}
        for name in vm.ACTIONS:
            button = QPushButton(vm.LABELS[name])
            button.setAccessibleName(vm.LABELS[name])
            button.setEnabled(False)
            button.clicked.connect(lambda _c=False, n=name: self._button_clicked(n))
            actions_row.addWidget(button)
            self.buttons[name] = button
        actions_row.addStretch(1)
        layout.addLayout(actions_row)

        self.status = self.statusBar()
        self.status_label = QLabel("")
        self.status_label.setObjectName("status-line")
        self.status_label.setWordWrap(True)
        self.status.addWidget(self.status_label, 1)
        # never smaller than MIN_SIZE, never narrower than the
        # bottom button row needs at the current font
        fit.fit_main_min_size(self, MIN_SIZE)
        self._apply_sort()
        self._build_shortcuts()

    # ---- column layout and sorting (settings column_widths / column_order) ----


    # ---- rows and their buttons ----------------------------------------------

    def _on_job_event(self, job) -> None:
        if job.id in self._dismissed:
            return
        prev = self._row_state.get(job.id)
        if job.state == states.DONE and prev != states.DONE:
            self.tray_show_message("Download finished", job.name)
        if job.state == states.FAILED and prev != states.FAILED:
            self.tray_show_message(
                "Download failed",
                display_text(job.error).splitlines()[0] if job.error else job.name)
        changed = prev != job.state or self.jobs_model.row_of(job.id) is None
        self._row_state[job.id] = job.state
        self._after_finish_job(job)
        if changed:
            self._stopping.discard(job.id)
            # the stored rows follow EVERY state change; only
            # the rows whose facts changed are updated
            self._refresh_history()
        elif not self._render_timer.isActive():
            # progress only: one redraw per RENDER_COALESCE_MS at most; the
            # timer is not restarted while pending, so it always fires
            self._render_timer.start()

    # ---- status line and connection indicators ------------------------------------

    # ---- selection, context menu and actions ----------------------------------------

    def perform(self, name: str, job_id=None, history: bool | None = None) -> bool:
        """The ONE gate of every job action: buttons, menu,
        shortcuts and hooks. The job's CURRENT state is checked again; a
        disabled action is refused with one notice and reaches nothing.
        True when it ran. `history`: a stored row (None: no live job)."""
        if job_id is None:
            job_id, history = self._selected()
        if job_id is None:
            self._notice("Select a download first.")
            return False
        if history is None:
            history = self._app.engine.job(job_id) is None
        history = bool(history)
        facts = self._facts_for(job_id, history)
        if facts is None or name not in vm.ACTIONS:
            self._notice("That download is not in the list any more.")
            return False
        act = vm.action(facts, name)
        if not act.enabled:
            self._notice(act.reason)
            return False
        log.info("action %s on job %s", name, job_id)   # the user's acts
        try:
            self._run_action(name, job_id, history, facts)
        except Exception as e:  # noqa: BLE001 - reported to the user
            self._report_slot_error(vm.LABELS[name].lower(), e)
        self._render_jobs()
        if history or name in (vm.REMOVE, vm.CONTINUE, vm.REDETECT):
            self._refresh_history()
        self._update_buttons()
        return True

    def _job_for(self, job_id, history: bool):
        job = self._app.engine.job(job_id)
        if job is None and history:
            row = self._history_rows.get(job_id)
            if row is not None:
                job = self._app.engine.adopt_history(row)
                self._dismissed.discard(job.id)
        return job

    def _run_action(self, name: str, job_id, history: bool, facts) -> None:
        engine = self._app.engine
        if name in (vm.START_NOW, vm.MOVE_TO_QUEUE, vm.REMOVE_FROM_QUEUE):
            self._run_queue_action(name, job_id, facts)
        elif name == vm.PAUSE:
            engine.pause(job_id)
        elif name == vm.RESUME:
            engine.resume(job_id)
        elif name == vm.CANCEL:
            job = engine.job(job_id)
            if job is not None and job.state == states.NEEDS_LINK:
                self._app.stop_redetect(
                    job.id, self._server.push,
                    "Stopped waiting for the browser. The kept parts are ready "
                    "for Continue whenever you open the page again.", state="cancelled")
                self._ask_when_connected.discard(job.id)
            else:
                engine.cancel(job_id)
        elif name == vm.CONTINUE:
            job = self._job_for(job_id, history)
            if job is None:
                return
            ok = engine.continue_job(job.id)
            if ok is False and engine.runner_alive(job.id):
                self._stopping.add(job.id)
                self._notice(vm.STILL_STOPPING)
        elif name == vm.REDETECT:
            job = self._job_for(job_id, history)
            if job is None:
                return
            # without the extension the row waits ("needs link") and asks
            # as soon as it connects (_on_waiting_for_browser)
            engine.begin_waiting(job.id)
        elif name == vm.OPEN_FILE:
            reveal.open_file(facts.path)      # not Qt: 6.12 asks "Open with" every time
        elif name == vm.OPEN_FOLDER:
            reveal.show_in_folder(facts.path)     # the file selected
        elif name == vm.CONVERT:
            self._convert_later(job_id, facts)
        elif name == vm.REMOVE:        # one list: the row goes, with its record
            row = self._history_rows.pop(job_id, None)
            job = engine.job(job_id)
            if row is None and job is not None:     # older than the rows read in
                row = {"id": job_id, "tmp_dir": job.tmp_dir, "queue_id": job.queue_id}
            self._dismissed.add(job_id)
            self._row_state.pop(job_id, None)       # never only grows
            if row is not None:
                engine.remove_history(row)
            self.jobs_model.remove(job_id)

    # ---- public test/UI hooks ---------------

    def sort_by(self, column: str, descending: bool) -> None:
        """Test/UI hook: sort both tables by a column label, as a header
        click does, and remember it."""
        key = str(column).replace("_", " ").lower()
        key = OLD_SORT_KEYS.get(key.replace(" ", "_"), key)
        self._sort_key = key if key in SORT_KEYS else DEFAULT_SORT[0]
        self._sort_desc = bool(descending)
        self._apply_sort()
        self._save_table_layout()

    def sort_state(self) -> tuple[str, bool]:
        """Test/UI hook: (sort key, descending)."""
        return self._sort_key, self._sort_desc

    def job_row(self, job_id) -> int | None:
        """Test/UI hook: the view row of a job (after sorting/filtering)."""
        return self.jobs_proxy.row_of(job_id)

    def select_job(self, job_id) -> None:
        """Test/UI hook: select a row by job id."""
        row = self.job_row(job_id)
        if row is not None:
            self.table.selectRow(row)

    def refresh(self) -> None:
        """Test/UI hook: reread the stored rows and redraw now."""
        self._refresh_history()

    def button(self, action: str) -> QPushButton:
        """Test/UI hook: the bottom-row button of an action."""
        return self.buttons[action]

    def page_bridge(self) -> QObject:
        """Test hook: the bridge the page probe thread reports through."""
        return self._page_bridge

    def action_state(self, job_id, action: str, history: bool = False) -> vm.Action:
        """Test/UI hook: the view model's verdict for one action on a row."""
        return vm.action(self._facts_for(job_id, history), action)

    def context_menu(self, job_id, history: bool = False) -> QMenu:
        """Test/UI hook: the context menu of a row (built, not shown)."""
        return self._build_context_menu(job_id, history)

    def trigger(self, action: str) -> bool:
        """Test/UI hook: run an action on the selected row, through perform."""
        return self.perform(action)

    def shortcut(self, name: str) -> QShortcut:
        """Test/UI hook: one of the keyboard shortcuts."""
        return self._shortcuts[name]

    # ---- kept from the batch-4 window (flows, tray, quit, hooks) ----

    def _build_tray(self) -> None:
        self.tray = QSystemTrayIcon(make_icon(), self)
        self.tray.setToolTip("Haulbay")
        menu = QMenu(self)      # goes with the window (the update item is added later)
        show_action = QAction("Show downloads", self)
        show_action.triggered.connect(self._restore_window)
        report_action = QAction("Report a problem…", self)
        report_action.triggered.connect(self._open_report)
        quit_action = QAction("Quit", self)
        quit_action.triggered.connect(self._ask_quit)     # the user's own Quit
        menu.addAction(show_action)
        menu.addAction(report_action)
        menu.addSeparator()
        menu.addAction(quit_action)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._tray_activated)
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()

    def _open_report(self) -> None:
        """Tray > Report a problem…."""
        from .report_dialog import open_report
        self._report_dialog = open_report(self, self._app.settings, "problem",
                                          getattr(self, "_report_dialog", None))

    def _report_slot_error(self, where: str, exc: BaseException) -> None:
        """Never let a Qt slot fail silently (SC-006): the user gets a short
        plain-language reason, the traceback goes to the log."""
        log.error("%s failed: %s\n%s", where, exc, traceback.format_exc())
        # no signed link and no Python class name on screen (FR-009)
        reason = (display_text(str(exc)).splitlines() or ["an unexpected error"])[0]
        try:
            QMessageBox.critical(
                self, "Something went wrong",
                f"Haulbay could not continue ({reason}).\n\n"
                "The details were written to the app log. Try again; if it keeps "
                "happening, attach the log file when you report the problem.")
        except Exception:
            pass

    def _on_detect_request(self, req: DetectionRequest) -> None:
        try:
            self._open_detect_dialog(req)
        except Exception as e:  # noqa: BLE001 - reported to the user
            self._report_slot_error("opening the download dialog", e)

    def _open_detect_dialog(self, req: DetectionRequest) -> None:
        streams = [(s.playlist_url, self._app.capture_from(s))
                   for s in req.streams if s.playlist_url]
        if not streams:
            QMessageBox.warning(self, "No stream found",
                                "The extension did not send a usable playlist for this tab.")
            return
        key = ("detect", tuple(sorted(url for url, _cap in streams)))
        if self._raise_open(key):        # the same stream again: its window is open
            return
        note = "Using the request headers from your Firefox session."
        if len(streams) > 1:
            note += (" Several videos were found on this page - each quality "
                     "shows its video's length; the playing one is first.")
        dlg = DownloadDialog(self._app, req.title, streams, req.position,
                             preferred=req.preferred_stream, source_note=note,
                             video_duration=req.video_duration, parent=foreground.owner(self),
                             tab_playlists=[(s.playlist_url, s.at or 0) for s in req.streams
                                            if s.playlist_url],
                             candidates={s.playlist_url for s in req.streams if s.candidate},
                             page_subtitles=req.subtitles)
        add_queue_button(dlg, self._app.queues.all(), dlg.accept_with_current)
        self._open_window(dlg, key, lambda accepted: (
            accepted and self._submit(req, dlg.result_data, streams)))

    def _on_page_result(self, result: dict) -> None:
        self._page_busy = False
        self._notice("")
        if result.get("file"):
            self._offer_file(result["url"], result["file"])
            return
        if result.get("error"):
            QMessageBox.critical(self, result.get("error_title") or "Cannot read that page",
                                 result["error"])
            return
        streams = result.get("streams") or []
        if not streams:
            QMessageBox.information(
                self, "No stream link on that page",
                "No HLS playlist was found in the page. If the video only loads after a click, "
                "play it and use the download button from the Firefox extension instead.")
            return
        page = result["url"]
        if self._raise_open(("detect", tuple(sorted(streams)))):
            return
        pairs = [(u, self._app.page_capture(page)) for u in streams]
        dlg = DownloadDialog(
            self._app, result.get("title") or page, pairs, None, source_note=(
                "Headers were found by the app itself (no browser session), so sites that need "
                "cookies or a logged-in session may refuse. The Firefox extension reuses your "
                "real session headers."),
            video_duration=None, parent=foreground.owner(self))
        add_queue_button(dlg, self._app.queues.all(), dlg.accept_with_current)

        def finished(accepted: bool) -> None:
            if accepted:
                req = DetectionRequest(title=result.get("title") or page, page_url=page,
                                       streams=[DetectedStream(playlist_url=u) for u in streams])
                req.source = "page-read"
                req.request_id = result.get("read_id") or req.request_id
                self._submit(req, dlg.result_data, pairs)
        self._open_window(dlg, ("detect", tuple(sorted(streams))), finished)

    def event(self, event) -> bool:
        result = super().event(event)
        # the minimum follows the widgets (the bottom button row)
        if event.type() in fit.FIT_EVENTS and event.type() != QEvent.Resize:
            fit.fit_main_min_size(self, MIN_SIZE)
        return result

    def closeEvent(self, event) -> None:
        if (self._app.settings.close_to_tray
                and QSystemTrayIcon.isSystemTrayAvailable()):
            # downloads keep running in the tray
            self._save_table_layout()
            event.ignore()
            self.hide()
            self.tray_show_message(
                "Still running",
                "Haulbay stays in the tray so the Firefox extension can launch downloads.")
            return
        if not self._ask_quit():        # Wait: a save is still running
            event.ignore()

    def _cancel_all_and_wait(self) -> None:
        # the one Quit (core/lifecycle.py): every running job
        # is written cancelled first, then all runners are joined against
        # one shared 5 s deadline; no window logic of its own
        lifecycle.shutdown(self._app.engine)

    def _tray_activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            if self.isVisible():
                self.hide()
            else:
                self._restore_window()

    def _restore_window(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _quit(self) -> None:
        self._save_table_layout()
        self._release_open_offers()      # Firefox keeps what no window answered
        self._delete_ownerless_windows()
        # a real quit leaves running jobs cancelled and resumable
        lifecycle.shutdown(self._app.engine, server=self._server)
        QApplication.quit()

    def _open_settings(self) -> None:
        SettingsDialog(self._app, self).exec()

    def submit_detection(self, req: DetectionRequest, data: dict,
                         streams: list[tuple]) -> None:
        """Test/UI hook: submit what the download dialog returned, exactly
        as pressing Download does."""
        self._submit(req, data, streams)

    def tick_waiting(self) -> None:
        """Test/UI hook: run one tick of the waiting-for-a-link timer now."""
        self._tick_waiting()

    @property
    def last_resume_dialog(self):
        """Test/UI hook: the last Resume dialog this window opened, or None."""
        return self._last_resume_dialog

    def cancel_all_and_wait(self) -> None:
        """Test/UI hook: flag every active job, then wait for them (5 s)."""
        self._cancel_all_and_wait()

    NO_TRAY = ("This desktop shows no tray icons, so Haulbay keeps its window open; "
               "closing it quits Haulbay.")

    def start(self, hidden: bool) -> None:
        """Show the window unless asked to start hidden AND a
        tray exists to hide in (stock GNOME has none: the user would see
        nothing); without a tray, say so once."""
        tray = QSystemTrayIcon.isSystemTrayAvailable()
        if not (hidden and tray):
            self.show()
        self.updates.start_auto()       # each check waits for the user's switch
        if not tray and not self._app.settings.tray_missing_noted:
            self._notice(self.NO_TRAY)
            self._app.settings.tray_missing_noted = True
            self._app.settings.save(automatic=True)    # never over an unreadable file

    def quit_app(self) -> None:
        """Test/UI hook: the real quit (tray menu Quit)."""
        self._quit()

    def tray_show_message(self, title: str, message: str) -> None:
        if QSystemTrayIcon.isSystemTrayAvailable() and self.tray.isVisible():
            # our own icon: without one, Linux trays swap in a blue "information" icon
            self.tray.showMessage(title, message, self.tray.icon(), 4000)

