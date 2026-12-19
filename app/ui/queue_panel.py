"""The queue panel left of the one list.

"All downloads", each queue with its count, "+ New queue", and the chosen
queue's Start / Stop / Settings / Delete buttons. It only shows and reports: the main
window runs every action (its `perform_queue` gate checks it again).
"""

from __future__ import annotations

from dataclasses import replace

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QInputDialog, QListWidget, QListWidgetItem, QMessageBox,
                               QPushButton, QVBoxLayout, QWidget)

from ..core.queues import MAIN
from . import view_model as vm
from .after_finish_flow import AfterFinishMixin

ALL = None      # the "All downloads" entry (no queue filter)


class QueuePanel(QWidget):
    chosen = Signal(object)        # a queue id, or None for All downloads
    action = Signal(str)           # vm.START_QUEUE / STOP_QUEUE / SETTINGS_QUEUE / DELETE_QUEUE
    new_queue = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.list = QListWidget()
        self.list.setAccessibleName("Queues")
        self.list.currentItemChanged.connect(self._on_current)
        layout.addWidget(self.list, 1)
        new = QPushButton("+ New queue")
        new.setAccessibleName("New queue")
        new.clicked.connect(self.new_queue)
        layout.addWidget(new)
        self.buttons: dict[str, QPushButton] = {}
        for name, label in ((vm.START_QUEUE, "Start queue"), (vm.STOP_QUEUE, "Stop queue"),
                            (vm.SETTINGS_QUEUE, "Queue settings..."),
                            (vm.DELETE_QUEUE, "Delete queue")):
            button = QPushButton(label)
            button.setAccessibleName(label)
            button.clicked.connect(lambda _c=False, n=name: self.action.emit(n))
            layout.addWidget(button)
            self.buttons[name] = button
        self._show_buttons(False)
        self.setMaximumWidth(220)

    def current(self):
        item = self.list.currentItem()
        return item.data(Qt.UserRole) if item is not None else ALL

    def show_queues(self, entries: list[tuple], total: int) -> None:
        """`entries`: (queue id, name, member count, running). Redrawn only
        when what it shows changes (never by progress)."""
        texts = [(ALL, f"All downloads ({total})")] + [
            (qid, f"{name} ({count})" + (" - running" if running else ""))
            for qid, name, count, running in entries]
        if texts == [(self.list.item(i).data(Qt.UserRole), self.list.item(i).text())
                     for i in range(self.list.count())]:
            return
        keep = self.current()
        self.list.blockSignals(True)
        self.list.clear()
        for qid, text in texts:
            item = QListWidgetItem(text)
            item.setData(Qt.UserRole, qid)
            self.list.addItem(item)
        ids = [qid for qid, _t in texts]
        self.list.setCurrentRow(ids.index(keep) if keep in ids else 0)
        self.list.blockSignals(False)
        if keep not in ids:             # the chosen queue was deleted
            self._on_current(self.list.currentItem(), None)

    def choose(self, queue_id) -> None:
        """Test/UI hook: pick a queue (None: All downloads)."""
        for i in range(self.list.count()):
            if self.list.item(i).data(Qt.UserRole) == queue_id:
                self.list.setCurrentRow(i)
                return

    def set_actions(self, actions: list[vm.Action]) -> None:
        for a in actions:
            button = self.buttons[a.name]
            button.setEnabled(a.enabled)
            button.setToolTip(a.reason)

    def _show_buttons(self, show: bool) -> None:
        for button in self.buttons.values():
            button.setVisible(show)

    def _on_current(self, item, _old) -> None:
        qid = item.data(Qt.UserRole) if item is not None else ALL
        self._show_buttons(qid is not ALL)
        self.chosen.emit(qid)


def add_queue_button(dialog, queues: list, confirm) -> None:
    """"Add to queue" always beside Download:
    the download is added paused at the end of a queue; a
    running queue starts it on its turn, Resume or Start queue otherwise.
    `queues`: every queue (several: the user picks one); `confirm`: what
    Download does. The window reads `dialog.to_queue` when it confirms."""
    dialog.to_queue = None
    if not queues:
        return
    button = dialog.button_box.addButton("Add to queue", QDialogButtonBox.ActionRole)
    button.setToolTip("Add it paused to " + queues[0].name if len(queues) == 1
                      else "Add it paused to a queue")

    def pressed() -> None:
        queue = queues[0]
        if len(queues) > 1:
            names = [q.name for q in queues]
            name, ok = QInputDialog.getItem(dialog, "Add to queue", "Add it to:",
                                            names, 0, False)
            if not ok or name not in names:
                return
            queue = queues[names.index(name)]
        dialog.to_queue = queue.id
        confirm()
        if dialog.result() != QDialog.Accepted:     # refused (a check failed): not queued
            dialog.to_queue = None

    button.clicked.connect(pressed)
    button.setVisible(not getattr(dialog, "_quality_step", False))   # the form only
    dialog.queue_button = button


class QueuesMixin(AfterFinishMixin):
    """MainWindow methods for the queue panel and the row's queue actions.
    The queue book works on its own thread, so the list is reread a moment
    after a command (a move changes no job state, so no job event says it)."""

    REFRESH_AFTER_MS = 250

    def _queue_members(self, queue_id) -> list[vm.RowFacts]:
        model = self.jobs_model
        return [f for f in (model.facts(i) for i in model.ids())
                if f is not None and f.queue_id == queue_id]

    def _queue_actions(self, queue_id) -> list[vm.Action]:
        book = self._app.queues
        return vm.queue_actions_for(queue_id, queue_id == MAIN, book.running(queue_id),
                                    self._queue_members(queue_id))

    def _update_queue_panel(self) -> None:
        book = self._app.queues
        model = self.jobs_model
        counts: dict = {}
        for f in (model.facts(i) for i in model.ids()):
            if f is not None and f.queue_id is not None:
                counts[f.queue_id] = counts.get(f.queue_id, 0) + 1
        self.queue_panel.show_queues(
            [(q.id, q.name, counts.get(q.id, 0), book.running(q.id)) for q in book.all()],
            len(model.ids()))
        qid = self.queue_panel.current()
        if qid is not None:
            self.queue_panel.set_actions(self._queue_actions(qid))

    def _choose_queue(self, queue_id) -> None:
        self.jobs_proxy.show_queue(queue_id)
        self._sort_view(self.table)
        self._update_queue_panel()
        self._update_buttons()

    def _refresh_soon(self) -> None:
        QTimer.singleShot(self.REFRESH_AFTER_MS, self._refresh_history)

    def perform_queue(self, name: str, queue_id=None) -> bool:
        """The gate of every queue action (like `perform` for a job): the
        queue's CURRENT state is checked again; a disabled action is refused
        with its reason. True when it ran."""
        qid = self.queue_panel.current() if queue_id is None else queue_id
        book = self._app.queues
        q = book.queue(qid) if qid is not None else None
        if q is None:
            self._notice("Choose a queue first.")
            return False
        act = next(a for a in self._queue_actions(qid) if a.name == name)
        if not act.enabled:
            self._notice(act.reason)
            return False
        if name == vm.START_QUEUE:
            book.start_queue(qid)
            self._notice(f"{q.name} started.")
        elif name == vm.STOP_QUEUE:
            book.stop_queue(qid)
            self._notice(f"{q.name} stopped; what it started keeps its parts.")
        elif name == vm.DELETE_QUEUE:
            n = len(self._queue_members(qid))
            if n and QMessageBox.question(
                    self, "Delete queue",
                    f"Move its {n} download{'s' if n != 1 else ''} to the main queue "
                    f"and delete {q.name}?") != QMessageBox.Yes:
                return False
            book.delete_queue(qid)
            self.queue_panel.choose(None)
        elif name == vm.SETTINGS_QUEUE:
            self._edit_queue(q)
            return True
        self._refresh_soon()
        return True

    def _edit_queue(self, q) -> None:
        """The queue window: without blocking; the same queue again
        raises its open window. OK saves it (the system timer follows)."""
        from .queue_dialog import QueueDialog
        if self._raise_open(("queue", q.id)):
            return
        from ..platform import power
        dialog = QueueDialog(q, self._app.settings, self._app.concurrency_choices(), self,
                             can_power_off=power.can_power_off)

        def finished(accepted: bool) -> None:
            if accepted:
                saved = dialog.result_queue()
                # only what the user changed, over the stored queue
                mine = {k: v for k, v in vars(saved).items() if v != getattr(q, k)}
                self._app.queues.update_queue(q.id, lambda fresh: replace(fresh, **mine))
                self._notice(f"{saved.name} saved.")
                self._render_jobs()
        self._open_window(dialog, ("queue", q.id), finished)

    def _on_queue_note(self, name: str, text: str) -> None:
        """A schedule note from the tick (a late or skipped start)."""
        self._notice(f"{name}: {text}")

    def _new_queue(self) -> None:
        name, ok = QInputDialog.getText(self, "New queue", "Name of the new queue:")
        if ok and name.strip():
            self.add_queue(name)

    def add_queue(self, name: str):
        """Test/UI hook: "+ New queue" with this name; it is chosen."""
        q = self._app.queues.create_queue(name)
        self._render_jobs()
        self.queue_panel.choose(q.id)
        return q

    def _pick_queue(self, exclude=None):
        """Move to queue...: the queue to move to, or None (cancelled)."""
        choices = [q for q in self._app.queues.all() if q.id != exclude]
        if not choices:
            self._notice("There is no other queue: make one with + New queue.")
            return None
        names = [q.name for q in choices]
        name, ok = QInputDialog.getItem(self, "Move to queue", "Move it to:", names, 0, False)
        return choices[names.index(name)].id if ok and name in names else None

    def _submit_new(self, job, queue_id=None) -> None:
        """A confirmed download: it starts now (by hand) and joins the
        main queue last, or with "Add to queue" is added paused to that queue
        (a queue deleted meanwhile: the main one)."""
        if queue_id is None:
            self._app.engine.submit(job)
            return
        self._app.queues.place_new(job, by_hand=False, queue_id=queue_id)
        self._app.engine.submit(job, start=False, paused=True)

    def _run_queue_action(self, name: str, job_id, facts) -> None:
        book = self._app.queues
        if name == vm.START_NOW:
            book.start_now(job_id)
        elif name == vm.REMOVE_FROM_QUEUE:
            book.remove_from_queue(job_id)
        elif name == vm.MOVE_TO_QUEUE:
            qid = self._pick_queue(exclude=facts.queue_id)
            if qid is None:
                return
            book.move_to_queue(job_id, qid)
        self._refresh_soon()
