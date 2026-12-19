"""Single-instance lock (Linux/POSIX: fcntl.flock)."""

from __future__ import annotations

import os

from .. import LOCK_FILE_NAME
from . import paths, windows_overrides

_INSTANCE_LOCK = None  # the open lock file, held for the process lifetime


def take_instance_lock() -> bool:
    """Linux/POSIX: an exclusive, non-blocking fcntl.flock on a lock file next
    to the socket, taken BEFORE the socket is bound, so two launches at the
    same moment can never both run. False = someone holds it."""
    global _INSTANCE_LOCK
    import fcntl

    path = paths.socket_path().parent / LOCK_FILE_NAME
    try:
        fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        return True  # no lock possible: fall back to the socket check alone
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return False
    _INSTANCE_LOCK = fd
    return True


def release_instance_lock() -> None:
    """Give the lock back (Quit): the "shutting down" mark is
    removed only after this, so a new launch never meets a held lock."""
    global _INSTANCE_LOCK
    import fcntl

    if _INSTANCE_LOCK is None:
        return
    try:
        fcntl.flock(_INSTANCE_LOCK, fcntl.LOCK_UN)
        os.close(_INSTANCE_LOCK)
    except OSError:
        pass
    _INSTANCE_LOCK = None


windows_overrides(globals(), "lock", ("take_instance_lock", "release_instance_lock"))
