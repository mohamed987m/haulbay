"""The system timer that starts Haulbay for a scheduled queue. Platform-specific (Linux, systemd): ONE user timer and its
service in `$XDG_CONFIG_HOME/systemd/user/`, no privileges. The service
starts Haulbay hidden in the tray with `--scheduled`; the app's own
30 s tick then starts the queue. Waking a sleeping computer is out of
scope (it needs root). Windows later: one Task Scheduler task.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import threading
from pathlib import Path

from . import paths, spawn, windows_overrides
from .autostart import command_line

log = logging.getLogger("haulbay")

NAME = "haulbay-schedule"
_lock = threading.Lock()        # one apply at a time (fixed .tmp names)
_applied: set = set()           # (timer path, text) the system took


def unit_dir() -> Path:
    return paths.config_dir().parent / "systemd" / "user"


def _system_unit_dir() -> Path | None:
    """Where the user's own systemd reads user units (not a sandbox's);
    None without an account entry (some containers)."""
    # shortcut: assumes systemd uses ~/.config; a user with their own XDG_CONFIG_HOME gets no timer (logged), revisit if anyone asks
    import pwd      # Unix only, like the rest of this module
    try:
        home = pwd.getpwuid(os.getuid()).pw_dir
    except KeyError:
        return None
    return Path(home) / ".config" / "systemd" / "user"


def _service_text() -> str:
    return ("[Unit]\nDescription=Start Haulbay for a scheduled queue\n\n"
            "[Service]\nType=simple\n"
            f"WorkingDirectory={str(spawn.program_dir()).replace('%', '%%')}\n"
            # systemd expands % and $ in ExecStart: doubled, they stay literal
            f"ExecStart={command_line('--tray', '--scheduled').replace('%', '%%').replace('$', '$$')}\n")


def _timer_text(calendar: list[str]) -> str:
    lines = "".join(f"OnCalendar={c}\n" for c in calendar)
    return ("[Unit]\nDescription=Start Haulbay before a scheduled queue\n\n"
            f"[Timer]\n{lines}Persistent=true\n\n[Install]\nWantedBy=timers.target\n")


def _systemctl(*args: str) -> bool:
    exe = shutil.which("systemctl")
    if exe is None:
        log.warning("no systemctl: a scheduled queue cannot start Haulbay while it is closed")
        return False
    own = _system_unit_dir()
    if own is None or unit_dir().resolve() != own.resolve():
        # a test or sandbox config must never change the user's real timers
        log.warning("the timer folder is not the user's own config (a test or sandbox run): "
                    "systemctl not called")
        return False
    try:
        done = subprocess.run([exe, "--user", *args], capture_output=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired) as e:
        log.warning("systemctl --user %s failed: %s", args[0], e.__class__.__name__)
        return False
    if done.returncode != 0:
        log.warning("systemctl --user %s failed (exit %s)", args[0], done.returncode)
    return done.returncode == 0


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def apply(calendar: list[str]) -> bool:
    """Make the timer fire at these `OnCalendar=` values (from
    `core.schedule.timer_calendar`); an empty list removes it. Nothing is
    called when the system already took these values (a failure is tried
    again next time). True when the system took it."""
    with _lock:
        return _apply(calendar)


def _apply(calendar: list[str]) -> bool:
    timer, service = unit_dir() / f"{NAME}.timer", unit_dir() / f"{NAME}.service"
    if not calendar:
        if not timer.exists() and not service.exists():
            return True
        _systemctl("disable", "--now", f"{NAME}.timer")
        for path in (timer, service):
            path.unlink(missing_ok=True)
        _applied.clear()
        return _systemctl("daemon-reload")
    text = _timer_text(calendar)
    key = (str(timer), text + _service_text())
    if key in _applied and timer.exists() and service.exists():
        return True
    if shutil.which("systemctl") is None:
        return _systemctl("daemon-reload")       # says why, writes nothing
    try:
        _write(service, _service_text())
        _write(timer, text)
    except OSError as e:        # a full or read-only disk
        log.warning("the schedule timer could not be written (%s): a scheduled queue "
                    "cannot start Haulbay while it is closed", e.strerror or e.__class__.__name__)
        return False
    ok = _systemctl("daemon-reload") and _systemctl("enable", "--now", f"{NAME}.timer")
    _applied.clear()
    if ok:
        _applied.add(key)
    return ok


windows_overrides(globals(), "start_timer", ("apply",))
