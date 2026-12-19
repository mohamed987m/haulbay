"""Quit.

`shutdown(engine, deadline=5.0)` is the one way the app stops, from the tray,
the window, SIGINT and SIGTERM alike:

1. write the "shutting down" mark next to the socket (0600), so the native
   host does not start a second app while this one is closing; `remove_quit_mark()` is the very last step of the
   process, after the single-instance lock is released;
2. refuse new work;
3. write every job that is not resting as `cancelled` (reason `quit`)
   synchronously, store first - so the next start shows "cancelled" even if
   the process is killed right after;
4. signal every cancel token (the runners stop at the next check, also in
   back-off sleeps, planning fetches and ffmpeg);
5. stop the extension server;
6. join the runners against ONE shared deadline, then go on regardless:
   the job threads are daemon threads, so a runner stuck in a stalled read
   cannot hold the process; its late results are refused by the state table;
7. scrub the captures and flush the history.

A paused job is written as cancelled too: its
runner ends with the app, so after the restart it is a stopped row that
Continue goes on from, never a dead "paused" one.
"""

from __future__ import annotations

import logging
import os
import signal
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from ..platform import paths, private

log = logging.getLogger("haulbay")

QUIT = "quit"
DEADLINE = 5.0


@dataclass
class ShutdownReport:
    cancelled: int = 0          # jobs written as cancelled
    still_running: int = 0      # runners alive when the deadline passed
    seconds: float = 0.0


def write_quit_mark() -> Path | None:
    """The "shutting down" mark: a small 0600 file next to the socket."""
    mark = paths.quit_mark_path()
    try:
        mark.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(mark), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, f"{os.getpid()}\n".encode())
        finally:
            os.close(fd)
        private.chmod(mark, 0o600)
        return mark
    except OSError:
        log.warning("could not write the shutting-down mark")
        return None


MARK_STALE_SECONDS = 30.0


def mark_is_fresh(mark, now=None) -> bool:
    """True while a mark exists and is younger than 30 s (an older one was
    left by a crash and is ignored)."""
    try:
        age = (now if now is not None else time.time()) - Path(mark).stat().st_mtime
    except OSError:
        return False
    return age < MARK_STALE_SECONDS


def remove_quit_mark() -> None:
    try:
        paths.quit_mark_path().unlink()
    except FileNotFoundError:
        pass
    except OSError:
        log.warning("could not remove the shutting-down mark")


_once = threading.Lock()


def shutdown(engine, deadline: float = DEADLINE, *, server=None,
             clock=time.monotonic) -> ShutdownReport:
    """Stop everything within `deadline` seconds; safe to call twice (the
    second call returns the first report)."""
    with _once:
        if engine.quit_report is not None:
            return engine.quit_report
        start = clock()
        report = ShutdownReport()
        write_quit_mark()
        log.info("shutdown: started (deadline %.0f s)", deadline)
        report.cancelled = engine.quit_jobs(QUIT)
        if server is not None:
            try:
                server.stop()
            except Exception:
                log.exception("shutdown: the extension server did not stop cleanly")
        report.still_running = engine.join_all(start + deadline, clock)
        engine.shutdown()
        report.seconds = clock() - start
        log.info("shutdown: %d job(s) cancelled, %d runner(s) abandoned, %.1f s",
                 report.cancelled, report.still_running, report.seconds)
        engine.quit_report = report
        return report


class StopRequest:
    """The stop flag SIGINT/SIGTERM set. Lock-free on
    purpose: the handler interrupts the main thread between two bytecodes,
    possibly while that thread holds a lock (`threading.Event.set` needs the
    lock its own `wait` holds: a deadlock) or is half-way through a log
    write. So `set` only assigns; the main thread polls, logs and quits."""

    def __init__(self):
        self.signum = 0
        self._taken = False

    def set(self, signum: int = signal.SIGTERM) -> None:
        self.signum = signum

    def is_set(self) -> bool:
        return bool(self.signum)

    def wait(self, step: float = 0.1) -> None:
        while not self.signum:
            time.sleep(step)

    def take(self) -> bool:
        """On the main thread: True once after a stop was requested; logs
        which signal it was."""
        if not self.signum or self._taken:
            return False
        self._taken = True
        log.info("shutdown: signal %s received", signal.Signals(self.signum).name)
        return True
