"""The main window's selection side (a MainWindow mixin): tab change, status
line and notices, browser status, the selected row, buttons, context menu,
shortcuts, opening a history item and the browser-wait prompts."""

from __future__ import annotations

import logging
from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QAction, QKeySequence, QShortcut
from PySide6.QtWidgets import QMenu, QMessageBox
from ..core import states
from .connection_text import connection_text
from . import view_model as vm
from .format import display_text
from .jobs_model import JOB_ID_ROLE

log = logging.getLogger("haulbay")


class SelectionMixin:
    """MainWindow methods for selection, buttons, menus and shortcuts."""

    def _notice(self, text: str) -> None:
        """A one-off message for the status line; it expires by itself."""
        if not text:
            return
        self._notices.add(display_text(text).splitlines()[0])
        self._update_status()
        QTimer.singleShot(int(vm.NOTICE_SECONDS * 1000) + 50, self._update_status)

    def _update_status(self) -> None:
        facts = [self.jobs_model.facts(i) for i in self.jobs_model.ids()]
        book = getattr(self._app, "queues", None)
        queues = [vm.queue_part(q.name, *book.summary(q.id))
                  for q in (book.all() if book is not None else [])
                  if book.running(q.id)]
        self.status_label.setText(vm.status_text(
            [f for f in facts if f is not None], self._notices.live(),
            self._notices.clock(), queues))

    def _refresh_browser_status(self) -> None:
        connected = bool(self._server.has_clients())
        try:
            live = dict(self._server.hub.diagnostics())
        except Exception:
            live = {}
        live["connected"] = connected
        try:
            files = self._browser_info.facts()
        except Exception:
            files = {"firefox_running": None, "addon": "unknown"}
        c = connection_text(live, files)
        for pill, text in ((self.app_pill, c.app), (self.browser_pill, c.browser),
                           (self.extension_pill, c.extension)):
            pill.setText(text)
            pill.setAccessibleName(text)
        self.extension_pill.setToolTip(c.explain or c.extension)
        self.connection_explain.setText(c.explain)
        self.connection_explain.setVisible(bool(c.explain))
        if connected and not self._was_connected:
            # the browser came (back): the rows that need a link ask for it now
            for job_id in sorted(self._ask_when_connected):
                job = self._app.engine.job(job_id)
                if job is not None and job.state == states.NEEDS_LINK \
                        and not self._app.is_waiting(job_id):
                    self._ask_browser(job)
            self._ask_when_connected.clear()
        if not connected:
            # the wait keeps "needs link" and asks
            # again once the extension is back (a short reconnect)
            for job in self._app.engine.jobs():
                if job.state == states.NEEDS_LINK and self._app.keep_waiting_without_browser(
                        job.id, "The browser add-on disconnected. Haulbay asks "
                        "for the link again as soon as it is back."):
                    self._ask_when_connected.add(job.id)
                    self._notice("the extension disconnected - the download waits for it")
        if connected != self._was_connected:
            self._was_connected = connected
            self._render_jobs()

    def _selected(self) -> tuple[int | None, bool]:
        """(job id, is a stored row no live download stands for)."""
        view = self.table
        rows = view.selectionModel().selectedRows() if view.selectionModel() else []
        if not rows:
            return None, False
        job_id = rows[0].data(JOB_ID_ROLE)
        return job_id, self._app.engine.job(job_id) is None

    def _facts_for(self, job_id, history: bool) -> vm.RowFacts | None:
        if job_id is None:
            return None
        job = self._app.engine.job(job_id)
        row = self._history_rows.get(job_id) if history else None
        if (job is None if not history else row is None):
            return None
        facts = self._live_facts(job) if job is not None else self._row_facts(row)
        self._name_queues([facts])      # the queue's name: Remove from queue needs it
        return facts

    def _update_buttons(self) -> None:
        """The bottom row follows the selected row of the ACTIVE tab: each
        button enabled strictly from view_model.actions_for, its hover text
        the action or the reason it is off. A button is only touched when
        what it shows changes (selection or the selected job's state), never
        by progress (flicker rule)."""
        job_id, history = self._selected()
        facts = self._facts_for(job_id, history)
        acts = {a.name: a for a in vm.actions_for(facts)} if facts is not None else {}
        for name, button in self.buttons.items():
            act = acts.get(name)
            want = (bool(act and act.enabled),
                    act.reason if act else "Select a download first.")
            if self._button_state.get(name) == want:
                continue
            self._button_state[name] = want
            button.setEnabled(want[0])
            button.setToolTip(want[1])

    def _button_clicked(self, name: str) -> None:
        job_id, history = self._selected()
        self.perform(name, job_id, history)

    def _build_context_menu(self, job_id, history: bool) -> QMenu:
        menu = QMenu(self)
        menu.setToolTipsVisible(True)
        facts = self._facts_for(job_id, history)
        if facts is None:
            return menu
        for a in vm.actions_for(facts):
            text = a.label if a.enabled else f"{a.label}  -  {a.reason}"
            act = QAction(text, menu)
            act.setEnabled(a.enabled)
            act.setToolTip(a.reason)
            act.setData(a.name)
            act.triggered.connect(lambda _c=False, n=a.name: self.perform(n, job_id, history))
            menu.addAction(act)
        return menu

    def _show_context_menu(self, view, history: bool, pos) -> None:
        index = view.indexAt(pos)
        if not index.isValid():
            return
        view.selectRow(index.row())
        menu = self._build_context_menu(index.data(JOB_ID_ROLE), history)
        menu.exec(view.viewport().mapToGlobal(pos))

    def _remove_selected_with_confirmation(self) -> None:
        job_id, history = self._selected()
        facts = self._facts_for(job_id, history)
        if facts is None:
            return
        if facts.state != states.DONE:
            answer = QMessageBox.question(
                self, "Remove this download?",
                "This download is not finished. Remove it and delete the parts "
                "it has already saved?", QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No)
            if answer != QMessageBox.Yes:
                return
        self.perform(vm.REMOVE, job_id, history)

    def _space(self) -> None:
        job_id, history = self._selected()
        facts = self._facts_for(job_id, history)
        if facts is None:
            return
        self.perform(vm.RESUME if facts.state == states.PAUSED else vm.PAUSE, job_id, history)

    def _enter(self) -> None:
        job_id, history = self._selected()
        facts = self._facts_for(job_id, history)
        if facts is None:
            return
        self.perform(vm.OPEN_FILE if facts.state == states.DONE else vm.CONTINUE, job_id, history)

    def _find(self) -> None:
        self.filter_edit.setFocus()
        self.filter_edit.selectAll()

    def _build_shortcuts(self) -> None:
        self._shortcuts = {}
        for name, keys, slot in (("pause", "Space", self._space),
                                 ("remove", "Delete", self._remove_selected_with_confirmation),
                                 ("open", "Return", self._enter),
                                 ("open_enter", "Enter", self._enter),
                                 ("find", "Ctrl+F", self._find),
                                 ("add_link", "Ctrl+N", self._add_link),
                                 ("settings", "Ctrl+,", self._open_settings)):
            sc = QShortcut(QKeySequence(keys), self)
            if name in ("pause", "remove", "open", "open_enter"):
                # only while a list has the focus (typing a name stays typing)
                sc.setContext(Qt.WidgetWithChildrenShortcut)
                sc.setParent(self.list_area)
            sc.activated.connect(slot)
            self._shortcuts[name] = sc

    def _open_history_item(self) -> None:
        """Double-click: a finished download opens, through the one gate as
        Enter does; any other row stays as it is."""
        job_id, history = self._selected()
        facts = self._facts_for(job_id, history)
        if facts is not None and facts.state == states.DONE:
            self.perform(vm.OPEN_FILE, job_id, history)

    def _on_waiting_for_browser(self, job) -> None:
        if job.id in self._dismissed:
            return
        if self._app.queues.retries.ours(job.id):
            # a retry never asks the browser; the queue thread ends
            # its wait. Checked before the state: the mark goes only after the
            # state has left needs_link
            return
        if job.state != states.NEEDS_LINK or self._app.is_waiting(job.id):
            return
        if not self._server.has_clients():
            # the row keeps needing a link, with the
            # reason; it asks the browser as soon as the extension connects
            self._app.note_needs_link(job.id, vm.OPEN_THE_PAGE)
            self._ask_when_connected.add(job.id)
            return
        self._ask_browser(job)

    def _ask_browser(self, job) -> None:
        self._app.ask_redetect(job.id, self._server.push)
        nonce = self._app.waiting_nonce(job.id)
        if nonce:
            QTimer.singleShot(3000, lambda n=nonce: self._redetect_ack_timeout(n))
        self._render_jobs()
