"""The one Qt signal bridge.

Engine runners, the socket threads and the inspection worker publish their
events by emitting these signals; they never touch a widget. A widget slot
connected here runs on the GUI thread: Qt queues a signal emitted on another
thread to the receiver's thread (AutoConnection). The window's own render
coalescing (RENDER_COALESCE_MS, flicker fix) stays in the window.
"""

from __future__ import annotations

from PySide6.QtCore import QCoreApplication, QObject, Signal


class Bridge(QObject):
    detect_requested = Signal(object)     # DetectionRequest
    job_event = Signal(object)            # Job changed
    browser_status_changed = Signal()     # hub connect/disconnect
    waiting_for_browser = Signal(object)  # a job entered state "needs_link"
    resume_ready = Signal(object)         # RedetectOffer
    redetect_problem = Signal(str, str)   # job title, readable message
    focus_requested = Signal()            # a second launch asked for the window
    kept_scanned = Signal()               # the kept parts of stopped rows are counted
    file_requested = Signal(object)       # ipc.file_requests.FileOffer
    page_requested = Signal(str)          # a page address from the browser
    queue_note = Signal(str, str)         # queue name, a schedule note
    queue_finished = Signal(object, int, int)   # queue id, saved, failed
    converted = Signal(object, str, str)   # job id, new file or "", message


_KEPT: list = []     # bridges nothing else owns: never deleted before the process ends


def new_bridge() -> Bridge:
    """The App's bridge, owned by the Qt application object when there is
    one: runners, the kept-parts scan and the inspection worker
    hold the App, and a QObject whose last Python reference goes away on
    such a thread (or in a garbage collection that runs there) would be
    deleted there - the 5e-1 gate-2 segfault. Owned by Qt, it is deleted
    with the application, on the GUI thread. The App is built BEFORE the Qt
    application (main.py), and tests build Apps without one: then this
    module keeps it, so a late emit from a worker never meets a deleted
    object (cleanup: a crash when tests.test_engine_api ran on its own)."""
    bridge = Bridge(QCoreApplication.instance())
    if bridge.parent() is None:
        _KEPT.append(bridge)
    return bridge
