"""Stop requests from outside and the stack dump.
Platform-specific spot: Linux uses
SIGINT/SIGTERM for the one Quit and SIGUSR1 for the stack dump; Windows has
neither (Qt's commitDataRequest runs the Quit there, T14) and the stack
dump is a no-op.
"""

from __future__ import annotations

import faulthandler
import logging
import os
import signal
from pathlib import Path

from . import paths, private, windows_overrides

log = logging.getLogger("haulbay")


def install_signal_handlers(on_signal) -> None:
    """SIGINT and SIGTERM call `on_signal(signum)` instead of killing the
    process half-way. The handler does nothing else: a log call there can
    raise "reentrant call" when the signal lands in a log write, which lost
    the stop before `on_signal` ran, and `on_signal` must
    take no lock (`StopRequest.set`). Must be called on the main thread."""
    def handler(signum, _frame):
        on_signal(signum)

    signal.signal(signal.SIGINT, handler)
    signal.signal(signal.SIGTERM, handler)


STACKS_FILE = "haulbay-stacks.txt"
_stack_file = None      # kept open: faulthandler writes to it from the signal handler


def install_stack_dump(path=None):
    """`kill -USR1 <pid>` appends the Python stack of every thread to a
    private file (0600) in the state folder: evidence for a hang
    without stopping the app. faulthandler writes it from the signal itself,
    so it works while the main thread is stuck. PLATFORM-SPECIFIC (Unix
    signals): a no-op where there
    is no SIGUSR1. Returns the file, or None."""
    global _stack_file
    if not hasattr(signal, "SIGUSR1"):
        return None
    target = Path(path) if path else paths.state_dir() / STACKS_FILE
    try:
        paths.ensure_private_dir(target.parent)
        fd = os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        private.chmod(target, 0o600)
        _stack_file = os.fdopen(fd, "a", encoding="utf-8")
        faulthandler.register(signal.SIGUSR1, file=_stack_file, all_threads=True)
    except OSError:
        log.warning("the stack dump on SIGUSR1 is not available")
        return None
    return target


def install(qt_app, quit_fn) -> None:
    """Run the one Quit (`quit_fn`) when the desktop session ends. Linux:
    nothing here, the session's SIGTERM already does it (install_signal_handlers).
    Windows: Qt's commitDataRequest."""


windows_overrides(globals(), "quit", ("install",))
