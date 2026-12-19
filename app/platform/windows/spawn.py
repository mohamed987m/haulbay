"""Child processes on Windows. Platform-specific
(Windows); the seam is app/platform/spawn.py. No console window for any
child, ffmpeg below normal priority, and the host's start of the app
outside Firefox's job (breakaway; when Windows refuses it, the on-demand
"Haulbay start" task)."""

from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path

from . import winapi as w

log = logging.getLogger("haulbay")

START_TASK = "Haulbay start"
_LAUNCH_FLAGS = (w.CREATE_BREAKAWAY_FROM_JOB | w.DETACHED_PROCESS
                 | w.CREATE_NEW_PROCESS_GROUP | w.CREATE_NO_WINDOW)


def low_priority(cmd: list[str]) -> list[str]:
    """Unchanged: on Windows the priority is a creation flag (popen_kwargs)."""
    return list(cmd)


def popen_kwargs(low: bool = False) -> dict:
    """For every subprocess call: no console window; `low` for ffmpeg."""
    flags = w.CREATE_NO_WINDOW | (w.BELOW_NORMAL_PRIORITY_CLASS if low else 0)
    return {"creationflags": flags}


def system_tool(name: str) -> str:
    """A Windows program by its full System32 path (never one found on PATH)."""
    return str(Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / name)


def run_task(name: str) -> bool:
    """Start a Task Scheduler task now (the scheduler is its parent)."""
    try:
        done = subprocess.run([system_tool("schtasks.exe"), "/Run", "/TN", name],
                              capture_output=True, timeout=15, **popen_kwargs())
    except (OSError, subprocess.TimeoutExpired) as e:
        log.warning("schtasks /Run failed: %s", e.__class__.__name__)
        return False
    if done.returncode != 0:
        log.warning("schtasks /Run failed (exit %s)", done.returncode)
    return done.returncode == 0


def launch_detached(command: list[str], task: str = START_TASK) -> bool:
    """Start `command` in the program folder, detached from the host.
    Firefox ends the host's whole job when the port closes; breakaway leaves
    the job (Firefox 51+ allows it). Refused (error 5): the on-demand task
    that `--register` made."""
    from .. import spawn        # the seam: the program folder
    try:
        subprocess.Popen(command, cwd=str(spawn.program_dir()), stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         close_fds=True, creationflags=_LAUNCH_FLAGS)
        return True
    except OSError as e:
        if getattr(e, "winerror", None) != w.ERROR_ACCESS_DENIED:
            log.warning("could not start Haulbay: %s", e.__class__.__name__)
            return False
    log.info("breakaway refused: starting Haulbay through the scheduled task")
    return run_task(task)
