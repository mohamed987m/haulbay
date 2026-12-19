"""The Continue dialog:
a fresh link arrived for a kept download. It names the download (the
typed name) and the page, says in plain words why a decision is needed, and
offers Continue (only when the new link matches the kept parts), an
explicit "Start over" that says it deletes the saved parts, and "Not now",
which is the default button - Start over never is."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QFormLayout, QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QVBoxLayout,
)

from . import layout as fit

MIN_WIDTH = 520


class ContinueDialog(QDialog):
    def __init__(self, job, inspection, parent=None):
        super().__init__(parent)
        self.job = job
        self.inspection = inspection
        self.choice = ""
        kept = int(getattr(job, "segments_done", 0) or 0)
        missing = max(0, int(inspection.segment_count or 0) - kept)
        self.setWindowTitle("Continue this download?")
        layout = QVBoxLayout(self)

        question = QLabel("A fresh link arrived for a download you started before. "
                          "Continue it with the parts already saved?")
        question.setWordWrap(True)
        layout.addWidget(question)

        form = QFormLayout()
        # the name the user gave the file, not the page title
        self.name_edit = QLineEdit(job.filename_base or job.title or "video")
        self.name_edit.setAccessibleName("File name")
        form.addRow("File name:", self.name_edit)
        self.page_label = QLabel(getattr(job, "page_title", "") or job.title or "")
        self.page_label.setTextFormat(Qt.PlainText)
        self.page_label.setWordWrap(True)
        form.addRow("Page:", self.page_label)
        total = int(job.segments_total or 0)
        self.progress_label = QLabel(f"{kept} of {total} parts saved" if total
                                     else "parts saved")
        form.addRow("Saved so far:", self.progress_label)
        quality = inspection.quality or job.quality or "unknown"
        self.detail_label = QLabel(f"{quality}, {inspection.segment_count} parts")
        form.addRow("New link:", self.detail_label)
        layout.addLayout(form)

        # the decision in words: green when it matches, red with what changed
        self.verdict_label = QLabel()
        self.verdict_label.setObjectName("resume-verdict")
        self.verdict_label.setWordWrap(True)
        self.verdict_label.setFrameShape(QFrame.StyledPanel)
        self.verdict_label.setMargin(8)
        if inspection.matches:
            self.verdict_label.setText(
                f"The new link is the same video. Only the missing {missing} "
                "parts will be downloaded.")
            self.verdict_label.setProperty("verdict", "match")
        else:
            reasons = " ".join(inspection.reasons) or "The new link is a different stream."
            self.verdict_label.setText(
                f"The kept parts cannot be continued with this link: {reasons} "
                "You can start over, or keep the saved parts for later (Not now).")
            self.verdict_label.setProperty("verdict", "mismatch")
        layout.addWidget(self.verdict_label)

        buttons = QHBoxLayout()
        self.resume_btn = QPushButton("&Continue")
        self.start_btn = QPushButton(f"&Start over (delete the {kept} saved parts)"
                                     if kept else "&Start over")
        self.cancel_btn = QPushButton("&Not now")
        self.resume_btn.clicked.connect(lambda: self._choose("resume"))
        self.start_btn.clicked.connect(lambda: self._choose("start_over"))
        self.cancel_btn.clicked.connect(lambda: self._choose("cancel"))
        self.resume_btn.setEnabled(bool(inspection.matches))
        # "Not now" is the default; Start over is never the Enter default
        for button in (self.resume_btn, self.start_btn, self.cancel_btn):
            button.setAutoDefault(False)
            button.setDefault(False)
        self.cancel_btn.setDefault(True)
        self.cancel_btn.setAutoDefault(True)
        self.cancel_btn.setFocus()
        self.resume_reason = QLabel("" if inspection.matches else
                                    "Continue is off: this link does not match the saved parts.")
        self.resume_reason.setWordWrap(True)
        layout.addWidget(self.resume_reason)
        for button in (self.resume_btn, self.start_btn, self.cancel_btn):
            buttons.addWidget(button)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        # the wrapped lines always get their height
        fit.fit_min_size(self, MIN_WIDTH)

    def event(self, event) -> bool:
        result = super().event(event)
        if event.type() in fit.FIT_EVENTS:
            fit.fit_min_size(self, MIN_WIDTH)
        return result

    def choose(self, action: str) -> None:
        """Test/UI hook: press the button for `action`, as a click does."""
        self._choose(action)

    def _choose(self, choice: str) -> None:
        self.choice = choice
        if choice == "cancel":
            self.reject()
        else:
            self.accept()

    def job_name(self) -> str:
        return self.name_edit.text().strip() or self.job.filename_base or self.job.title
