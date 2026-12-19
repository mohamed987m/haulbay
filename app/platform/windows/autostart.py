"""Start at login on Windows: the per-user Run value.
Platform-specific (Windows); the seam is app/platform/autostart.py. A value
the user switched off in Task Manager (StartupApproved) is left switched
off while installed: Haulbay never fights that; only an unregister removes
that note too."""

from __future__ import annotations

import logging
import subprocess
from pathlib import PureWindowsPath

from . import paths, winapi

log = logging.getLogger("haulbay")

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
VALUE = "Haulbay"


def entry_path() -> PureWindowsPath:
    """Where the entry lives, for messages (a registry value, not a file)."""
    return PureWindowsPath("HKEY_CURRENT_USER", RUN_KEY, VALUE)


def command_line() -> str:
    from .. import spawn            # the seam: the shared app command
    return subprocess.list2cmdline(spawn.app_command("--tray"))


def _real_value(value: str) -> bool:
    return value == VALUE and paths.is_sandboxed()


def is_enabled(value: str = VALUE) -> bool:
    if _real_value(value):
        return False
    reg = winapi.winreg()
    try:
        with reg.OpenKey(reg.HKEY_CURRENT_USER, RUN_KEY) as key:
            reg.QueryValueEx(key, value)
        return True
    except OSError:
        return False


def set_enabled(enabled: bool, value: str = VALUE) -> bool:
    """True when the Run value now matches `enabled`."""
    if _real_value(value):
        log.warning("a test or sandbox run: the login start is not changed")
        return False
    reg = winapi.winreg()
    try:
        with reg.CreateKey(reg.HKEY_CURRENT_USER, RUN_KEY) as key:
            if enabled:
                reg.SetValueEx(key, value, 0, reg.REG_SZ, command_line())
            else:
                _delete_value(reg, key, value)
        return True
    except OSError as e:
        log.warning("the login start could not be changed (%s)", e.__class__.__name__)
        return False


def forget_approval(value: str = VALUE) -> None:
    """Remove Task Manager's on/off note for the value (unregister only)."""
    if _real_value(value):
        return
    reg = winapi.winreg()
    try:
        with reg.OpenKey(reg.HKEY_CURRENT_USER, APPROVED_KEY, 0, reg.KEY_SET_VALUE) as key:
            _delete_value(reg, key, value)
    except OSError:
        pass


def _delete_value(reg, key, value: str) -> None:
    try:
        reg.DeleteValue(key, value)
    except FileNotFoundError:
        pass
