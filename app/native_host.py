#!/usr/bin/env python3
"""Firefox native-messaging host for Haulbay.

Firefox starts this process only for the extension ID registered in
~/.mozilla/native-messaging-hosts/haulbay.json, so every message it
carries comes from our extension (FR-010). It bridges the extension's
length-prefixed stdio protocol to the app's Unix socket (one JSON per line).

This script must never print anything to stdout except framed messages.
"""

from __future__ import annotations

import json
import os
import shlex
import socket
import struct
import sys
import threading
import time
from pathlib import Path

# Firefox starts this file as a script: make the `app` package importable so
# the socket path comes from the one rule in app/platform/paths.py.
# A script start also puts app/ itself first on sys.path, where the package
# app/platform would hide the standard library's `platform`: drop it.
_HERE = Path(__file__).resolve().parent
sys.path[:] = [p for p in sys.path if not p or Path(p).resolve() != _HERE]
sys.path.insert(0, str(_HERE.parent))

from app import QUIT_MARK_NAME  # noqa: E402
from app.core.lifecycle import mark_is_fresh  # noqa: E402
from app.platform import channel as _channel  # noqa: E402
from app.platform import console as _console  # noqa: E402
from app.platform import foreground as _foreground  # noqa: E402
from app.platform import paths as _paths  # noqa: E402
from app.platform import spawn as _spawn  # noqa: E402

SOCKET_ENV = "HAULBAY_SOCK"


def socket_path() -> str:
    """HAULBAY_SOCK, else exactly where the app binds (paths.socket_path)."""
    return os.environ.get(SOCKET_ENV) or str(_paths.socket_path())


def autostart_enabled() -> bool:
    if os.environ.get("HAULBAY_NO_AUTOSTART") == "1":
        return False
    try:
        data = json.loads(_paths.settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    if not isinstance(data, dict):
        return True          # not a settings object: the default
    value = data.get("autostart_on_demand", True)
    return value if isinstance(value, bool) else True


def launch_app() -> bool:
    """Start the app once, detached, in tray mode. Tests stub the command."""
    override = os.environ.get("HAULBAY_LAUNCHER")
    command = shlex.split(override) if override else _spawn.app_command("--tray")
    return _spawn.launch_detached(command)


# a quitting app gets this long to finish before the host starts a new one
QUIT_WAIT_SECONDS = 5.0


def quit_mark(path: str) -> Path:
    """The app's "shutting down" mark, next to the socket."""
    return Path(path).parent / QUIT_MARK_NAME


def wait_out_quit(path: str, timeout: float = QUIT_WAIT_SECONDS) -> bool:
    """True when no app is quitting (any more): no mark, a mark older than
    30 s (stale, ignored), or one that disappeared within `timeout`. While a
    fresh mark exists the host never starts a second app."""
    mark = quit_mark(path)
    deadline = time.monotonic() + timeout
    while mark_is_fresh(mark):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)
    return True


def wait_for_socket(path: str, timeout: float = 6.0) -> socket.socket | None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _channel.exists(path):
            sock = _connect(path, min(1.0, max(0.05, deadline - time.monotonic())))
            if sock is not None:
                return sock
        time.sleep(0.05)
    return None


def _connect(path: str, timeout: float = 1.0) -> socket.socket | None:
    # No socket file: the app is certainly not running. Reply at once instead
    # of making the popup wait through a retry loop.
    if not _channel.exists(path):
        return None
    deadline = time.monotonic() + timeout
    delay = 0.05
    while True:
        try:
            return _channel.connect(path)
        except OSError:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return None
            time.sleep(min(delay, remaining))
            delay = min(delay * 2, 0.25)


def send_framed(out, obj) -> None:
    data = json.dumps(obj, separators=(",", ":")).encode("utf-8")
    out.write(struct.pack("<I", len(data)))
    out.write(data)
    out.flush()


def main() -> int:
    _console.binary_stdio()
    if "--print-socket" in sys.argv[1:]:
        print(socket_path())
        return 0
    path = socket_path()
    sock = None
    if _channel.exists(path):
        sock = _connect(path, 1.0)
    # a leftover socket file from a crashed app must not block the launch
    message = "The Haulbay app is not running."
    if sock is None and autostart_enabled():
        if not wait_out_quit(path):
            message = "The Haulbay app is closing. Try again in a moment."
        elif launch_app():
            sock = wait_for_socket(path, 6.0)
    if sock is None:
        # App not running: tell the extension so it can warn the user (FR-011)
        try:
            send_framed(sys.stdout.buffer, {
                "v": 2, "type": "error", "code": "app-not-running",
                "ok": False, "error": "app-not-running",
                "message": message,
            })
        except OSError:
            pass
        return 1

    stop = threading.Event()

    def stdin_to_sock() -> None:
        try:
            while not stop.is_set():
                raw_len = sys.stdin.buffer.read(4)
                if not raw_len or len(raw_len) < 4:
                    break
                (n,) = struct.unpack("<I", raw_len)
                payload = b""
                while len(payload) < n:
                    chunk = sys.stdin.buffer.read(n - len(payload))
                    if not chunk:
                        break
                    payload += chunk
                if len(payload) < n:
                    break
                _foreground.allow(sock)    # Windows: the app may come to the front
                sock.sendall(payload + b"\n")
        except OSError:
            pass
        finally:
            stop.set()

    def sock_to_stdout() -> None:
        try:
            buf = b""
            while not stop.is_set():
                chunk = sock.recv(65536)
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    if line.strip():
                        send_framed(sys.stdout.buffer, json.loads(line.decode("utf-8")))
        except (OSError, ValueError):
            pass
        finally:
            stop.set()

    t1 = threading.Thread(target=stdin_to_sock, daemon=True)
    t2 = threading.Thread(target=sock_to_stdout, daemon=True)
    t1.start()
    t2.start()
    while not stop.is_set():
        time.sleep(0.2)
    try:
        sock.close()
    except OSError:
        pass
    return 0


def run() -> None:
    """The entry of the script and of the packaged host. It ends the process
    at once: the stdin thread may still be blocked reading from the browser,
    and Python's normal shutdown then aborts on the stdin lock that thread
    holds (SIGABRT: "closed unexpectedly" on quitting the app)."""
    code = main()
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except (OSError, ValueError):
            pass
    os._exit(code)


if __name__ == "__main__":
    run()
