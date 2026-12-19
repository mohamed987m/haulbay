"""FakeFirefox: profiles, add-on entries, a fake /proc and a fake native port.
Everything lives under a temporary root; the real ~/.mozilla
and ~/snap are never read.

Add-on entries: an installed, signed
add-on writes the entry shape of `tests/fixtures/addon_entries.json` (taken
from a real profile, neutral values), with `active` / `userDisabled` /
`appDisabled` set per state. A TEMPORARY add-on (about:debugging) writes NO
entry at all - in the real sample the temporary copy that was connected live
had no entry while the signed one with the same id said `active: false`.
States: "enabled", "installed_inactive" (the real sample: active false, not
disabled), "user_disabled", "app_disabled", "temporary" (no entry).
"""

from __future__ import annotations

import json
import socket
import time
from pathlib import Path

from app.platform import channel
from app import ADDON_ID

STATES = ("enabled", "installed_inactive", "user_disabled", "app_disabled",
          "temporary")
ENTRIES = Path(__file__).with_name("addon_entries.json")


class FakeFirefox:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.home = self.root / "home"
        self.proc = self.root / "proc"
        self.home.mkdir(parents=True, exist_ok=True)
        self.proc.mkdir(parents=True, exist_ok=True)
        self._sections: dict[Path, list[str]] = {}

    # ---- profiles --------------------------------------------------------

    def _base(self, snap: bool) -> Path:
        if snap:
            return self.home / "snap" / "firefox" / "common" / ".mozilla" / "firefox"
        return self.home / ".mozilla" / "firefox"

    def profile(self, name: str = "abc.default", *, snap: bool = False,
                relative: bool = True, default: bool = True,
                install_section: bool = False) -> Path:
        base = self._base(snap)
        folder = base / name if relative else self.root / "elsewhere" / name
        folder.mkdir(parents=True, exist_ok=True)
        sections = self._sections.setdefault(base, [])
        n = sum(1 for s in sections if s.startswith("[Profile"))
        text = (f"[Profile{n}]\nName={name}\n"
                f"IsRelative={1 if relative else 0}\n"
                f"Path={name if relative else folder}\n"
                + ("Default=1\n" if default else ""))
        sections.append(text)
        if install_section:
            sections.append(f"[Install0123456789ABCDEF]\nDefault={name}\nLocked=1\n")
        base.mkdir(parents=True, exist_ok=True)
        (base / "profiles.ini").write_text("\n".join(sections))
        return folder

    def addon(self, profile: Path, state: str = "enabled", *,
              version: str = "0.3.0", addon_id: str = ADDON_ID,
              active: bool | None = None) -> dict | None:
        """Write the add-on's entry for `state`; `active` overrides the flag.
        A temporary add-on writes nothing and returns None."""
        assert state in STATES, state
        path = profile / "extensions.json"
        if state == "temporary":
            if not path.exists():
                path.write_text(json.dumps({"schemaVersion": 36, "addons": []}))
            return None
        entry = dict(json.loads(ENTRIES.read_text())["signed_installed"])
        entry["id"] = addon_id
        entry["version"] = version
        entry["path"] = entry["path"].replace("{PROFILE}", str(profile)).replace(
            ADDON_ID, addon_id)
        entry["active"] = state == "enabled" if active is None else bool(active)
        entry["userDisabled"] = state == "user_disabled"
        entry["appDisabled"] = state == "app_disabled"
        data = json.loads(path.read_text()) if path.exists() else {"addons": []}
        data["addons"].append(entry)
        path.write_text(json.dumps(data))
        return entry

    def running(self, name: str = "firefox", pid: int = 4242) -> None:
        d = self.proc / str(pid)
        d.mkdir(parents=True, exist_ok=True)
        (d / "cmdline").write_bytes(f"/usr/lib/{name}/{name}\0-new-window\0".encode())

    def browser_info(self):
        from app.browser_info import BrowserInfo

        return BrowserInfo(home=str(self.home), proc_root=str(self.proc))


class FakeNativePort:
    """A client of the app's Unix socket that speaks protocol v2 like the
    native host would, with fault injection."""

    def __init__(self, socket_path: str, timeout: float = 5.0):
        self.path = socket_path
        self.timeout = timeout
        self._sock: socket.socket | None = None
        self._buf = b""
        self._ids = 0

    def connect(self) -> "FakeNativePort":
        self._sock = channel.connect(self.path, self.timeout)   # the named pipe on Windows
        return self

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            finally:
                self._sock = None

    drop = close  # fault: the host process dies

    def _next_id(self, prefix: str) -> str:
        self._ids += 1
        return f"{prefix}{self._ids}"

    def send(self, obj: dict) -> None:
        self._sock.sendall((json.dumps(obj) + "\n").encode())

    def send_raw(self, data: bytes) -> None:
        self._sock.sendall(data)

    def recv(self, timeout: float | None = None) -> dict | None:
        """The next message, or None when the app closed the connection."""
        self._sock.settimeout(timeout if timeout is not None else self.timeout)
        while b"\n" not in self._buf:
            chunk = self._sock.recv(65536)
            if not chunk:
                return None
            self._buf += chunk
        line, self._buf = self._buf.split(b"\n", 1)
        return json.loads(line.decode())

    def closed_by_app(self, timeout: float = 3.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                self._sock.settimeout(max(0.05, deadline - time.monotonic()))
                if self._sock.recv(65536) == b"":
                    return True
            except socket.timeout:
                continue
            except OSError:
                return True
        return False

    # ---- protocol v2 -----------------------------------------------------

    def hello(self, version: str = "0.3.1", protocol: int = 2,
              delay: float = 0.0) -> dict | None:
        if delay:
            time.sleep(delay)   # fault: a slow host start
        self.send({"v": 2, "type": "hello", "id": self._next_id("h"),
                   "extension_version": version, "protocol": protocol})
        return self.recv()

    def ping(self) -> dict | None:
        self.send({"v": 2, "type": "ping", "id": self._next_id("p")})
        return self.recv()

    def stream_detected(self, playlist_url: str, page_url: str, headers: dict,
                        title: str = "Fixture video", tab_id=7,
                        for_job: int | None = None) -> dict | None:
        msg = {"v": 2, "type": "stream.detected", "id": self._next_id("s"),
               "tabId": tab_id, "page": {"url": page_url, "title": title},
               "streams": [{"playlistUrl": playlist_url,
                            "capture": {"headers": headers,
                                        "userAgent": headers.get("User-Agent", ""),
                                        "capturedAt": time.time() * 1000}}]}
        if for_job is not None:
            msg["for_job"] = for_job
        self.send(msg)
        return self.recv()

    def redetect_ack(self, request_id: str, job_id: int, found: bool) -> None:
        self.send({"v": 2, "type": "redetect.ack", "re": request_id,
                   "job_id": job_id, "found": found})

    # ---- faults ----------------------------------------------------------

    def send_oversized(self, size: int = 2 * 1024 * 1024) -> None:
        """The app may drop the connection while we are still sending -
        that is the expected answer, not a fixture error."""
        try:
            self.send_raw(b'{"v":2,"type":"ping","pad":"' + b"x" * size + b'"}\n')
        except (BrokenPipeError, ConnectionResetError):
            pass

    def send_not_json(self) -> None:
        self.send_raw(b"this is not json\n")
