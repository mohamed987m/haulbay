"""Send one `hello` to a native-messaging host the way Firefox does (4-byte
length, JSON) and print the reply's type (an install check).

    python tools/host_hello.py <path to haulbay-host[.exe]>

Exit 0 when the app answered `welcome`; 1 otherwise (the reply is printed).

    python tools/host_hello.py --hold <path to haulbay-host[.exe]>

Keeps the host running as Firefox does, linked to a private stand-in app
(the uninstall must end it). Prints "the host was ended"
and exits 0 once something ends it; exit 1 when it still runs after 180 s.
"""

from __future__ import annotations

import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

HELLO = {"v": 2, "type": "hello", "protocol": 2, "id": "install-check",
         "extension_version": "install-check"}


def ask(command: list[str], timeout: float = 30) -> dict:
    """The host's first framed reply, {"type": "no answer"} after `timeout`."""
    body = json.dumps(HELLO).encode()
    proc = subprocess.Popen(command + ["manifest.json", "install-check@haulbay"],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    box = {}

    def read():
        head = proc.stdout.read(4)
        if len(head) == 4:
            box["reply"] = json.loads(proc.stdout.read(struct.unpack("<I", head)[0]))

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    try:
        proc.stdin.write(struct.pack("<I", len(body)) + body)
        proc.stdin.flush()
        reader.join(timeout)
    except OSError:
        pass
    finally:
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(min(5, timeout))
        except subprocess.TimeoutExpired:
            proc.kill()
    return box.get("reply", {"type": "no answer"})


def hold(command: list[str], timeout: float = 180.0, started=None) -> int:
    """Run the host linked to a stand-in app on a private channel
    (HAULBAY_SOCK; HAULBAY_NO_AUTOSTART, so the real app never starts), with
    its stdin held open, until something ends it. 0: it was ended within
    `timeout`; 1: it still ran (stopped here); 2: it never linked up."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from app.platform import channel

    with tempfile.TemporaryDirectory(prefix="haulbay-hold-") as tmp:
        address = os.path.join(tmp, "hold.sock")
        listener = channel.listen(address)
        listener.settimeout(1.0)
        env = dict(os.environ, HAULBAY_SOCK=address, HAULBAY_NO_AUTOSTART="1")
        proc = subprocess.Popen(command + ["manifest.json", "install-check@haulbay"],
                                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, env=env)
        conn = None
        try:
            deadline = time.monotonic() + 15
            while conn is None and proc.poll() is None and time.monotonic() < deadline:
                try:
                    conn, _ = listener.accept()
                except socket.timeout:
                    pass
            if conn is None:
                print("the host never linked up", flush=True)
                return 2
            print(f"holding the host (process {proc.pid})", flush=True)
            if started:
                started(proc)
            try:
                proc.wait(timeout)
            except subprocess.TimeoutExpired:
                print("the host was still running", flush=True)
                return 1
            print("the host was ended", flush=True)
            return 0
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            for thing in (proc.stdin, conn, listener):
                try:
                    if thing is not None:
                        thing.close()
                except OSError:
                    pass


def main() -> int:
    if sys.argv[1] == "--hold":
        return hold([sys.argv[2]])
    reply = ask([sys.argv[1]])
    print("host answered:", reply.get("type"), reply.get("code", ""))
    return 0 if reply.get("type") == "welcome" else 1


if __name__ == "__main__":
    sys.exit(main())
