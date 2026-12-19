"""Convert to MP4 for a saved video that is not an MP4.

The copy runs on a worker thread (`core.convert_later`); the result comes
back through the bridge (`converted`), so no widget is touched off the GUI
thread. A file that is no longer where it was saved is asked for once.
"""

from __future__ import annotations

import logging
import os
import threading

from PySide6.QtWidgets import QFileDialog, QMessageBox

from ..core import convert_later
from ..platform import paths
from . import view_model as vm

log = logging.getLogger("haulbay")

BUSY = vm.CONVERT_BUSY
STARTED = vm.CONVERTING
KEPT = "The original was kept: it has subtitle tracks an MP4 copy cannot carry."
UNEXPECTED = "The file could not be converted; it was left as it is."


class ConvertMixin:
    def _convert_later(self, job_id, facts) -> None:
        busy = self.__dict__.setdefault("_converting", set())
        if job_id in busy:
            self._notice(BUSY)
            return
        path = facts.path
        if not os.path.isfile(path):
            path, _filter = QFileDialog.getOpenFileName(
                self, "Where is the saved file now?",
                paths.nearest_existing(os.path.dirname(path)),
                "Video (" + " ".join("*" + e for e in convert_later.VIDEO_EXTS)
                + ");;All files (*)")
            if not path:
                return
        # a row whose MP4 came out over twice the size warns first
        allow_big = convert_later.TOO_BIG_START in (facts.note or "")
        if allow_big and QMessageBox.question(
                self, "Convert to MP4",
                "This video's MP4 comes out more than twice the original's size. Convert "
                "anyway? The MP4 then normally replaces the original.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        busy.add(job_id)
        self._notice(STARTED)
        engine, signal = self._app.engine, self._app.signals.converted

        def work() -> None:
            try:
                new = convert_later.convert_saved(path, allow_big=allow_big)
            except convert_later.ConvertError as e:
                if str(e).startswith(convert_later.TOO_BIG_START):
                    try:
                        engine.note_not_converted(job_id, str(e))
                    except Exception as e2:  # noqa: BLE001
                        log.warning("could not mark the row: %s", e2.__class__.__name__)
                signal.emit(job_id, "", str(e))
                return
            except Exception as e:  # noqa: BLE001 - said to the user, no traceback
                log.warning("convert to MP4 failed: %s", e.__class__.__name__)
                signal.emit(job_id, "", UNEXPECTED)
                return
            try:      # the copy worked and the .ts is gone: never say "left as it is"
                engine.note_converted(job_id, new)
            except Exception as e:  # noqa: BLE001
                log.warning("could not record the converted file: %s", e.__class__.__name__)
            signal.emit(job_id, new, KEPT if os.path.exists(path) else "")

        threading.Thread(target=work, daemon=True, name="convert-mp4").start()

    def _on_converted(self, job_id, new_path: str, error: str) -> None:
        self.__dict__.setdefault("_converting", set()).discard(job_id)
        if new_path:
            error = f"Converted: {os.path.basename(new_path)}. {error}".strip()
        self._notice(error)
        self._refresh_history()
        self._render_jobs()
        self._update_buttons()
