"""Owner-only files and folders (principle 2). Platform-specific
spot: Linux sets the mode bits; on Windows the profile's
inherited ACL (you, SYSTEM, Administrators) already keeps them private and
`os.chmod` only toggles read-only, so both are no-ops there.
"""

from __future__ import annotations

import os

from . import SYSTEM

_POSIX = SYSTEM != "win32"


def chmod(path, mode: int) -> None:
    """`os.chmod` on Linux (raising as it does); nothing on Windows."""
    if _POSIX:
        os.chmod(path, mode)


def fchmod(fd: int, mode: int) -> None:
    """`os.fchmod` on Linux (raising as it does); nothing on Windows."""
    if _POSIX:
        os.fchmod(fd, mode)
