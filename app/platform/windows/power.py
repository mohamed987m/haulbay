"""Shutting the computer down for a finished queue.
Platform-specific (Windows): allowed when the account holds the shutdown
privilege; `shutdown /s /t 0` after the app's own 60 s countdown."""

from __future__ import annotations

import logging
import subprocess

from . import paths, spawn, winapi

log = logging.getLogger("haulbay")


def can_power_off() -> tuple[bool, str]:
    try:
        allowed = winapi.has_privilege("SeShutdownPrivilege")
    except OSError:
        allowed = False
    if allowed:
        return True, "This computer lets Haulbay shut it down."
    return False, "The system does not allow it: this account may not shut the computer down."


def power_off() -> tuple[bool, str]:
    """Shut down now (reason: planned, other). (done, the refusal in plain words).
    Never from a test or sandbox run (a test once switched the
    computer off)."""
    if paths.is_sandboxed():
        log.warning("a test or sandbox run: the computer is not shut down")
        return False, "Haulbay could not shut down the computer: this is a test run."
    try:
        done = subprocess.run([spawn.system_tool("shutdown.exe"), "/s", "/t", "0",
                               "/d", "p:0:0"], capture_output=True, timeout=15,
                              **spawn.popen_kwargs())
    except (OSError, subprocess.TimeoutExpired) as e:
        log.warning("shutdown failed: %s", e.__class__.__name__)
        return False, "Haulbay could not shut down the computer: the system refused."
    if done.returncode == 0:
        return True, ""
    log.warning("power off refused (exit %s)", done.returncode)
    return False, "Haulbay could not shut down the computer: the system refused."
