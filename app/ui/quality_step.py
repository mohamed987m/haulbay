"""The Download window's quality step:
the first step of the Download window lists the qualities, the
user's approved order. A double-click on one, or Download with it selected,
opens the form for that quality; one click only
selects; "Back to qualities" returns. No step when there is nothing to choose.

A mixin of `DownloadDialog` (like `ProbeMixin`): it uses the dialog's
probe results, quality combo, size answers and buttons."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QDialogButtonBox, QLabel, QListWidget,
                               QListWidgetItem, QVBoxLayout, QWidget)

from ..util import format_time
from . import view_model as vm

PLAYING = "playing"
VIDEO = Qt.UserRole + 1      # the row's video (stream index)


class QualityStepMixin:
    def _build_quality_step(self, layout) -> None:
        self.quality_page = QWidget()
        page = QVBoxLayout(self.quality_page)
        page.setContentsMargins(0, 0, 0, 0)
        self.quality_hint = QLabel("Reading the qualities...")
        self.quality_hint.setWordWrap(True)
        page.addWidget(self.quality_hint)
        self.quality_list = QListWidget()
        self.quality_list.setAccessibleName("Qualities")
        # one click only selects (a mis-click opens nothing);
        # a double-click opens the form; Enter presses Download (the dialog's
        # default button). Not itemActivated: some styles fire it on one click.
        self.quality_list.itemDoubleClicked.connect(self._pick_quality)
        page.addWidget(self.quality_list)
        layout.addWidget(self.quality_page)
        self._quality_step = True
        self._quality_step_for = None      # the stream index the list shows
        self._stream_picked = False        # the user picked a video's row
        self._auto_stream = None           # the video matching the playing one
        self._auto_rule = "none"           # the rule that chose _auto_stream

    def _add_back_button(self, buttons: QDialogButtonBox) -> None:
        self.back_button = buttons.addButton("Back to qualities",
                                             QDialogButtonBox.ResetRole)
        self.back_button.clicked.connect(self._show_quality_step)

    def on_quality_step(self) -> bool:
        """Test/UI hook: the first step is shown."""
        return self._quality_step

    def pick_current_quality(self) -> None:
        """Test/UI hook: as a click on the preselected quality (Enter)."""
        item = self.quality_list.currentItem()
        if item is not None:
            self._pick_quality(item)
        else:
            self._set_step(False)

    def download_button(self):
        """Test/UI hook: the Download button. On the quality step it opens
        the form for the selected quality, as a click does."""
        return self._buttons.button(QDialogButtonBox.Ok)

    def _set_step(self, quality_step: bool) -> None:
        self._quality_step = quality_step
        self.quality_page.setVisible(quality_step)
        self._form_page.setVisible(not quality_step)
        self.back_button.setVisible(not quality_step and self.quality_list.count() > 1)
        queue_button = getattr(self, "queue_button", None)
        if queue_button is not None:       # "Add to queue" belongs to the form
            queue_button.setVisible(not quality_step)
        if quality_step:
            self.quality_list.setFocus()

    def _show_quality_step(self) -> None:
        self._set_step(True)

    def _refresh_quality_step(self) -> None:
        """Called whenever the qualities of the chosen stream change: list
        them, or skip the step when there is nothing to choose."""
        i = self._stream_index()
        res = self._results[i] if i is not None else None
        if res is None or res is self._placeholder:
            return                      # still reading: keep "Reading the qualities..."
        rows = self._quality_rows(i)
        if len(rows) < 2:
            self.quality_list.clear()
            self._set_step(False)
            return
        item = self.quality_list.currentItem()
        keep = (item.data(VIDEO), item.data(Qt.UserRole)) if item is not None else None
        self.quality_list.clear()
        for video, n, text, hover in rows:
            item = QListWidgetItem(text)
            item.setToolTip(hover)
            item.setData(Qt.UserRole, n)
            item.setData(VIDEO, video)
            self.quality_list.addItem(item)
        if self._quality_step_for != i:
            self._quality_step_for = i
            keep = (i, getattr(res, "playing", None))
            self._set_step(True)
        self._select_row(keep)
        self.quality_hint.setText("Choose a quality (double-click it, or select it and press Download):")

    def _quality_rows(self, chosen: int) -> list[tuple]:
        """(video, quality index or None, text, hover) per row. One video:
        its qualities. Several: every readable video's qualities
        with its length first, the one matching the playing video first."""
        videos = [self.stream_combo.itemData(r) for r in range(self.stream_combo.count())]
        several = len(videos) > 1
        first = self._auto_stream if self._auto_stream in videos else chosen
        rows = []
        for video in [first] + [v for v in videos if v != first]:
            res = self._results[video]
            if res is self._placeholder or not res.ok:
                continue
            for n, q in (list(enumerate(res.qualities)) or [(None, None)]):
                size, hover = self._quality_size_text(video, res, q)
                if several:
                    parts = [format_time(res.duration) or "--:--"]
                    parts += [q.label] if q is not None else []
                    parts += [size] if size else []
                    text = " \u00b7 ".join(parts)
                else:
                    text = q.label + (f"   {size}" if size else "") if q is not None else ""
                if video == first and n is not None and n == getattr(res, "playing", None):
                    text += f"   ({PLAYING})"
                rows.append((video, n, text, hover))
        return rows if several else [r for r in rows if r[1] is not None]

    def _select_row(self, keep) -> None:
        """Select the row of (video, quality), else that video's first row."""
        rows = [(it.data(VIDEO), it.data(Qt.UserRole))
                for it in map(self.quality_list.item, range(self.quality_list.count()))]
        row = rows.index(keep) if keep in rows else next(
            (r for r, (v, _n) in enumerate(rows) if keep and v == keep[0]), 0)
        self.quality_list.setCurrentRow(row)

    def _row_audio_uri(self, video, res, q) -> str:
        """The audio track a row's size is measured with: the chosen one for
        the chosen video, else that video's default track (never
        another video's track)."""
        if video == self._stream_index():
            return (self._current_audio() or {}).get("uri") or ""
        group = q.audio_group if q is not None else None
        tracks = [t for t in res.audio_tracks if group and t["group"] == group]
        pick = [t for t in tracks if t["key"] == res.audio_choice] or tracks
        return (pick[0].get("uri") or "") if pick else ""

    def _quality_size_text(self, index, res, q) -> tuple[str, str]:
        """(text, hover): this quality's measured size, "measuring..."
        until its answer, or "size unknown" with the reason; nothing
        without a size service. Asks for it when it was not asked yet."""
        if getattr(self._app, "sizes", None) is None:
            return "", ""
        key = (index, (q.uri if q is not None else "") or "", self._row_audio_uri(index, res, q))
        if key not in self._size_answers:
            if key not in self._size_asked:
                self._ask_size(index, key)
            return vm.MEASURING, ""
        return vm.measured_size_text(self._size_answers[key])

    def _pick_quality(self, item) -> None:
        n, video = item.data(Qt.UserRole), item.data(VIDEO)
        self._stream_picked = True          # the user's video stays chosen
        row = self.stream_combo.findData(video)
        if row >= 0 and video != self._stream_index():
            self.stream_combo.setCurrentIndex(row)
        if isinstance(n, int) and 0 <= n < self.quality_combo.count():
            self.quality_combo.setCurrentIndex(n)
        self._select_row((video, n))        # Back shows the row the user picked
        # after the key event that picked it, so the Enter that
        # chose a quality never also presses the (then visible) Download
        QTimer.singleShot(0, lambda: self._set_step(False))
