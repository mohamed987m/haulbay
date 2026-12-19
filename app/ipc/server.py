"""The app end of the extension channel (FR-010).

A Unix domain socket under XDG_RUNTIME_DIR (or the 0700 state dir) -
local-only by filesystem permissions. The only writer the app accepts is
the Firefox native-messaging host, which Firefox itself starts exclusively
for our registered extension ID, so messages can only originate from the
extension. Protocol: one compact JSON object per line.

Protocol v2 adds hello/welcome, real heartbeat liveness and a hub
that never treats an open port as proof that the app is reachable.
"""

from __future__ import annotations

import json
import logging
import socket
import threading
import time
from pathlib import Path

from ..files import names
from ..platform import channel, paths
from ..privacy.scrub import scrub_message
from . import protocol
from .file_requests import FileRequests
from .hub import Hub
from .protocol import (HEARTBEAT_SECONDS, HELLO_DEADLINE_SECONDS, LINK_TIMEOUT_SECONDS,
                       MAX_CLIENTS, MAX_LINE, PROTOCOL)

log = logging.getLogger("haulbay")
diag = logging.getLogger("app.diag")
ACCEPT_PAUSE = 0.5      # seconds between accept tries after a failure
ACCEPT_GIVE_UP = 60     # about half a minute of failures in a row


class ExtensionServer(threading.Thread):
    def __init__(self, app, path: Path | None = None, clock=time.monotonic,
                 hello_deadline: float = HELLO_DEADLINE_SECONDS,
                 max_clients: int = MAX_CLIENTS):
        super().__init__(name="extension-server", daemon=True)
        self._app = app
        self._path = Path(path) if path else paths.socket_path()
        self._sock: socket.socket | None = None
        self._clients: list[socket.socket] = []
        self._clients_lock = threading.Lock()
        self._running = True
        self._clock = clock
        self.headless = False      # --no-ui: no window to choose a download
        self.max_clients = max_clients
        self._file_requests = FileRequests()
        self.hub = Hub(clock=clock, on_change=self._status_changed,
                       hello_deadline=hello_deadline)

    @property
    def path(self) -> Path:
        return self._path

    def _status_changed(self) -> None:
        signal = getattr(getattr(self._app, "signals", None),
                         "browser_status_changed", None)
        if signal is not None:
            try:
                signal.emit()
            except Exception:
                log.exception("could not publish browser status")

    def has_clients(self) -> bool:
        return self.hub.connected_count() > 0

    def connected_count(self) -> int:
        return self.hub.connected_count()

    def start(self) -> None:
        paths.ensure_private_dir(self._path.parent)
        self._sock = channel.listen(self._path)
        self._sock.settimeout(1.0)
        super().start()
        log.info("extension channel listening")

    def stop(self) -> None:
        self._running = False
        try:
            if self._sock:
                self._sock.close()
        except OSError:
            pass
        with self._clients_lock:
            clients = list(self._clients)
            self._clients.clear()
        for c in clients:
            try:
                c.close()
            except OSError:
                pass
            self.hub.remove(c, "app stopped")
        try:
            self._path.unlink()
        except OSError:
            pass

    def run(self) -> None:
        failures = 0
        while self._running:
            self.hub.expire()
            try:
                conn, _ = self._sock.accept()
            except socket.timeout:
                continue
            except OSError as e:
                if not self._running:
                    break               # stop() closed the socket
                # one failure (too many open files) never ends the
                # channel for the session; it gives up only when it keeps failing
                failures += 1
                log.warning("the extension channel could not accept a connection (%s)",
                            e.__class__.__name__)
                if failures >= ACCEPT_GIVE_UP:
                    log.error("the extension channel stopped after %d failures", failures)
                    break
                time.sleep(ACCEPT_PAUSE)
                continue
            failures = 0
            if self.hub.count() >= self.max_clients:
                # a cap, so a stuck or hostile local client cannot
                # pile up connections and threads
                log.warning("refused a connection: %d are open already", self.max_clients)
                try:
                    conn.close()
                except OSError:
                    pass
                continue
            conn.settimeout(None)
            self.hub.add(conn)
            with self._clients_lock:
                self._clients.append(conn)
            threading.Thread(target=self._serve_client, args=(conn,),
                             daemon=True, name="ext-client").start()

    def _serve_client(self, conn: socket.socket) -> None:
        reason = "closed"
        try:
            buf = b""
            while self._running:
                chunk = conn.recv(65536)
                if not chunk:
                    break
                buf += chunk
                if len(buf) > MAX_LINE and b"\n" not in buf:
                    log.warning("oversized message from extension channel")
                    reason = "oversized message"
                    break
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    if not line.strip():
                        continue
                    if len(line) > MAX_LINE:
                        log.warning("oversized message from extension channel")
                        reason = "oversized message"
                        return
                    try:
                        msg = json.loads(line.decode("utf-8"))
                    except ValueError:
                        log.warning("bad json from extension channel")
                        continue
                    if not isinstance(msg, dict):
                        log.warning("non-object message from extension channel")
                        continue
                    self._dispatch(msg, conn)
        except OSError:
            reason = "socket error"
        finally:
            with self._clients_lock:
                if conn in self._clients:
                    self._clients.remove(conn)
            self.hub.remove(conn, reason)
            try:
                conn.close()
            except OSError:
                pass

    def _dispatch(self, msg: dict, conn: socket.socket) -> None:
        """Runs on the connection's socket thread: it validates, answers
        pings at once and hands everything else to the app facade, whose
        handlers only queue work (a fresh link is inspected on a worker
        thread, UI work goes through the Qt bridge). Never a traceback: an
        unexpected problem becomes an `error` reply and the connection stays."""
        self.hub.touch(conn)
        try:
            mtype = protocol.check(msg)
        except protocol.Legacy:
            log.info("ignoring a message without protocol v2 (the old 'action' form)")
            return
        except protocol.ProtocolError as e:
            log.info("refused a malformed extension message (%s)", e.code)
            self._error(conn, msg, e.code, e.message)
            return
        try:
            self._handle(mtype, msg, conn)
        except Exception as e:  # SC-006: the channel never dies of one message
            log.error("could not handle a %s message: %s", mtype,
                      scrub_message(f"{e.__class__.__name__}: {e}"))
            log.debug("details", exc_info=True)
            self._error(conn, msg, "internal", "The app could not handle this message.")

    def _handle(self, mtype: str, msg: dict, conn: socket.socket) -> None:
        if mtype == "hello":
            version = int(msg.get("protocol") or 0)
            if version != PROTOCOL:
                self._reply(conn, {
                    "v": 2, "type": "incompatible", "min_version": PROTOCOL,
                    "message": "Update the Haulbay app to use this extension.",
                }, tag=msg)
                return
            self.hub.hello(conn, str(msg.get("extension_version") or ""), version)
            self._reply(conn, {
                "v": 2, "type": "welcome",
                "config": {"detect_streams": True, "overlay": True,
                           "heartbeat_seconds": HEARTBEAT_SECONDS,
                           "timeout_seconds": LINK_TIMEOUT_SECONDS,
                           # what the app downloads besides HLS
                           # browser downloads are taken over
                           # pages read by the app
                           "features": ["file", "sniff", "dash", "takeover", "pieces",
                                        "pagereader"]},
            }, tag=msg)
            return
        if mtype == "ping":
            self.hub.touch(conn, pong=True)
            self._reply(conn, {"v": 2, "type": "pong", "ok": True}, tag=msg)
            return
        if mtype == "stream.detected":
            if msg.get("for_job"):
                ok = bool(self._app.handle_redetect_stream(msg, self.push))
                self._reply(conn, {"v": 2, "type": "ack", "ok": ok,
                                   "for_job": msg.get("for_job")}, tag=msg)
                return
            if self.headless:
                # --no-ui: nobody can choose what to download; say so
                # instead of acknowledging and dropping it
                self._reply(conn, {
                    "v": 2, "type": "stream.ack", "ok": False, "error": "no-window",
                    "message": "Open the Haulbay window to choose what to download.",
                }, tag=msg)
                return
            req = self._app.parse_detect(msg)
            self._diag(lambda: (
                f"diag request {req.request_id}: {protocol.title_facts(msg.get('diag'))} "
                f"{protocol.click_facts(msg.get('diag'))}",
                f"diag request {req.request_id}: {protocol.stream_facts(msg.get('streams'))}"))
            self._app.signals.detect_requested.emit(req)
            self._reply(conn, {"v": 2, "type": "stream.ack", "ok": True,
                               "requestId": req.request_id}, tag=msg)
            return
        if mtype == "redetect.ack":
            ok = False
            note = getattr(self._app, "note_redetect_ack", None)
            if note:
                ok = bool(note(msg))
            self._reply(conn, {"v": 2, "type": "ack", "ok": ok}, tag=msg)
            return
        if mtype == "redetect.timeout":
            ok = bool(self._app.handle_redetect_timeout(msg, self.push))
            self._reply(conn, {"v": 2, "type": "ack", "ok": ok}, tag=msg)
            return
        if mtype == "size.request":
            # answered later, from the size service's worker
            self._app.handle_size_request(
                msg, lambda payload: self._reply(conn, payload, tag=msg))
            return
        if mtype == "file.request":
            # the user's own click in the browser; the
            # window asks once. At most 16 wait for an answer at a time.
            # no window (--no-ui): nobody could answer
            self._diag(lambda: (
                # a file request has no frame title: that fact is left out
                "diag file request: "
                + protocol.title_facts(msg.get("diag")).split(" frame_title=")[0],))
            ok = not self.headless and self._file_requests.offer(
                msg, getattr(self._app, "signals", None))
            self._reply(conn, {"v": 2, "type": "ack", "ok": ok}, tag=msg)
            return
        if mtype == "download.offer":
            # a download the user started in Firefox; the
            # window asks once; Firefox keeps its copy paused until the app
            # answers `download.taken` / `download.release`
            offer_id = msg["offer_id"]

            def answer(taken: bool, offer_id=offer_id) -> None:
                self.push({"v": 2, "type": "download.taken" if taken else "download.release",
                           "offer_id": offer_id})

            ok = not self.headless and self._file_requests.offer(
                msg, getattr(self._app, "signals", None), answer=answer)
            self._reply(conn, {"v": 2, "type": "ack", "ok": ok}, tag=msg)
            return
        if mtype == "page.open":
            # the user's click on a page where the add-on
            # caught nothing; the window reads the page as Add link does
            if self.headless:
                self._reply(conn, {
                    "v": 2, "type": "ack", "ok": False, "error": "no-window",
                    "message": "Open the Haulbay window to choose what to download.",
                }, tag=msg)
                return
            self._diag(lambda: (   # before the answer: a test reads it after the ack
                f"diag page open: {protocol.title_facts(msg.get('diag'))}",))
            self._reply(conn, {"v": 2, "type": "ack", "ok": True}, tag=msg)
            self._app.signals.page_requested.emit(msg["page"]["url"])
            title = (msg["page"].get("title") or "").strip()
            diag.info("diag page open: browser_title shape=%s len=%d (not used)",
                      names.shape(title), len(title))
            return
        if mtype == "focus":
            self._reply(conn, {"v": 2, "type": "ack", "ok": True}, tag=msg)
            # B3 #11: through the Qt bridge, never a widget call on this thread
            signal = getattr(getattr(self._app, "signals", None), "focus_requested", None)
            if signal is not None:
                signal.emit()

    def _error(self, conn, req: dict, code: str, message: str) -> None:
        payload = {"v": 2, "type": "error", "code": code, "message": message}
        self._reply(conn, payload, tag=req)

    @staticmethod
    def _diag(build) -> None:
        """The lines `build()` returns; a line that
        cannot be built is dropped (a log line never stops a message)."""
        try:
            for line in build():
                diag.info("%s", line)
        except Exception:       # noqa: BLE001 - a diagnosis only
            log.debug("an add-on facts line could not be built", exc_info=True)

    def _reply(self, conn: socket.socket, payload: dict, tag: dict | None = None) -> None:
        if tag is not None:
            rid = tag.get("id")
            if rid is not None:
                if tag.get("v") == 2 or payload.get("v") == 2:
                    payload.setdefault("re", rid)
                else:
                    payload.setdefault("id", rid)
        self._send(conn, payload)

    def _send(self, conn: socket.socket, payload: dict) -> None:
        """One whole line; the connection's send lock keeps a reply (socket or
        worker thread) and a push (GUI thread) from interleaving."""
        data = (json.dumps(payload, separators=(",", ":")) + "\n").encode()
        lock = self.hub.send_lock(conn)
        try:
            if lock is None:
                conn.sendall(data)
            else:
                with lock:
                    conn.sendall(data)
        except OSError:
            pass

    def push(self, payload: dict) -> None:
        """Server-to-extension command, delivered to connected clients only."""
        for client in self.hub.clients(connected_only=True):
            self._send(client.conn, payload)
