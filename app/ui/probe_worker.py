"""The download dialog's probe and size work: the probe thread
and its reaper, the live-probe set, `join_live_probes`, the size signals,
and `ProbeMixin` with the dialog's probe and size methods."""

from __future__ import annotations

import logging
import threading
import time

from PySide6.QtCore import QObject, QThread, Signal

from ..util import TimeParseError, parse_time
from . import view_model as vm

log = logging.getLogger("haulbay")


class _ProbeSignals(QObject):
    done = Signal(int, object)  # row index, hls/probe.ProbeResult


class SizeSignals(QObject):
    """A size answer from the app's size service (worker thread)
    to the dialog (GUI thread). A child of the dialog, so it is deleted with
    it, on the GUI thread."""
    ready = Signal(object, object)   # request key, core.stream_size.StreamSize or None


# Threads whose dialog went away while they were still probing. A QThread that
# is destroyed while running makes Qt abort ("QThread: Destroyed while thread
# is still running"), so the thread is kept referenced here - and never
# destroyed - until it reports that it finished.
_LIVE_PROBES: list = []


_LIVE_PROBES_LOCK = threading.Lock()


# a closing dialog must not wait out the network timeout
PROBE_CANCEL_TIMEOUT_MS = 500


# how long an already-running probe request may keep going after Cancel
PROBE_CANCEL_BUDGET_MS = 500


def join_live_probes(timeout_ms: int = 30000) -> None:
    """Call on app shutdown: joins threads whose dialog went away while they
    were still probing, so Qt never destroys a running QThread."""
    deadline = time.monotonic() + timeout_ms / 1000
    with _LIVE_PROBES_LOCK:
        threads = list(_LIVE_PROBES)
    for t in threads:
        if t.isRunning():
            t.wait(max(100, int((deadline - time.monotonic()) * 1000)))


class _ProbeThread(QThread):
    """Probes every (url, capture) pair; stops early when cancelled."""

    def __init__(self, streams, captures, tab_playlists=(), probe=None):
        super().__init__()
        self.streams, self.captures = streams, captures
        self.tab_playlists = list(tab_playlists or ())
        self._probe = probe            # the app facade's probe_stream
        self.sig = _ProbeSignals()
        self._cancelled = threading.Event()
        self._dl = threading.Lock()
        self._deadline = time.monotonic() + PROBE_CANCEL_TIMEOUT_MS / 1000

    def cancel(self) -> None:
        self._cancelled.set()

    def shorten_deadline(self, seconds: float) -> None:
        """Cut the in-flight request's remaining time budget."""
        with self._dl:
            self._deadline = time.monotonic() + seconds

    def run(self) -> None:
        for i, (url, cap) in enumerate(zip(self.streams, self.captures)):
            if self._cancelled.is_set():
                return
            # A closing dialog must not block: the remaining budget is
            # capped so Close returns quickly even against a server that
            # never answers.
            with self._dl:
                remaining = self._deadline - time.monotonic()
            timeout = max(0.2, min(remaining, 15.0)) \
                if self._cancelled.is_set() else 15.0
            try:
                result = self._probe(url, cap, timeout=timeout, tab_playlists=self.tab_playlists)
                _log_probe(i, len(self.streams), result)
                self.sig.done.emit(i, result)
            except Exception:
                if self._cancelled.is_set():
                    return
                raise


def _log_probe(i: int, total: int, result) -> None:
    """What each playlist of the click is, before any
    download (a hand test checks the window, not a download); counts only."""
    what = (f"a list of {len(result.qualities)} qualities" if result.ok and result.is_master
            else "a single quality" if result.ok else "not read")
    log.info("the window's playlist %d of %d: %s", i + 1, total, what)


class _ProbeReaper(QObject):
    """Drops a finished probe thread from the live list - on the MAIN thread.

    run() used to remove the thread from _LIVE_PROBES in its own finally, and
    that was often the last reference: the object then died INSIDE its own
    thread and __del__ waited on itself, which aborts Qt with
    "QThread::wait: Thread tried to wait on itself"
    / "Destroyed while thread is still running".

    The list therefore keeps the object referenced until the thread has
    finished, and this slot - connected to QThread.finished, and living in
    the main thread, so the call is queued there - drops that reference.
    No deleteLater() here on purpose: the Python wrapper (and the dialog's
    attribute) can outlive a deferred delete, and touching a wrapper whose
    C++ object is gone is exactly what crashes; dropping the last Python
    reference from the main thread destroys the C++ object from the main
    thread, which is safe once finished has fired.
    """

    def adopt(self) -> None:
        thread = self.sender()
        if not isinstance(thread, QThread):
            return
        with _LIVE_PROBES_LOCK:
            if thread in _LIVE_PROBES:
                _LIVE_PROBES.remove(thread)


_PROBE_REAPER = _ProbeReaper()


class ProbeMixin:
    """DownloadDialog methods that start, wait for and forget the probe, and ask
    the app for sizes."""

    def _start_probe(self) -> None:
        thread = _ProbeThread(self._streams, self._captures,
                              tab_playlists=self._tab_playlists or list(self._streams),
                              probe=self._app.probe_stream)
        thread.sig.done.connect(self._on_probe_done)
        # finished fires in the worker thread, but both slots live in the main
        # thread, so both run there: the dialog drops its reference first and
        # the reaper drops the list's reference second - never the thread's own
        thread.finished.connect(self._forget_probe_thread)
        thread.finished.connect(_PROBE_REAPER.adopt)
        with _LIVE_PROBES_LOCK:
            _LIVE_PROBES.append(thread)
        self._probe_thread = thread
        thread.start()

    def _forget_probe_thread(self) -> None:
        # the probe is over: the thread object may die now, from the main
        # thread - the only thread that may destroy a QThread
        self._probe_thread = None

    def _wait_for_probe(self, timeout_ms: int = PROBE_CANCEL_TIMEOUT_MS) -> None:
        """A closing dialog must never block on the network.

        The probe is cancelled first (remaining requests then use a 2 s
        timeout) and the wait is bounded, so Close returns quickly even
        against a server that never answers. If the thread is still running
        when we give up, it stays referenced here until it finishes, so Qt
        never destroys a running QThread.
        """
        thread = getattr(self, "_probe_thread", None)
        if thread is None or not thread.isRunning():
            return
        thread.cancel()              # no further requests after this one
        thread.shorten_deadline(PROBE_CANCEL_BUDGET_MS / 1000)
        thread.wait(timeout_ms)

    def _update_size(self) -> None:
        """The form's size line: the chosen quality's MEASURED size for
        the chosen range, "measuring..." until it is known, or "unknown"
        with the reason. Never a declared rate. Once
        measured, only this quality refines (`_start_refine`)."""
        i = self.stream_combo.currentIndex()
        index = self.stream_combo.itemData(i) if i >= 0 else None
        res = self._results[index] if isinstance(index, int) else None
        self._size_estimate, self._size_quality = None, 0
        self.size_label.setToolTip("")
        if res is None or not res.ok:
            self.size_label.setText("Size: reading the stream...")
            return
        full = self.radio_full.isChecked()
        start = end = None
        if not full:
            try:
                start = parse_time(self.start_edit.text())
                end = parse_time(self.end_edit.text())
            except TimeParseError:
                start = end = None
        key = self._size_key(index)
        if key is None:
            self.size_label.setText("Size: unknown")
            return
        if key not in self._size_answers:
            if key not in self._size_asked:
                self._ask_size(index, key)
            self.size_label.setText(f"Size: {vm.MEASURING}")
            return
        answer = self._size_answers[key]
        if answer is None or not answer.total:
            self.size_label.setText("Size: unknown")
            self.size_label.setToolTip(vm.measured_size_text(answer)[1])
            return
        total = answer.range_total(start, end, full) if (full or start is not None) else None
        if not total:
            self.size_label.setText("Size: unknown")
            return
        self._size_estimate, self._size_quality = total, answer.quality
        self.size_label.setText(f"Size: {vm.form_size_text(total, answer.quality, answer.media)}")
        self.size_label.setToolTip(vm.SIZE_TOOLTIPS.get(answer.quality, ""))
        self._start_refine(index, key)

    def _start_refine(self, index: int, key: tuple) -> None:
        """After the pick, the chosen quality (only) refines in
        the background; the refined answer moves the shown size at most
        once."""
        if getattr(self, "_quality_step", False) or key in self._refined \
                or getattr(self, "_closed", False):
            return
        refine = getattr(self._app.sizes, "refine", None)
        if refine is None:
            return
        self._stop_refine()
        self._refined.add(key)
        sig = self._size_sig

        def deliver(answer):
            try:
                sig.ready.emit(key + ("refined",), answer)
            except RuntimeError:        # the dialog is gone
                pass

        self._refine_stop = refine(self._streams[index], self._captures[index], deliver,
                                   variant_uri=key[1], audio_uri=key[2])

    def _stop_refine(self) -> None:
        stop = getattr(self, "_refine_stop", None)
        if stop is not None:
            stop.set()
        self._refine_stop = None

    def _size_key(self, index):
        if not isinstance(index, int) or getattr(self._app, "sizes", None) is None:
            return None
        track = self._current_audio() or {}
        return (index, self._current_quality_uri() or "", track.get("uri") or "")

    def _ask_size(self, index: int, key: tuple) -> None:
        """Ask the app's size service (its worker thread) once per stream,
        quality and audio track."""
        self._size_asked.add(key)
        sig = self._size_sig

        def deliver(answer):
            try:
                sig.ready.emit(key, answer)
            except RuntimeError:        # the dialog is gone
                pass

        self._app.sizes.request(self._streams[index], self._captures[index], deliver,
                                variant_uri=key[1], audio_uri=key[2])

    def _on_size_answer(self, key, answer) -> None:
        if getattr(self, "_closed", False):
            return             # the window is closed (parts released)
        if key and key[-1] == "refined":
            key = key[:-1]
            old = self._size_answers.get(key)
            if answer is None or not answer.total or old is None or not old.total:
                return
            if not answer.replaces(old):
                return                 # the shown size moves only beyond its error bar
            self._size_answers[key] = answer
            self._update_size()
            self._refresh_quality_step()
            return
        self._size_asked.discard(key)
        self._size_answers[key] = answer
        self._update_size()
        self._refresh_quality_step()     # the list shows measured sizes

    def size_text(self) -> str:
        """Test/UI hook: the size line as shown."""
        return self.size_label.text()

    def size_estimate(self) -> tuple:
        """Test/UI hook: (the total handed to the download, its quality)."""
        return self._size_estimate, self._size_quality
