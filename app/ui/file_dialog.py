"""The ONE window for a file sent to the app (principle 5): a Firefox
download, the right-click menu, the popup or a pasted link. 0.6.1 (the
user's decision): the name and the folder, both changeable, the size when
known, and Download / Cancel. Start/end is for video streams only."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                               QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout)

from ..platform import paths
from ..util import human_size
from . import layout as fit


class FileDialog(QDialog):
    def __init__(self, info: dict, folder: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Download file")
        self._name = info.get("name") or "file"
        self._folder = folder
        layout = QVBoxLayout(self)
        form = QFormLayout()
        self.name_edit = QLineEdit(self._name)
        self.name_edit.setAccessibleName("File name")
        form.addRow("Name:", self.name_edit)
        total = info.get("total")
        if total:
            form.addRow("Size:", QLabel(human_size(total)))
        self.folder_label = QLabel(folder)
        self.folder_label.setTextFormat(Qt.PlainText)
        self.folder_label.setWordWrap(True)
        self.folder_label.setAccessibleName("Saved in")
        change = QPushButton("Change folder...")
        change.setAccessibleName("Change the folder")
        change.clicked.connect(self._pick_folder)
        row = QHBoxLayout()
        row.addWidget(self.folder_label, 1)
        row.addWidget(change)
        form.addRow("Saved in:", row)
        # the shown folder becomes this category's default
        self.category = info.get("category") or "Other"
        self.remember_check = QCheckBox(f"Remember this as the {self.category.lower()} location")
        form.addRow("", self.remember_check)
        layout.addLayout(form)
        self.hint = QLabel("")
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel | QDialogButtonBox.Ok)
        buttons.button(QDialogButtonBox.Ok).setText("Download")
        buttons.accepted.connect(self._confirm)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.button_box = buttons
        self.choice: dict | None = None
        fit.fit_min_size(self, 420)

    def chosen_folder(self) -> str:
        """The folder the file is saved in (as shown, changed or not)."""
        return self.folder_label.text()

    def _pick_folder(self) -> None:
        path = QFileDialog.getExistingDirectory(
            self, "Save in", paths.nearest_existing(self.folder_label.text()))
        if path:
            self.folder_label.setText(path)

    def _confirm(self) -> None:
        name = self.name_edit.text().strip()
        if not name:
            self.hint.setText("Type a file name.")
            return
        folder = self.folder_label.text()
        # "" = as shown: the site's own name and the category folder decide
        self.choice = {"mode": "full", "name": "" if name == self._name else name,
                       "folder": "" if folder == self._folder else folder,
                       "to_queue": getattr(self, "to_queue", None)}   # "Add to queue"
        self.accept()

    def confirm(self) -> None:
        """Download pressed (also "Add to queue", which names the queue first)."""
        self._confirm()

    def accept_with(self, name: str | None = None, folder: str | None = None) -> dict | None:
        """Test/UI hook: as the user editing the window and pressing Download."""
        if name is not None:
            self.name_edit.setText(name)
        if folder is not None:
            self.folder_label.setText(folder)
        self._confirm()
        return self.choice
