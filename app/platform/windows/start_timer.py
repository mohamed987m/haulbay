"""Task Scheduler tasks. Platform-specific (Windows).

Two per-user tasks, both "run only when the user is logged on", least
privilege: "Haulbay schedule" starts Haulbay hidden before a scheduled
queue (the same `schedule.timer_calendar` strings as the Linux timer), and
"Haulbay start" (no trigger) is the host's way to start the app when Windows
refuses the breakaway. `schtasks /Create /XML` takes a UTF-16 file.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import tempfile
import threading
from datetime import date
from xml.sax.saxutils import escape

from . import paths, spawn

log = logging.getLogger("haulbay")

NAME = "Haulbay schedule"
START_TASK = spawn.START_TASK
_lock = threading.Lock()
_applied: set = set()

_DAILY = re.compile(r"^\*-\*-\* (\d\d:\d\d):00$")
_ONCE = re.compile(r"^(\d{4}-\d\d-\d\d) (\d\d:\d\d):00$")


def triggers_xml(calendar: list[str], today: date | None = None) -> str:
    """Task triggers for the Linux `OnCalendar=` strings of
    `schedule.timer_calendar`: "*-*-* HH:MM:00" every day,
    "YYYY-MM-DD HH:MM:00" once."""
    today = today or date.today()
    out = []
    for line in calendar:
        daily, once = _DAILY.match(line), _ONCE.match(line)
        if daily:
            out.append(f"<CalendarTrigger><StartBoundary>{today.isoformat()}T{daily.group(1)}:00"
                       "</StartBoundary><Enabled>true</Enabled>"
                       "<ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>"
                       "</CalendarTrigger>")
        elif once:
            out.append(f"<TimeTrigger><StartBoundary>{once.group(1)}T{once.group(2)}:00"
                       "</StartBoundary><Enabled>true</Enabled></TimeTrigger>")
        else:
            log.warning("schedule: an unknown calendar value was skipped")
    return "".join(out)


def task_xml(command: list[str], triggers: str = "", folder: str = "",
             description: str = "Haulbay") -> str:
    exe, args = command[0], subprocess.list2cmdline(command[1:])
    workdir = f"<WorkingDirectory>{escape(folder)}</WorkingDirectory>" if folder else ""
    return ('<?xml version="1.0" encoding="UTF-16"?>\n'
            '<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">'
            f"<RegistrationInfo><Description>{escape(description)}</Description></RegistrationInfo>"
            f"<Triggers>{triggers}</Triggers>"
            '<Principals><Principal id="Author"><LogonType>InteractiveToken</LogonType>'
            "<RunLevel>LeastPrivilege</RunLevel></Principal></Principals>"
            "<Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>"
            "<DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>"
            "<StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>"
            "<StartWhenAvailable>true</StartWhenAvailable>"
            "<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>"
            "<AllowStartOnDemand>true</AllowStartOnDemand><Enabled>true</Enabled></Settings>"
            '<Actions Context="Author"><Exec>'
            f"<Command>{escape(exe)}</Command><Arguments>{escape(args)}</Arguments>{workdir}"
            "</Exec></Actions></Task>")


def _schtasks(*args: str, absent_ok: bool = False) -> bool:
    """`absent_ok`: a failure is quiet when the task (args[2]) is not there;
    exit 1 is every error and the words follow the language, so it is asked.
    A query that cannot run proves nothing: the warning stays."""
    try:
        done = subprocess.run([spawn.system_tool("schtasks.exe"), *args], capture_output=True,
                              timeout=15, **spawn.popen_kwargs())
    except (OSError, subprocess.TimeoutExpired) as e:
        log.warning("schtasks %s failed: %s", args[0], e.__class__.__name__)
        return False
    if done.returncode != 0 and not (absent_ok and _query(args[2]) not in (0, None)):
        log.warning("schtasks %s failed (exit %s)", args[0], done.returncode)
    return done.returncode == 0


def create(name: str, command: list[str], triggers: str = "", folder: str = "") -> bool:
    """Make (or replace) the task `name` for this user (never a real
    Haulbay task from a test or sandbox run)."""
    if not _account_ok(name):
        return False
    fd, path = tempfile.mkstemp(suffix=".xml", prefix="haulbay-task-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(task_xml(command, triggers, folder, name).encode("utf-16"))   # with BOM
        return _schtasks("/Create", "/TN", name, "/XML", path, "/F")
    except OSError as e:
        log.warning("the task file could not be written (%s)", e.__class__.__name__)
        return False
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def exists(name: str) -> bool:
    """Whether this user has the task (a query: changes nothing)."""
    return _query(name) == 0


def _query(name: str) -> int | None:
    """schtasks /Query's exit code (0: the task is there), None when it cannot run."""
    try:
        return subprocess.run([spawn.system_tool("schtasks.exe"), "/Query", "/TN", name],
                              capture_output=True, timeout=15, **spawn.popen_kwargs()).returncode
    except (OSError, subprocess.TimeoutExpired):
        return None


def delete(name: str) -> bool:
    """Remove the task; False also when there was none (or when a test or
    sandbox run names a real Haulbay task)."""
    if not _account_ok(name):
        return False
    return _schtasks("/Delete", "/TN", name, "/F", absent_ok=True)


def _account_ok(name: str) -> bool:
    if name in (NAME, START_TASK) and paths.is_sandboxed():
        log.warning("a test or sandbox run: the task %r is not changed", name)
        return False
    return True


def apply(calendar: list[str], name: str = NAME) -> bool:
    """Make the schedule task fire at these values; an empty list removes it.
    Nothing is called when Windows already took the same values."""
    if not _account_ok(name):
        return False
    with _lock:
        if not calendar:
            _applied.clear()
            delete(name)
            return True
        triggers = triggers_xml(calendar)
        key = (name, triggers)
        if key in _applied:
            return True
        ok = create(name, _seam_spawn().app_command("--tray", "--scheduled"), triggers,
                    str(_seam_spawn().program_dir()))
        _applied.clear()
        if ok:
            _applied.add(key)
        return ok


def make_start_task(name: str = START_TASK) -> bool:
    """The on-demand task the host runs when Windows refuses the breakaway."""
    return create(name, _seam_spawn().app_command("--tray"), "",
                  str(_seam_spawn().program_dir()))


def _seam_spawn():
    from .. import spawn        # the seam: the shared app command and folder
    return spawn
