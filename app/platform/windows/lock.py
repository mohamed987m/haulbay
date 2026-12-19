"""Single instance on Windows: a named mutex.
Platform-specific (Windows). `Local\\` is per logon session, so each user
of the machine has their own; the installer checks the same name
(AppMutex) before it replaces or removes the program."""

from __future__ import annotations

import hashlib

from . import paths, winapi

MUTEX_NAME = r"Local\Haulbay-instance"
_held = None          # the mutex handle, held for the process lifetime


def mutex_name() -> str:
    """The real name, or one of its own for a sandboxed run (other data
    folders), so a test never holds off the real app or the installer."""
    if not paths.is_sandboxed():
        return MUTEX_NAME
    from .. import paths as seam    # the seam: the data folder in use
    key = str(seam.state_dir()).lower().encode("utf-8")
    return f"{MUTEX_NAME}-{hashlib.sha256(key).hexdigest()[:16]}"


def take_instance_lock(name: str | None = None) -> bool:
    """False when another Haulbay of this session holds it. When Windows
    makes no mutex at all, the channel check alone decides (as on Linux)."""
    global _held
    handle, already = winapi.create_mutex(name or mutex_name())
    if handle is None:
        return True
    if already:
        winapi.close_handle(handle)
        return False
    _held = handle
    return True


def release_instance_lock() -> None:
    global _held
    if _held is not None:
        winapi.close_handle(_held)
        _held = None
