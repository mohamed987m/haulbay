"""The download confirmation dialog (FR-005, FR-006, FR-013, FR-014).

Flow per spec: click the button on the player -> ask for full video or a
part -> if a part, the user picks from/to; qualities, duration, output
folder and file name are shown for confirmation.
"""

from __future__ import annotations

import os

from PySide6.QtCore import Qt
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog,
    QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QMessageBox,
    QPushButton, QRadioButton, QVBoxLayout, QWidget,
)

from ..core.naming import default_filename
from ..platform import paths
from ..util import TimeParseError, format_time, parse_time
from . import layout as fit
from . import stream_pick, subtitle_row, theme
from .probe_worker import ProbeMixin, SizeSignals, join_live_probes
from .quality_step import QualityStepMixin

# `join_live_probes` stays importable from here (app/main.py uses it)
__all__ = ["DownloadDialog", "join_live_probes"]

NO_FFMPEG_NOTE = (
    "ffmpeg was not found on this system. The exact cut mode and MP4 output need "
    "ffmpeg - install it with 'sudo apt install ffmpeg' (or pip install "
    "imageio-ffmpeg). You can still save the raw .ts stream."
)


# the dialog is never narrower than this nor than its widest row
MIN_WIDTH = 520


class DownloadDialog(QualityStepMixin, ProbeMixin, QDialog):
    def __init__(self, app, title: str, streams: list[tuple],
                 position: float | None, preferred: str = "", source_note: str = "",
                 video_duration: float | None = None, parent=None,
                 tab_playlists=None, candidates=None, page_subtitles=None):
        super().__init__(parent)
        self._app = app
        self._title = title
        self._streams = [u for u, _ in streams]
        self._captures = [c for _, c in streams]
        self._results: list = [app.no_probe_result()] * len(streams)
        self._placeholder = self._results[0] if self._results else None
        # the tab's playlists with their load times (the playing quality)
        self._tab_playlists = list(tab_playlists or [])
        # maybe hidden playlists; hidden again once they fail
        self._candidates = set(candidates or ())
        self._page_subtitles = list(page_subtitles or [])   # the page's files
        self._position = position
        self._video_duration = video_duration
        self._filename_dirty = False
        self._previewing_name = False  # our own setText is not a user edit
        self._preferred = preferred
        self.setWindowTitle(f"Download - {title}")
        self._build_ui(source_note)
        # never narrower than the widest row (at least 520 px) and
        # never shorter than the wrapped lines need at the current width
        fit.fit_min_size(self, MIN_WIDTH)
        self._start_probe()

    # ---- UI -------------------------------------------------------------

    def _build_ui(self, source_note: str) -> None:
        layout = QVBoxLayout(self)

        self.title_label = QLabel(self._title)
        self.title_label.setTextFormat(Qt.PlainText)  # never render page HTML
        self.title_label.setWordWrap(True)
        layout.addWidget(self.title_label)

        if source_note:
            note = QLabel(source_note)
            note.setWordWrap(True)
            note.setForegroundRole(QPalette.PlaceholderText)   # quiet text
            layout.addWidget(note)

        # the quality step first, then the form (one window)
        self._build_quality_step(layout)
        self._form_page = QWidget()
        page = QVBoxLayout(self._form_page)
        page.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._form_page)

        form = QFormLayout()

        # no Stream box in the form; the quality list chooses the
        # video. This hidden combo only holds the chosen one.
        self.stream_combo = QComboBox(self)
        self.stream_combo.hide()
        self.stream_combo.currentIndexChanged.connect(self._on_stream_changed)
        self._form = form

        self.quality_combo = QComboBox()
        self.quality_combo.currentIndexChanged.connect(self._update_name_preview)
        self.quality_combo.currentIndexChanged.connect(self._update_size)
        self.quality_combo.currentIndexChanged.connect(
            lambda _i: self._fill_audio_combo(self._results[self._stream_index()]
                                              if self._stream_index() is not None else None))
        self.quality_combo.setAccessibleName("Quality")
        form.addRow("Quality:", self.quality_combo)

        self.audio_combo = QComboBox()
        self.audio_combo.currentIndexChanged.connect(self._on_audio_changed)
        form.addRow("Audio:", self.audio_combo)

        self.subtitle_combo = subtitle_row.make(form)

        self.duration_label = QLabel("reading the stream...")
        form.addRow("Length:", self.duration_label)
        # the size BEFORE Download, updated with quality, sound, range
        self.size_label = QLabel("Size: reading the stream...")
        self.size_label.setObjectName("size-line")
        form.addRow("", self.size_label)
        self._size_estimate = None
        self._size_quality = 0
        self._size_answers: dict = {}       # request key -> StreamSize or None
        self._size_asked: set = set()       # keys asked, answer not here yet
        self._refined: set = set()          # keys whose refining started
        self._closed = False
        self._refine_stop = None
        self._size_sig = SizeSignals(self)
        self._size_sig.ready.connect(self._on_size_answer)
        page.addLayout(form)

        # full vs part
        mode_box = QGroupBox("How much do you want?")
        mode_layout = QHBoxLayout(mode_box)
        self.radio_full = QRadioButton("Full video")
        self.radio_part = QRadioButton("Part of it")
        self.radio_full.setChecked(True)
        self.radio_full.toggled.connect(self._on_mode_toggled)
        mode_layout.addWidget(self.radio_full)
        mode_layout.addWidget(self.radio_part)
        mode_layout.addStretch(1)
        page.addWidget(mode_box)

        range_form = QFormLayout()
        self.start_edit = QLineEdit()
        self.start_edit.setPlaceholderText("like 5:20, 01:02:03, 320 or 95m")
        self.end_edit = QLineEdit()
        self.end_edit.setPlaceholderText("empty = to the end")
        self.start_edit.textChanged.connect(self._validate)
        self.end_edit.textChanged.connect(self._validate)
        range_form.addRow("From:", self.start_edit)
        range_form.addRow("To:", self.end_edit)
        self.range_hint = QLabel("")
        self.range_hint.setWordWrap(True)
        range_form.addRow("", self.range_hint)
        self._range_widgets = [self.start_edit, self.end_edit]
        page.addLayout(range_form)

        # exact cut option (FR-014)
        self.exact_check = QCheckBox("Exact cut (slower, frame-accurate start)")
        self.exact_check.setChecked(self._app.settings.exact_cut)
        self.exact_check.toggled.connect(self._update_name_preview)
        page.addWidget(self.exact_check)

        # output
        out_form = QFormLayout()
        self.folder_edit = QLineEdit(self._app.settings.folder_for("Video"))
        self.folder_edit.setMinimumWidth(240)
        self.folder_edit.setAccessibleName("Save to")
        browse = QPushButton("Browse...")
        browse.setAccessibleName("Browse for the folder")
        fit.keep_natural_width(browse)
        browse.clicked.connect(self._pick_folder)
        container = QWidget()
        row = QHBoxLayout(container)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.folder_edit, 1)
        row.addWidget(browse)
        out_form.addRow("Save to:", container)
        # the folder above becomes the video location in Settings
        self.remember_check = QCheckBox("Remember this as the video location")
        out_form.addRow("", self.remember_check)
        self.name_edit = QLineEdit()
        self.name_edit.textChanged.connect(self._on_name_edited)
        out_form.addRow("File name:", self.name_edit)
        page.addLayout(out_form)

        self.warning_label = QLabel("")
        self.warning_label.setWordWrap(True)
        theme.set_tone(self.warning_label, "warning")
        page.addWidget(self.warning_label)

        buttons = QDialogButtonBox(QDialogButtonBox.Cancel | QDialogButtonBox.Ok)
        buttons.button(QDialogButtonBox.Ok).setText("Download")
        buttons.accepted.connect(self._download_pressed)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._buttons = self.button_box = buttons
        self._add_back_button(buttons)
        self._set_step(True)

        self._on_mode_toggled()

    def event(self, event) -> bool:
        result = super().event(event)
        if event.type() in fit.FIT_EVENTS:
            fit.fit_min_size(self, MIN_WIDTH)
        return result

    def closeEvent(self, event) -> None:
        self._wait_for_probe()
        super().closeEvent(event)

    def done(self, code: int) -> None:
        self._wait_for_probe()
        self._closed = True       # a late size answer starts nothing
        self._stop_refine()
        sizes = getattr(self._app, "sizes", None)
        if not code and sizes is not None and hasattr(sizes, "release"):
            for url in set(self._streams):   # closed without a download
                sizes.release(url)
        super().done(code)

    # ---- probe -----------------------------------------------------------

    def _on_probe_done(self, index: int, result) -> None:
        if index >= len(self._results):
            return
        self._results[index] = result
        # every result may merge entries (a master arriving late takes its
        # variants in). Until the user picks a row, the video
        # matching the playing one's length is chosen again with every answer
        # (chosen on the first answer alone, the intro won)
        self._refresh_stream_combo(keep_index=self._stream_picked)

    def _entries(self) -> list[int]:
        """The stream indexes to offer: ONE entry per video (through
        hls/streams.group_streams and the facade): a playlist listed in
        a detected master goes under that master."""
        items = [(url, res.parsed if res.ok else None)
                 for url, res in zip(self._streams, self._results)
                 if not (url in self._candidates and res is not self._placeholder
                         and not res.ok)] or \
            [(url, None) for url in self._streams]
        group = getattr(self._app, "group_streams", None)
        if group is None:
            return list(range(len(self._streams)))
        leaders = []
        for g in group(items):
            if g.url in self._streams:
                leaders.append(self._streams.index(g.url))
        return leaders or list(range(len(self._streams)))

    def _refresh_stream_combo(self, keep_index: bool = False) -> None:
        prev = self.stream_combo.currentIndex()
        prev_stream = self.stream_combo.itemData(prev) if prev >= 0 else None
        self.stream_combo.blockSignals(True)
        self.stream_combo.clear()
        entries = self._entries()
        for n, i in enumerate(entries, 1):
            res = self._results[i]
            # never a raw playlist address
            if len(entries) == 1:
                label = "From the video you are playing"
            else:
                label = f"Stream {n} of {len(entries)}"
                if res.ok and res.duration:
                    label += f" - {format_time(res.duration)}"
            self.stream_combo.addItem(label, i)
        keep_row = self.stream_combo.findData(prev_stream) if prev_stream is not None else -1
        if keep_index and keep_row >= 0:
            self.stream_combo.setCurrentIndex(keep_row)     # the stream the user has
        elif keep_index and 0 <= prev < self.stream_combo.count():
            # select the preferred/first stream again after filling
            for row in range(self.stream_combo.count()):
                if self._results[self.stream_combo.itemData(row)].ok:
                    self.stream_combo.setCurrentIndex(row)
                    break
        else:   # the rule that chose is kept for the log
            row, self._auto_rule = stream_pick.pick(
                [(self._streams[i], self._results[i]) for i in entries], self._preferred,
                self._video_duration, dict(self._tab_playlists))
            if row is not None:
                self.stream_combo.setCurrentIndex(row)
            self._auto_stream = self.stream_combo.currentData()   # listed first
        self.stream_combo.blockSignals(False)
        self._on_stream_changed()

    def _current_quality_data(self):
        data = self.quality_combo.currentData()
        return data if isinstance(data, dict) else None

    def _current_quality_uri(self):
        data = self._current_quality_data()
        return data["uri"] if data else None

    def _current_quality_attrs(self):
        data = self._current_quality_data()
        return data["attrs"] if data else None

    def _current_quality_index(self):
        data = self._current_quality_data()
        return data["index"] if data else None

    def _current_audio(self):
        data = self.audio_combo.currentData()
        return data if isinstance(data, dict) and "key" in data else None

    def _current_audio_key(self):
        data = self._current_audio()
        return data["key"] if data else None

    def _current_audio_name(self):
        data = self._current_audio()
        return data["name"] if data else ""

    def _stream_index(self) -> int | None:
        """The stream behind the selected entry (entries are grouped:
        the row number is not the stream index)."""
        data = self.stream_combo.itemData(self.stream_combo.currentIndex())
        return data if isinstance(data, int) and 0 <= data < len(self._results) else None

    def _on_stream_changed(self) -> None:
        i = self._stream_index()
        res = self._results[i] if i is not None else None
        self.quality_combo.blockSignals(True)
        self.quality_combo.clear()
        if res and res.ok:
            for i, q in enumerate(res.qualities):
                # the URI alone is not enough: a real site re-signs its URIs on
                # every fetch, so carry the attributes and the position too
                self.quality_combo.addItem(
                    q.desc, {"uri": q.uri, "attrs": q.attrs,
                             "index": q.master_index, "audio_group": q.audio_group})
        self.quality_combo.blockSignals(False)
        self._fill_audio_combo(res)
        self.stream_combo.setEnabled(self.stream_combo.count() > 1)
        self._validate()
        self._refresh_quality_step()

    def _fill_audio_combo(self, res) -> None:
        """Every audio track as 'name - language', preselecting the track the
        browser plays (audio.choose_audio followed the tab's playlists)."""
        before = self.audio_combo.currentData() or {}     # the user's pick, if any
        self.audio_combo.blockSignals(True)
        self.audio_combo.clear()
        # only the chosen quality's own tracks (what the engine downloads)
        group = (self.quality_combo.currentData() or {}).get("audio_group")
        tracks = [t for t in (res.audio_tracks if res else []) if group and t["group"] == group]
        if tracks:
            for t in tracks:
                self.audio_combo.addItem(t["label"], t)
            same = (before.get("name"), before.get("language"))   # kept across qualities
            pick = ([i for i, t in enumerate(tracks) if (t["name"], t["language"]) == same]
                    or [i for i, t in enumerate(tracks) if t["key"] == res.audio_choice]
                    or [i for i, t in enumerate(tracks) if t["name"] == res.audio_choice_name]
                    or [0])
            self.audio_combo.setCurrentIndex(pick[0])
            self.audio_combo.setEnabled(True)
        else:
            self.audio_combo.addItem("Only one audio track in this stream")
            self.audio_combo.setEnabled(False)
        self.audio_combo.blockSignals(False)
        warning = (getattr(res, "audio_warning", "") or "") if res else ""
        subtitle_row.fill(self.subtitle_combo, res, self._page_subtitles)
        self.warning_label.setText(warning)

    def _on_audio_changed(self) -> None:
        self._validate()

    # ---- mode / range ------------------------------------------------------

    def _on_mode_toggled(self) -> None:
        part = self.radio_part.isChecked()
        for w in self._range_widgets:
            w.setEnabled(part)
        if part and not self.start_edit.text() and self._position:
            self.start_edit.setText(format_time(self._position))
        self._validate()
        self._update_name_preview()

    def _duration(self) -> float | None:
        i = self._stream_index()
        res = self._results[i] if i is not None else None
        if res and res.duration:
            return res.duration
        return self._video_duration

    def _validate(self) -> None:
        ok_button = self._buttons.button(QDialogButtonBox.Ok)
        msg = ""
        duration = self._duration()
        have_duration = bool(duration)
        self.duration_label.setText(
            format_time(duration) if have_duration else "unknown so far")
        i = self._stream_index()
        probe_ready = i is not None and self._results[i].ok

        if self.radio_part.isChecked():
            try:
                start = parse_time(self.start_edit.text())
                end = parse_time(self.end_edit.text())
            except TimeParseError as e:
                msg = str(e)
            else:
                if start is None:
                    msg = "Enter a start time (or switch to 'Full video')."
                elif end is not None and end <= start:
                    msg = "The end time must come after the start time."
                elif have_duration and start >= duration:
                    msg = (f"The start time is past the end of the video "
                           f"(total length {format_time(duration)}).")
                elif have_duration and end is not None and end > duration:
                    msg = (f"The end time is past the end of the video "
                           f"(total length {format_time(duration)}).")
        elif not self._app.ffmpeg_available():
            msg = NO_FFMPEG_NOTE
        can_download = probe_ready and (not msg or msg == NO_FFMPEG_NOTE)
        self.range_hint.setText(msg)
        self._update_size()
        ok_button.setEnabled(can_download)
        if not probe_ready:
            ok_button.setToolTip("Still reading the stream - please wait.")
        else:
            ok_button.setToolTip("" if can_download else "Fix the highlighted problem first.")
        self._update_name_preview()

    def _on_name_edited(self) -> None:
        if not self._previewing_name:
            self._filename_dirty = True
        self._validate()

    def _update_name_preview(self) -> None:
        if self._filename_dirty:
            return
        mode = "full" if self.radio_full.isChecked() else "part"
        try:
            start = parse_time(self.start_edit.text()) if mode == "part" else None
            end = parse_time(self.end_edit.text()) if mode == "part" else None
        except TimeParseError:
            return
        if mode == "full" or (start is None and end is None):
            base = default_filename(self._title, None, None)
        else:
            base = default_filename(self._title, start, end)
        self._previewing_name = True
        try:
            self.name_edit.setText(base)
        finally:
            self._previewing_name = False

    def _pick_folder(self) -> None:
        current = self.folder_edit.text() or self._app.settings.folder_for("Video")
        path = QFileDialog.getExistingDirectory(self, "Choose output folder",
                                                paths.nearest_existing(current))
        if path:
            self.folder_edit.setText(path)

    # ---- result -------------------------------------------------------------

    def accept_with_current(self) -> None:
        """Test/UI hook: press Download with what the dialog shows now."""
        self._confirm()

    def probe_finished(self) -> bool:
        """Test/UI hook: True when no probe thread of this dialog is running."""
        thread = getattr(self, "_probe_thread", None)
        return thread is None or thread.isFinished()

    def _pick_facts(self, stream_index: int, mode: str, start, end) -> str:
        """The stream picked, by which rule, the lengths."""
        try:
            rows = [self.stream_combo.itemData(r) for r in range(self.stream_combo.count())]
            return stream_pick.facts([(i, self._results[i]) for i in rows], stream_index,
                                     self._auto_stream, self._auto_rule,
                                     self._video_duration, mode, start, end)
        except Exception:       # noqa: BLE001 - a log line never stops the press
            return ""

    def _download_pressed(self) -> None:
        # Download on the quality list opens the form for the
        # selected quality, never a download (before the list is read: the form's message)
        if self._quality_step and self.quality_list.count() > 0:
            self.pick_current_quality()
            return
        self._confirm()

    def _confirm(self) -> None:
        i = self.stream_combo.currentIndex()
        stream_index = self.stream_combo.itemData(i)
        if not isinstance(stream_index, int) or not 0 <= stream_index < len(self._streams):
            # Download pressed before any probe result arrived: the combo is
            # still empty and indexing it aborted the app
            QMessageBox.information(
                self, "Still reading the stream",
                "The stream list is not ready yet - please wait a moment "
                "and press Download again.")
            return
        duration = self._duration()
        mode = "full" if self.radio_full.isChecked() else "range"
        try:
            start = parse_time(self.start_edit.text()) if mode == "range" else None
            end = parse_time(self.end_edit.text()) if mode == "range" else None
        except TimeParseError as e:
            QMessageBox.warning(self, "Check the times", str(e))
            return
        if mode == "range":
            if start is None:
                QMessageBox.warning(self, "Check the times",
                                    "Enter a start time, or choose 'Full video'.")
                return
            if end is not None and end <= start:
                QMessageBox.warning(self, "Check the times",
                                    "The end time must come after the start time.")
                return
            if duration and start >= duration:
                QMessageBox.warning(
                    self, "Check the start time",
                    f"The start time is past the end of the video "
                    f"(total length {format_time(duration)}).")
                return
            if duration and end is not None and end > duration:
                QMessageBox.warning(
                    self, "Check the end time",
                    f"The end time is past the end of the video "
                    f"(total length {format_time(duration)}).")
                return

        # a typed "~/..." is the home folder, never a folder named "~"
        out_dir = (os.path.expanduser(self.folder_edit.text().strip())
                   or self._app.settings.folder_for("Video"))
        if not os.path.isdir(out_dir):
            try:
                os.makedirs(out_dir, exist_ok=True)
            except OSError as e:
                QMessageBox.critical(
                    self, "Cannot use that folder",
                    f"'{out_dir}' could not be created: {e.strerror or e}. "
                    "Pick another folder.")
                return
        if not os.access(out_dir, os.W_OK):
            QMessageBox.critical(
                self, "Folder is read-only",
                f"'{out_dir}' is not writable. Choose another folder for downloads.")
            return

        self.result_data = {
            "mode": mode,
            "start": start,
            "end": end,
            "quality": self.quality_combo.currentText().split("  (")[0],
            "quality_uri": self._current_quality_uri(),
            "quality_attrs": self._current_quality_attrs(),
            "quality_index": self._current_quality_index(),
            "audio_key": self._current_audio_key(),
            "audio_name": self._current_audio_name(),
            **subtitle_row.chosen(self.subtitle_combo),
            "exact": self.exact_check.isChecked(),
            "out_dir": out_dir,
            "filename": self.name_edit.text().strip() or default_filename(self._title, start, end),
            "stream_url": self._streams[stream_index],
            # the PROBED playlist duration: the video identity uses it
            "duration": self._results[stream_index].duration,
            "size_estimate": self._size_estimate,
            "size_quality": self._size_quality,
            # the measured answer and its audio track (the download takes them over)
            "audio_uri": (self._current_audio() or {}).get("uri") or "",
            "size_answer": self._size_answers.get(self._size_key(stream_index)),
            "to_queue": getattr(self, "to_queue", None),   # "Add to queue"
            "pick": self._pick_facts(stream_index, mode, start, end),
        }
        if not self.result_data["quality_uri"]:
            self.result_data["quality_uri"] = self.result_data["stream_url"]
        if self.result_data["quality_index"] is None:
            self.result_data["quality_index"] = 0
        if self.remember_check.isChecked():     # saved once, atomically
            self._app.settings.category_dirs["Video"] = out_dir
            if not self._app.settings.save():
                QMessageBox.warning(self, "Not remembered", "The video location could not "
                                    "be saved. It applies until Haulbay is closed.")
        self.accept()
