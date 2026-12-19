"""The countdown before a finished queue closes Haulbay or shuts the
computer down, with
"Close now" / "Shut down now" and Cancel. Accepted when the time is up.

30 s, a bar running
down, on top of every other window (X11 and Windows; Wayland lets no program
do that, so the window also flashes, beeps and notifies), and shown without
taking the keyboard: typing in another program goes on there, and Enter or
Esc mean Cancel once it is clicked."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QProgressBar, QPushButton, QVBoxLayout,
)

SECONDS = 30


class CountdownDialog(QDialog):
    def __init__(self, choice: str, queue_name: str, seconds: int = SECONDS, parent=None):
        super().__init__(parent)
        self._shutdown = choice == "shutdown"
        self._left = int(seconds)
        self._queue_name = queue_name
        self.setWindowTitle("Downloads complete")
        self.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        layout = QVBoxLayout(self)
        self.headline = QLabel()
        font = self.headline.font()
        font.setBold(True)
        font.setPointSizeF(font.pointSizeF() * 1.3)
        self.headline.setFont(font)
        layout.addWidget(self.headline)
        self.message = QLabel()
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        self.bar = QProgressBar()
        self.bar.setRange(0, max(1, self._left))
        self.bar.setTextVisible(False)
        self.bar.setAccessibleName("Time left")
        layout.addWidget(self.bar)
        row = QHBoxLayout()
        self.now_button = QPushButton("Shut down now" if self._shutdown else "Close now")
        self.cancel_button = QPushButton("Cancel")
        self.now_button.setAutoDefault(False)
        self.now_button.clicked.connect(self.accept)
        self.cancel_button.clicked.connect(self.reject)
        row.addWidget(self.now_button)
        row.addWidget(self.cancel_button)
        layout.addLayout(row)
        self.cancel_button.setDefault(True)        # Enter never shuts down by accident
        # review: the keyboard starts on Cancel, so a Space typed
        # for another program (a compositor may still give us the keyboard)
        # cancels; "Shut down now" is reached by a click or Tab only
        self.now_button.setFocusPolicy(Qt.TabFocus)
        self.cancel_button.setFocus()
        self._timer = QTimer(self)
        self._timer.timeout.connect(self.tick)
        self._timer.start(1000)
        self._show_left()

    def _show_left(self) -> None:
        left = self._left
        if self._shutdown:
            self.headline.setText(f"Shutting down in {left} s")
            rest = (f"The computer will shut down in {left} s. "
                    "Save your work in other programs, or click Cancel.")
        else:
            self.headline.setText(f"Closing Haulbay in {left} s")
            rest = f"Haulbay will close in {left} s. Click Cancel to keep it open."
        self.message.setText(f"{self._queue_name} finished. Downloads complete. {rest}")
        self.bar.setValue(max(0, left))

    def tick(self) -> None:
        """One second less (the timer's step; tests call it)."""
        self._left -= 1
        if self._left <= 0:
            self._timer.stop()
            self.accept()
            return
        self._show_left()

    def done(self, result: int) -> None:
        self._timer.stop()
        super().done(result)
