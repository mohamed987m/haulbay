"""Settings: plain labels in
small groups (Saving, Speed, Cutting parts, Saved parts, Closing, Start,
Privacy, Support, Appearance, About), a close-to-tray switch, the "Delete unfinished downloads
automatically" switch (off by default), no internal paths (`--doctor`
prints them), colours from the palette, and ONE save per OK with a plain
message when it fails.

The groups scroll up and down inside the dialog (Save and Cancel
stay below, always visible); every note gets the height its text needs, a
row puts its label above the control when they do not fit side by side, the
folder field takes the spare width next to an intact Browse button, and the
dialog is never narrower than its widest row (at least 560 px) and opens at
its content height, at most 85 % of the screen."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QGroupBox,
    QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton, QRadioButton,
    QSpinBox, QVBoxLayout, QWidget,
)

from ..core.categories import CATEGORIES
from .. import __version__, logging_setup
from ..platform import autostart, paths, reveal
from ..core.speed import MAX_LIMIT_KIB, MIN_LIMIT_KIB, clean_limit
from . import layout as fit
from . import theme
from .report_dialog import start_worker
from ..support.updates import tool_versions
from .update_flow import UpdateController

MIN_WIDTH = 560
FOLDER_FIELD_MIN = 240


def limit_spin(value: int) -> QSpinBox:
    """A speed limit in KiB/s; 0 reads "Off" (0.6.5 D6; the queue window too)."""
    spin = QSpinBox()
    spin.setRange(0, MAX_LIMIT_KIB)
    spin.setSingleStep(MIN_LIMIT_KIB)
    spin.setSuffix(" KiB/s")
    spin.setSpecialValueText("Off")
    spin.setValue(int(value or 0))
    return spin


def _note(text: str) -> QLabel:
    label = QLabel(text)
    label.setWordWrap(True)
    label.setEnabled(False)       # the palette's quiet text colour
    return label


class SettingsDialog(QDialog):
    def __init__(self, app, parent=None, updates=None):
        super().__init__(parent)
        self._app = app
        s = app.settings
        self.setWindowTitle("Haulbay - Settings")
        self._sized = False
        content = fit.FitContent()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 0, 0)

        # ---- Saving
        saving = QGroupBox("Saving")
        form = fit.form(saving)
        # one folder per category, saved into as is; an empty
        # row uses Downloads/<category> (shown greyed)
        self.category_edits = {}
        for category in CATEGORIES:
            edit = QLineEdit(s.category_dirs.get(category, ""))
            edit.setPlaceholderText(paths.system_dir(category))
            edit.setAccessibleName(f"{category} folder")
            edit.setMinimumWidth(FOLDER_FIELD_MIN)
            browse = QPushButton("Browse...")
            browse.setAccessibleName(f"Browse for the {category.lower()} folder")
            fit.keep_natural_width(browse)
            browse.clicked.connect(lambda _=False, e=edit: self._pick_folder(e))
            container = QWidget()
            row = QHBoxLayout(container)
            row.setContentsMargins(0, 0, 0, 0)
            row.addWidget(edit, 1)
            row.addWidget(browse)
            form.addRow(f"{category}:", container)
            self.category_edits[category] = edit
        form.addRow(_note("Empty: a folder for each kind in Downloads (shown greyed). "
                          "Files go straight into the folder."))
        self.keep_spin = QSpinBox()
        self.keep_spin.setRange(0, 1000)
        self.keep_spin.setValue(s.keep_success)
        form.addRow("Finished downloads in the list:", self.keep_spin)
        self.keep_note = _note("The newest ones are kept in the list; stopped ones "
                               "stay until you remove them.")
        form.addRow(self.keep_note)
        layout.addWidget(saving)

        # ---- Speed
        speed = QGroupBox("Speed")
        form = fit.form(speed)
        self.conc_combo = QComboBox()
        for n in app.concurrency_choices():
            self.conc_combo.addItem(str(n), n)
        self.conc_combo.setCurrentIndex(max(0, self.conc_combo.findData(s.concurrency)))
        self.conc_combo.currentIndexChanged.connect(self._update_conc_note)
        self.conc_combo.setToolTip("How many parts EACH download fetches at once. "
                                   "A change applies to the next download started.")
        form.addRow("Connections per download:", self.conc_combo)
        self.conc_note = _note("")
        form.addRow(self.conc_note)
        # the main setting a queue follows when its own box is
        # not ticked
        self.running_spin = QSpinBox()
        self.running_spin.setRange(1, 10)
        self.running_spin.setValue(s.max_running)
        self.running_spin.setToolTip("How many downloads a queue runs at the same time. "
                                     "Downloads you start yourself always start at once.")
        form.addRow("Downloads at the same time:", self.running_spin)
        # a failed download is continued this many times
        self.retries_spin = QSpinBox()
        self.retries_spin.setRange(0, 10)
        self.retries_spin.setValue(s.retries)
        self.retries_spin.setToolTip("A failed download tries again 10 s after each "
                                     "failure with its kept parts, then moves to the end "
                                     "of its queue. 0: never.")
        form.addRow("Retries before giving up:", self.retries_spin)
        # speed limits, Off by default
        self.limit_all_spin = limit_spin(s.limit_all_kib)
        self.limit_all_spin.setToolTip("All downloads together never go faster than this.")
        form.addRow("Speed limit, all downloads:", self.limit_all_spin)
        self.limit_each_spin = limit_spin(s.limit_each_kib)
        self.limit_each_spin.setToolTip("Each download never goes faster than this.")
        form.addRow("Speed limit, each download:", self.limit_each_spin)
        layout.addWidget(speed)

        # ---- Cutting parts
        cutting = QGroupBox("Cutting parts")
        cut = QVBoxLayout(cutting)
        self.fast_radio = QRadioButton("Fast - starts at the nearest part, no re-encoding")
        self.exact_radio = QRadioButton("Exact - starts on the exact second, slower")
        (self.exact_radio if s.exact_cut else self.fast_radio).setChecked(True)
        cut.addWidget(self.fast_radio)
        cut.addWidget(self.exact_radio)
        # re-encoding only on a graphics chip that passed its test
        self.chip_label = _note(app.encoder_text())
        cut.addWidget(self.chip_label)
        # off: the parts are saved as they came, with no ffmpeg
        self.convert_check = QCheckBox("Convert videos to MP4")
        self.convert_check.setChecked(s.convert_mp4)
        self.convert_check.setToolTip("On (the default): a quick copy into MP4, no re-encoding. "
                                      "Off: the same quick copy keeps the video as .ts.")
        cut.addWidget(self.convert_check)
        found = app.ffmpeg_available()
        self.tools_label = _note("Video tools found." if found else
                                 "Video tools are missing: install ffmpeg to save MP4 "
                                 "files and cut parts.")
        if not found:
            self.tools_label.setEnabled(True)
        cut.addWidget(self.tools_label)
        layout.addWidget(cutting)

        # ---- Saved parts
        parts = QGroupBox("Saved parts")
        form = fit.form(parts)
        self.clean_check = QCheckBox("Delete unfinished downloads automatically")
        self.clean_check.setChecked(bool(s.auto_clean_partials))
        form.addRow(self.clean_check)
        self.partial_spin = QSpinBox()
        self.partial_spin.setRange(0, 8760)
        self.partial_spin.setSuffix(" hours")
        self.partial_spin.setValue(s.partials_keep_hours)
        self.partial_spin.setEnabled(self.clean_check.isChecked())
        self.clean_check.toggled.connect(self.partial_spin.setEnabled)
        form.addRow("after (hours):", self.partial_spin)
        self.partial_note = _note(
            "Off: a stopped download keeps its parts until you remove it, so "
            "Continue works at any time. On: parts older than this are deleted "
            "(0 = as soon as the download stops).")
        form.addRow(self.partial_note)
        self.no_audio_check = QCheckBox("Keep a file even when it has no sound")
        self.no_audio_check.setChecked(bool(s.allow_no_audio))
        form.addRow(self.no_audio_check)
        layout.addWidget(parts)

        # ---- Closing
        closing = QGroupBox("Closing")
        form = fit.form(closing)
        self.tray_check = QCheckBox("Closing the window keeps Haulbay running in the tray")
        self.tray_check.setChecked(bool(getattr(s, "close_to_tray", True)))
        form.addRow(self.tray_check)
        layout.addWidget(closing)

        # ---- Start
        start = QGroupBox("Start")
        form = fit.form(start)
        self.autostart_check = QCheckBox("Start Haulbay when I log in (in the tray)")
        self.autostart_check.setChecked(bool(s.autostart_login))
        form.addRow(self.autostart_check)
        self.on_demand_check = QCheckBox("Start Haulbay when the browser needs it")
        self.on_demand_check.setChecked(bool(s.autostart_on_demand))
        form.addRow(self.on_demand_check)
        self.on_demand_note = _note(
            "The Firefox extension starts Haulbay once when you press its "
            "Download button and Haulbay is not running. "
            "Switch this off if you do not want Haulbay started automatically.")
        form.addRow(self.on_demand_note)
        layout.addWidget(start)

        # ---- Privacy
        privacy = QGroupBox("Privacy")
        form = fit.form(privacy)
        self.remember_check = QCheckBox("Remember the site login so a stopped download "
                                        "can be continued later")
        self.remember_check.setChecked(bool(s.remember_cookies))
        form.addRow(self.remember_check)
        self.remember_note = _note("The login is kept in a private file only you can "
                                   "read, and deleted when the download is finished "
                                   "or removed.")
        form.addRow(self.remember_note)
        layout.addWidget(privacy)

        # ---- Support: detailed logs for troubleshooting, on for a new
        # install, off for one from before (app/store/settings.py load())
        support = QGroupBox("Support")
        form = fit.form(support)
        self.diagnostics_check = QCheckBox("Keep detailed logs for troubleshooting")
        self.diagnostics_check.setChecked(bool(getattr(s, "diagnostic_logging", False)))
        form.addRow(self.diagnostics_check)
        form.addRow(_note("Off: Haulbay keeps warnings, errors and a few short lines per "
                          "download (numbers and fixed words, no names or links). On: it also "
                          "keeps every step (a log of at most 50 MB) and the size "
                          "measurements of the last 200 downloads in its logs folder, "
                          "so a report you choose to send (the button below) can "
                          "show what happened. Links, "
                          "addresses and your home folder are always left out. "
                          "Switching it off keeps what was already written."))
        self.open_logs_button = QPushButton("Open logs folder")
        self.open_logs_button.clicked.connect(self._open_logs)
        form.addRow(self.open_logs_button)
        # the user's own choice to send a cleaned report
        self.report_button = QPushButton("Send a report…")
        self.report_button.clicked.connect(self._open_report)
        form.addRow(self.report_button)
        layout.addWidget(support)

        # ---- Appearance
        appearance = QGroupBox("Appearance")
        form = fit.form(appearance)
        self.theme_combo = QComboBox()
        self.theme_combo.setAccessibleName("Theme")
        for choice in theme.CHOICES:
            self.theme_combo.addItem(theme.LABELS[choice], choice)
        self.theme_combo.setCurrentIndex(
            max(0, self.theme_combo.findData(theme.normalise(s.theme))))
        form.addRow("Theme:", self.theme_combo)
        form.addRow(_note("System follows the light or dark setting of your desktop."))
        layout.addWidget(appearance)

        # ---- About: versions, updates
        self.updates = (updates or getattr(parent, "updates", None)
                         or UpdateController(s, self))
        about = QGroupBox("About")
        form = fit.form(about)
        self.version_label = QLabel(f"Haulbay {__version__}")
        self.ffmpeg_label = QLabel("ffmpeg …")
        self.ytdlp_label = QLabel("yt-dlp …")
        for label in (self.version_label, self.ffmpeg_label, self.ytdlp_label):
            label.setTextFormat(Qt.PlainText)
            label.setTextInteractionFlags(Qt.TextSelectableByMouse)
            form.addRow(label)
        self.check_button = QPushButton("Check for updates")
        self.check_button.clicked.connect(lambda: self.updates.check_now(self))
        self.download_button = QPushButton("Download update")
        self.download_button.clicked.connect(self._download_update)
        self.apply_button = QPushButton("Restart to apply the update")
        self.apply_button.clicked.connect(self.updates.apply_requested.emit)
        for button in (self.check_button, self.download_button, self.apply_button):
            fit.keep_natural_width(button)
            form.addRow(button)
        self.auto_check = QCheckBox("Check for updates automatically")
        self.auto_check.setChecked(bool(s.update_auto))
        form.addRow(self.auto_check)
        self.when_combo = QComboBox()
        self.when_combo.setAccessibleName("How often to check for updates")
        self.when_combo.addItem("once a week", "week")
        self.when_combo.addItem("once at start-up", "start")
        self.when_combo.setCurrentIndex(max(0, self.when_combo.findData(s.update_when)))
        self.when_combo.setEnabled(self.auto_check.isChecked())
        self.auto_check.toggled.connect(self.when_combo.setEnabled)
        form.addRow("Check:", self.when_combo)
        form.addRow(_note("A check asks GitHub for the list of Haulbay releases and sends "
                          "only Haulbay's version; GitHub also sees your internet address, "
                          "as any website does. Nothing is installed until you press "
                          "\"Restart to apply the update\"."))
        layout.addWidget(about)
        self.updates.changed.connect(self._refresh_updates)
        self._refresh_updates()
        start_worker(tool_versions, self._on_versions)
        layout.addStretch(1)

        self.scroll = fit.VerticalScrollArea(content)
        outer = QVBoxLayout(self)
        outer.addWidget(self.scroll, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel | QDialogButtonBox.Ok)
        buttons.button(QDialogButtonBox.Ok).setText("&Save")
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        outer.addWidget(buttons)
        self._update_conc_note()
        fit.fit_min_size(self, MIN_WIDTH)

    def event(self, event) -> bool:
        result = super().event(event)
        if event.type() in fit.FIT_EVENTS:
            fit.fit_min_size(self, MIN_WIDTH)
        return result

    def showEvent(self, event) -> None:
        # the first show: the content's height, at most 85 % of the screen;
        # afterwards the user's size is kept
        if not self._sized:
            self._sized = True
            self.resize(fit.default_size(self))
        super().showEvent(event)

    def _pick_folder(self, edit: QLineEdit) -> None:
        path = QFileDialog.getExistingDirectory(
            self, "Folder", paths.nearest_existing(edit.text() or edit.placeholderText()))
        if path:
            edit.setText(path)

    def _open_report(self) -> None:
        from .report_dialog import open_report
        self._report_dialog = open_report(self, self._app.settings,
                                          existing=getattr(self, "_report_dialog", None))

    def _refresh_updates(self) -> None:
        u = self.updates
        self.check_button.setText("Checking…" if u.checking else "Check for updates")
        self.check_button.setEnabled(not u.checking)
        self.download_button.setVisible(u.offer is not None and u.ready is None)
        self.download_button.setEnabled(not u.downloading)
        self.apply_button.setVisible(u.ready is not None)

    def _download_update(self) -> None:
        if self.updates.offer is not None:
            self.updates.show_result(self.updates.offer, parent=self).start_update()

    def _on_versions(self, result) -> None:
        if isinstance(result, tuple):
            self.ffmpeg_label.setText(result[0])
            self.ytdlp_label.setText(result[1])

    def _open_logs(self) -> None:
        folder = logging_setup.logs_dir()
        paths.ensure_private_dir(folder)
        reveal.open_folder(str(folder))     # not openUrl: the pointer kept loading

    def _update_conc_note(self) -> None:
        n = self.conc_combo.currentData()
        note = {
            2: "Gentle on the site; the default.",
            4: "A bit faster on good connections.",
            8: "Many connections at once; some sites slow you down.",
            16: "Very many connections; the site or your connection may refuse.",
        }.get(n, "")
        self.conc_note.setText(note)
        self.conc_note.setEnabled(n < 8)    # a warning reads in the normal colour

    def accept_with_current(self) -> None:
        """Test/UI hook: press Save with what the dialog shows now."""
        self._save()

    def _save(self) -> None:
        s = self._app.settings
        s.set_category_dirs({c: e.text() for c, e in self.category_edits.items()})
        self._app.set_concurrency(int(self.conc_combo.currentData()), save=False)
        self._app.set_exact_cut(self.exact_radio.isChecked(), save=False)
        s.max_running = int(self.running_spin.value())
        s.retries = int(self.retries_spin.value())
        s.convert_mp4 = self.convert_check.isChecked()
        s.limit_all_kib = clean_limit(self.limit_all_spin.value())
        s.limit_each_kib = clean_limit(self.limit_each_spin.value())
        s.keep_success = int(self.keep_spin.value())
        s.auto_clean_partials = self.clean_check.isChecked()
        s.partials_keep_hours = int(self.partial_spin.value())
        s.allow_no_audio = self.no_audio_check.isChecked()
        was_remembering = bool(s.remember_cookies)
        s.remember_cookies = self.remember_check.isChecked()
        if was_remembering and not s.remember_cookies:
            self._app.engine.links.forget_secrets()     # at once, on disk
        s.diagnostic_logging = self.diagnostics_check.isChecked()
        logging_setup.apply_diagnostics(s.diagnostic_logging)     # at once
        s.close_to_tray = self.tray_check.isChecked()
        s.autostart_login = self.autostart_check.isChecked()
        s.autostart_on_demand = self.on_demand_check.isChecked()
        s.theme = self.theme_combo.currentData()
        s.update_auto = self.auto_check.isChecked()
        s.update_when = self.when_combo.currentData()
        theme.apply(s.theme)          # the whole app at once, before the one save
        try:
            autostart.set_enabled(s.autostart_login)
        except OSError as exc:
            QMessageBox.warning(
                self, "Haulbay",
                f"Could not change starting at login: {exc}. Check the folder "
                "permissions and try again.")
            s.autostart_login = autostart.is_enabled()
            self.autostart_check.setChecked(s.autostart_login)
        if not s.save():
            QMessageBox.warning(
                self, "Haulbay",
                "Your settings could not be saved. They apply until Haulbay is "
                "closed; check that your settings folder can be written.")
        self.accept()
