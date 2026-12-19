"""The "Already downloaded" dialog: the same full video was
downloaded before. Open the file, download it again, or cancel."""

from __future__ import annotations

import os
import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QFormLayout, QHBoxLayout, QLabel, QPushButton, QVBoxLayout,
)

from . import layout as fit

MIN_WIDTH = 480


class AlreadyDownloadedDialog(QDialog):
    def __init__(self, title: str, finished: float | None, path: str,
                 parent=None, quality: str = ""):
        super().__init__(parent)
        self.choice = ""
        self.path = path or ""
        self.file_exists = bool(self.path) and os.path.isfile(self.path)
        self.setWindowTitle("Already downloaded")
        layout = QVBoxLayout(self)

        # the quality is part of "the same video", so say it
        intro = QLabel(f"This video was downloaded before in {quality}." if quality
                       else "This video was downloaded before.")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        form = QFormLayout()
        self.title_label = QLabel(title or "video")
        self.title_label.setTextFormat(Qt.PlainText)
        self.title_label.setWordWrap(True)
        form.addRow("Title:", self.title_label)
        if quality:
            form.addRow("Quality:", QLabel(quality))
        when = (time.strftime("%Y-%m-%d %H:%M", time.localtime(finished))
                if finished else "unknown")
        form.addRow("Finished:", QLabel(when))
        self.path_label = QLabel(self.path or "unknown")
        self.path_label.setTextFormat(Qt.PlainText)
        self.path_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.path_label.setWordWrap(True)
        form.addRow("Saved as:", self.path_label)
        self.state_label = QLabel("file exists" if self.file_exists
                                  else "file is missing")
        form.addRow("File:", self.state_label)
        layout.addLayout(form)

        buttons = QHBoxLayout()
        self.open_btn = QPushButton("Open file")
        self.again_btn = QPushButton("Download again")
        self.cancel_btn = QPushButton("Cancel")
        self.open_btn.setEnabled(self.file_exists)
        self.open_btn.clicked.connect(lambda: self._choose("open"))
        self.again_btn.clicked.connect(lambda: self._choose("again"))
        self.cancel_btn.clicked.connect(lambda: self._choose("cancel"))
        for button in (self.open_btn, self.again_btn, self.cancel_btn):
            buttons.addWidget(button)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        (self.open_btn if self.file_exists else self.again_btn).setDefault(True)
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
