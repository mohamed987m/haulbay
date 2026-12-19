"""A queue's settings window.

Name; "Downloads at the same time" and "Connections per download", each
with a checkbox (ticked: the queue's own value; not ticked: the main
setting, shown greyed); "Schedule on" with a start and a stop time,
each a checkbox with a date and a time; Repeat every day; Remember; When
finished. It only reads and returns a Queue; the window saves it.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

from PySide6.QtCore import QDateTime
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDateTimeEdit, QDialog, QDialogButtonBox,
                               QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QSpinBox,
                               QVBoxLayout)

from ..core.queues import MAIN
from ..core.speed import clean_limit
from .settings import limit_spin

FORMAT = "%Y-%m-%dT%H:%M"
AFTER = (("notify", "Notify me"), ("quit", "Quit Haulbay"),
         ("shutdown", "Shut down the computer"))


def _qdt(text) -> QDateTime:
    try:
        at = datetime.strptime(text, FORMAT) if text else None
    except ValueError:
        at = None
    at = at or datetime.now().replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    return QDateTime.fromString(at.strftime(FORMAT), "yyyy-MM-ddTHH:mm")


def _text(edit: QDateTimeEdit) -> str:
    return edit.dateTime().toString("yyyy-MM-ddTHH:mm")


class QueueDialog(QDialog):
    def __init__(self, queue, settings, connection_choices, parent=None, can_power_off=None):
        """`settings`: the main settings (shown where a box is not ticked);
        `connection_choices`: Settings' own choices (`App.concurrency_choices`);
        `can_power_off()`: asked when Shut down is chosen, (ok, sentence)."""
        self._can_power_off = can_power_off
        super().__init__(parent)
        self._queue = queue
        self.setWindowTitle(f"{queue.name} - settings")
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.name_edit = QLineEdit(queue.name)
        self.name_edit.setEnabled(queue.id != MAIN)
        form.addRow("Name:", self.name_edit)

        self.running_check = QCheckBox("Downloads at the same time")
        self.running_spin = QSpinBox()
        self.running_spin.setRange(1, 10)        # Settings' range
        self.running_spin.setValue(queue.max_running or settings.max_running)
        self.connections_check = QCheckBox("Connections per download")
        self.connections_combo = QComboBox()
        for n in connection_choices:
            self.connections_combo.addItem(str(n), n)
        self.connections_combo.setCurrentIndex(
            max(0, self.connections_combo.findData(queue.connections or settings.concurrency)))
        # tries of a failed download before it moves to the end
        self.retries_check = QCheckBox("Retries before giving up")
        self.retries_spin = QSpinBox()
        self.retries_spin.setRange(0, 10)        # Settings' range
        self.retries_spin.setValue(settings.retries if queue.retries is None
                                   else queue.retries)
        # this queue's own speed limits (KiB/s; 0 is Off for it)
        self.limit_all_check = QCheckBox("Speed limit, its downloads together")
        self.limit_all_spin = limit_spin(settings.limit_all_kib if queue.limit_all is None
                                         else queue.limit_all)
        self.limit_each_check = QCheckBox("Speed limit, each of its downloads")
        self.limit_each_spin = limit_spin(settings.limit_each_kib if queue.limit_each is None
                                          else queue.limit_each)
        # this queue's own "Convert to MP4"
        self.convert_check = QCheckBox("Convert videos to MP4")
        self.convert_box = QCheckBox("On")
        self.convert_box.setChecked(settings.convert_mp4 if queue.convert_mp4 is None
                                    else bool(queue.convert_mp4))
        for check, box, own in ((self.running_check, self.running_spin, queue.max_running),
                                (self.connections_check, self.connections_combo,
                                 queue.connections),
                                (self.retries_check, self.retries_spin, queue.retries),
                                (self.limit_all_check, self.limit_all_spin, queue.limit_all),
                                (self.limit_each_check, self.limit_each_spin,
                                 queue.limit_each),
                                (self.convert_check, self.convert_box, queue.convert_mp4)):
            check.setToolTip("Not ticked: the value in Settings is used")
            check.toggled.connect(box.setEnabled)
            check.setChecked(own is not None)
            box.setEnabled(own is not None)
            form.addRow(check, box)
        layout.addLayout(form)

        group = QGroupBox("Schedule")
        rows = QVBoxLayout(group)
        self.schedule_check = QCheckBox("Schedule on")
        rows.addWidget(self.schedule_check)
        self.start_check, self.start_edit = QCheckBox("Start at"), QDateTimeEdit(
            _qdt(queue.start_at))
        self.stop_check, self.stop_edit = QCheckBox("Stop at"), QDateTimeEdit(
            _qdt(queue.stop_at))
        for check, edit, value in ((self.start_check, self.start_edit, queue.start_at),
                                   (self.stop_check, self.stop_edit, queue.stop_at)):
            edit.setDisplayFormat("yyyy-MM-dd HH:mm")
            edit.setCalendarPopup(True)
            check.setChecked(bool(value))
            line = QHBoxLayout()
            line.addWidget(check)
            line.addWidget(edit, 1)
            rows.addLayout(line)
            check.toggled.connect(self._follow)
        self.repeat_check = QCheckBox("Repeat every day (only the times count)")
        self.repeat_check.setChecked(queue.repeat)
        self.remember_check = QCheckBox("Remember the times after a one-time run")
        self.remember_check.setChecked(queue.remember)
        rows.addWidget(self.repeat_check)
        rows.addWidget(self.remember_check)
        self.schedule_check.toggled.connect(self._follow)
        self.schedule_check.setChecked(queue.enabled)
        layout.addWidget(group)

        after = QFormLayout()
        self.after_combo = QComboBox()
        for key, label in AFTER:
            self.after_combo.addItem(label, key)
        self.after_combo.setCurrentIndex(max(0, self.after_combo.findData(queue.after)))
        self.after_combo.setToolTip("Back to Notify me after it has run once")
        after.addRow("When the queue finishes:", self.after_combo)
        self.after_note = QLabel("")
        self.after_note.setWordWrap(True)
        after.addRow("", self.after_note)
        self.after_combo.currentIndexChanged.connect(self._after_changed)
        layout.addLayout(after)

        self.problem_label = QLabel("")
        self.problem_label.setWordWrap(True)
        layout.addWidget(self.problem_label)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._follow()
        self._after_changed()       # a queue saved as Shut down shows the answer at once

    def _after_changed(self) -> None:
        """Shut down chosen: the system says at once whether it lets Haulbay."""
        text = ""
        if self.after_combo.currentData() == "shutdown" and self._can_power_off is not None:
            text = self._can_power_off()[1]
        self.after_note.setText(text)

    def _follow(self) -> None:
        on = self.schedule_check.isChecked()
        for w in (self.start_check, self.stop_check, self.repeat_check, self.remember_check):
            w.setEnabled(on)
        self.start_edit.setEnabled(on and self.start_check.isChecked())
        self.stop_edit.setEnabled(on and self.stop_check.isChecked())

    def _problem(self) -> str:
        if not self.schedule_check.isChecked():
            return ""
        if not (self.start_check.isChecked() or self.stop_check.isChecked()):
            return "Tick a start time, a stop time or both, or untick Schedule on."
        if self.repeat_check.isChecked():
            return ""
        now = datetime.now().strftime(FORMAT)
        for check, edit, what, stored in (
                (self.start_check, self.start_edit, "start", self._queue.start_at),
                (self.stop_check, self.stop_edit, "stop", self._queue.stop_at)):
            # an unchanged time that already fired (a running queue) is fine
            if check.isChecked() and _text(edit) <= now and _text(edit) != stored:
                return f"The {what} time has passed: choose a later one, or tick Repeat."
        if (self.start_check.isChecked() and self.stop_check.isChecked()
                and _text(self.stop_edit) <= _text(self.start_edit)):
            return "The stop time must come after the start time (or tick Repeat)."
        return ""

    def accept(self) -> None:
        problem = self._problem()
        self.problem_label.setText(problem)
        if not problem:
            super().accept()

    def result_queue(self):
        """The queue as the window shows it (read after OK)."""
        return replace(
            self._queue,
            name=self.name_edit.text().strip() or self._queue.name,
            max_running=self.running_spin.value() if self.running_check.isChecked() else None,
            connections=(self.connections_combo.currentData()
                         if self.connections_check.isChecked() else None),
            retries=self.retries_spin.value() if self.retries_check.isChecked() else None,
            limit_all=(clean_limit(self.limit_all_spin.value())
                       if self.limit_all_check.isChecked() else None),
            limit_each=(clean_limit(self.limit_each_spin.value())
                        if self.limit_each_check.isChecked() else None),
            convert_mp4=(self.convert_box.isChecked()
                         if self.convert_check.isChecked() else None),
            enabled=self.schedule_check.isChecked(),
            start_at=_text(self.start_edit) if self.start_check.isChecked() else None,
            stop_at=_text(self.stop_edit) if self.stop_check.isChecked() else None,
            repeat=self.repeat_check.isChecked(),
            remember=self.remember_check.isChecked(),
            after=self.after_combo.currentData())
