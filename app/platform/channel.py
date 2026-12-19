"""The local channel between the app and its native-messaging host.
FR-010, principle 3. Platform-specific spot: Linux
uses a Unix socket, 0600, at `paths.socket_path()`; Windows
(app/platform/windows/channel.py) a named pipe for this user only, named
after the same path.

The objects returned by `listen` and `connect` are used like sockets:
`accept`, `recv`, `sendall`, `settimeout`, `close`.
"""

from __future__ import annotations

import socket
from pathlib import Path

from . import private, windows_overrides


def exists(path) -> bool:
    """Something may listen at `path` (no file: certainly nothing)."""
    return Path(path).exists()


def listen(path):
    """Listen at `path`, replacing a crashed app's leftover; owner-only."""
    path = Path(path)
    if path.exists():
        try:
            path.unlink()
        except OSError:
            pass
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.bind(str(path))
    try:
        private.chmod(path, 0o600)
    except OSError:
        pass
    sock.listen(8)
    return sock


def connect(path, timeout: float | None = None):
    """One connection attempt (raises OSError when nothing answers);
    `timeout` stays set on the returned connection."""
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout)
        sock.connect(str(path))
    except OSError:
        sock.close()
        raise
    return sock


def describe(path) -> str:
    """How the doctor names the channel: here the socket file."""
    return str(path)


windows_overrides(globals(), "channel", ("exists", "listen", "connect", "describe"))   # the named pipe
