"""Shutting the computer down for a finished queue. Platform-specific (Linux, systemd-logind): `busctl` asks logind
`CanPowerOff`, then `PowerOff(false)` - no password prompt, inhibitors
respected; the system's own polkit rule decides. No new dependency (no
QtDBus). Windows later: InitiateSystemShutdownEx.
"""

from __future__ import annotations

import logging
import re
import shutil
import subprocess

from . import windows_overrides

log = logging.getLogger("haulbay")

_LOGIN1 = ("org.freedesktop.login1", "/org/freedesktop/login1",
           "org.freedesktop.login1.Manager")
_BLOCKED = "another program is blocking it."
_PASSWORD = "it would ask for a password, which Haulbay does not do."


def _busctl(*method: str, timeout: float = 10) -> subprocess.CompletedProcess | None:
    exe = shutil.which("busctl")       # through PATH only: a test's fake always wins
    if exe is None:
        return None
    try:
        return subprocess.run([exe, "call", *_LOGIN1, *method],
                              capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        log.warning("busctl %s failed: %s", method[0], e.__class__.__name__)
        return None


def can_power_off() -> tuple[bool, str]:
    """(allowed, a plain sentence for the queue window)."""
    if shutil.which("busctl") is None:
        return False, "The system does not allow it: busctl (systemd) is not installed."
    done = _busctl("CanPowerOff", timeout=3)    # asked from the window: never long
    m = re.search(r'"([\w-]+)"', done.stdout if done is not None else "")
    answer = m.group(1) if m else ""
    if answer == "yes":
        return True, "This computer lets Haulbay shut it down."
    if "inhibit" in answer:
        return False, "The system does not allow it now: " + _BLOCKED
    if answer.startswith("challenge"):
        return False, "The system does not allow it: " + _PASSWORD
    if not answer:
        return False, "The system did not answer."
    return False, "The system does not allow it."


def power_off() -> tuple[bool, str]:
    """Ask logind to power off now. (done, the refusal in plain words)."""
    done = _busctl("PowerOff", "b", "false")
    if done is not None and done.returncode == 0:
        return True, ""
    err = (done.stderr if done is not None else "").lower()
    log.warning("power off refused (%s)", "no busctl" if done is None else done.returncode)
    if "inhibit" in err:
        why = _BLOCKED
    elif "auth" in err or "denied" in err or "access" in err:
        why = _PASSWORD
    elif done is None:
        why = "busctl (systemd) is not available."
    else:
        why = "the system refused."
    return False, "Haulbay could not shut down the computer: " + why


windows_overrides(globals(), "power", ("can_power_off", "power_off"))
