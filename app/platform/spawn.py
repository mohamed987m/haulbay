"""Starting programs: Haulbay's own (the app, the native-messaging host) and
helpers such as ffmpeg.

Frozen (PyInstaller, `sys.frozen`) the programs are siblings in one folder:
`haulbay` and `haulbay-host`. From source the app is `python -m app.main`
in the repository. Platform-specific spot: Linux starts
the app in a new session; Windows (app/platform/windows/spawn.py) uses
creation flags instead.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

from . import SYSTEM, windows_overrides

APP_PROGRAM = "haulbay"
HOST_PROGRAM = "haulbay-host"


def frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def program_dir() -> Path:
    """Frozen: the folder of both programs; from source: the repository."""
    if frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent.parent


def program(name: str) -> Path:
    """A frozen sibling program by its base name (`.exe` added on Windows)."""
    return program_dir() / (name + (".exe" if SYSTEM == "win32" else ""))


def app_command(*args: str) -> list[str]:
    """The command that starts the app with `args`."""
    if frozen():
        return [str(program(APP_PROGRAM)), *args]
    return [sys.executable, "-m", "app.main", *args]


def launch_detached(command: list[str]) -> bool:
    """Start `command` in the program folder, detached from the caller (its
    own session, no terminal streams), so it outlives the native host."""
    try:
        subprocess.Popen(command, cwd=str(program_dir()), stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
        return True
    except OSError:
        return False


def popen_kwargs(low: bool = False) -> dict:
    """Extra keyword arguments for every child process (`subprocess.run`,
    `Popen`). Linux: none (low priority goes into the command through
    `low_priority`). Windows: no console window, and below-normal priority
    when `low` (ffmpeg, ffprobe)."""
    return {}


def low_priority(cmd: list[str]) -> list[str]:
    """`cmd` to run at low priority (the save step's ffmpeg must
    never load a busy machine). Linux: `nice -n 10` and `ionice -c 3` (idle
    disk use) in front, each only when it is installed; both replace
    themselves with the program, so the process stays the one started.
    Elsewhere unchanged (Windows: BELOW_NORMAL_PRIORITY_CLASS in the
    creation flags)."""
    if not SYSTEM.startswith("linux"):
        return list(cmd)
    prefix = []
    if shutil.which("nice"):
        prefix += ["nice", "-n", "10"]
    if shutil.which("ionice"):
        prefix += ["ionice", "-c", "3", "-t"]
    return prefix + list(cmd)


windows_overrides(globals(), "spawn", ("launch_detached", "low_priority", "popen_kwargs"))
