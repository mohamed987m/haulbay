"""Connected extension clients and their liveness.
Each connection gets an id that the connect and
disconnect log lines carry, with the extension version (never a URL)."""

from __future__ import annotations

import itertools
import logging
import socket
import threading
import time
from dataclasses import dataclass, field

from .protocol import HELLO_DEADLINE_SECONDS, LINK_TIMEOUT_SECONDS

log = logging.getLogger("haulbay")

_ids = itertools.count(1)


@dataclass
class _Client:
    conn: socket.socket
    connected: bool = False
    version: str = ""
    protocol: int = 0
    last_seen: float = 0.0
    last_pong: float = 0.0
    send_lock: threading.Lock = field(default_factory=threading.Lock)
    cid: int = field(default_factory=lambda: next(_ids))
    added: float = 0.0


class Hub:
    """Connected extension clients, liveness and diagnostics."""

    def __init__(self, clock=time.monotonic, on_change=None,
                 hello_deadline: float = HELLO_DEADLINE_SECONDS):
        self._clock = clock
        self._hello_deadline = hello_deadline
        self._on_change = on_change
        self._clients: dict[socket.socket, _Client] = {}
        self._lock = threading.Lock()

    def add(self, conn) -> _Client:
        now = self._clock()
        client = _Client(conn=conn, last_seen=now, added=now)
        with self._lock:
            self._clients[conn] = client
        return client

    def remove(self, conn, reason: str = "") -> bool:
        with self._lock:
            client = self._clients.pop(conn, None)
        changed = bool(client and client.connected)
        if changed:
            log.info("extension disconnected (connection %s): %s", client.cid,
                     reason or "closed")
            self._notify()
        return changed

    def hello(self, conn, version: str, protocol: int) -> bool:
        with self._lock:
            client = self._clients.get(conn)
            if not client:
                return False
            client.version = version
            client.protocol = protocol
            client.connected = True
            client.last_seen = self._clock()
            client.last_pong = client.last_seen
            cid = client.cid
        log.info("extension connected (connection %s, version %s, protocol %s)",
                 cid, version or "unknown", protocol)
        self._notify()
        return True

    def touch(self, conn, pong: bool = False) -> None:
        with self._lock:
            client = self._clients.get(conn)
            if client:
                client.last_seen = self._clock()
                if pong:
                    client.last_pong = client.last_seen

    def expire(self, now: float | None = None) -> list[str]:
        """Drop connected clients whose heartbeat stopped and
        connections that sent no hello within the hello deadline."""
        now = self._clock() if now is None else now
        lost, silent = [], 0
        with self._lock:
            for conn, client in list(self._clients.items()):
                if client.connected and now - client.last_seen > LINK_TIMEOUT_SECONDS:
                    lost.append("heartbeat lost")
                elif not client.connected and now - client.added > self._hello_deadline:
                    silent += 1
                else:
                    continue
                self._clients.pop(conn, None)
                try:
                    conn.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                try:
                    conn.close()
                except OSError:
                    pass
        if silent:
            log.info("closed %d connection(s) that sent no hello within %.0f s",
                     silent, self._hello_deadline)
        for reason in lost:
            log.info("extension disconnected: %s", reason)
        if lost:
            self._notify()
        return lost

    def count(self) -> int:
        """Every open connection, with or without a hello."""
        with self._lock:
            return len(self._clients)

    def send_lock(self, conn):
        """The lock that keeps one connection's lines whole (replies and
        pushes come from different threads)."""
        with self._lock:
            client = self._clients.get(conn)
        return client.send_lock if client else None

    def connected_count(self) -> int:
        with self._lock:
            return sum(1 for c in self._clients.values() if c.connected)

    def clients(self, connected_only: bool = True) -> list[_Client]:
        with self._lock:
            return [c for c in self._clients.values()
                    if c.connected or not connected_only]

    def diagnostics(self) -> dict:
        now = self._clock()
        with self._lock:
            clients = [c for c in self._clients.values() if c.connected]
        if not clients:
            return {"connected": 0, "version": "", "last_pong_age": None}
        newest = max(clients, key=lambda c: c.last_pong)
        return {
            "connected": len(clients),
            "version": newest.version,
            "last_pong_age": max(0.0, now - newest.last_pong),
        }

    def _notify(self) -> None:
        if self._on_change:
            try:
                self._on_change()
            except Exception:
                log.exception("connection status handler failed")
