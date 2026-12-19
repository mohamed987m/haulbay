"""Protocol v2, heartbeat and the app-side hub."""

import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import sandbox_paths, sandboxed_xdg

_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)

from app.platform import channel
from app.store import settings as cfg
from app.context import App
from app.ipc.server import ExtensionServer


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class ProtocolTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="sg-proto-")
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        for sub in ("home", "cfg", "state", "cache", "runtime"):
            os.makedirs(os.path.join(self.root, sub), exist_ok=True)
        sandbox_paths(self, cache=os.path.join(self.root, "cache"), db=Path(self.root) / "state" / "t.db", settings=Path(self.root) / "state" / "s.json")
        self.app = App()
        self.clock = Clock()
        self.sock = os.path.join(self.root, "runtime", "test.sock")
        self.server = ExtensionServer(self.app, path=self.sock, clock=self.clock)
        self.server.start()
        self.addCleanup(self.server.stop)

    def connect(self):
        s = channel.connect(self.sock, 5)
        self.addCleanup(s.close)
        return s

    def send(self, s, obj):
        s.sendall((json.dumps(obj) + "\n").encode())

    def recv(self, s):
        buf = b""
        while b"\n" not in buf:
            chunk = s.recv(65536)
            if not chunk:
                return None
            buf += chunk
        return json.loads(buf.split(b"\n", 1)[0].decode())

    def hello(self, s, version="0.1.0"):
        self.send(s, {"v": 2, "type": "hello", "id": "h1",
                      "extension_version": version, "protocol": 2})
        return self.recv(s)

    def test_hello_returns_welcome_and_marks_connected(self):
        s = self.connect()
        reply = self.hello(s)
        self.assertEqual(reply["type"], "welcome")
        self.assertEqual(reply["re"], "h1")
        self.assertTrue(reply["config"]["detect_streams"])
        self.assertEqual(self.server.connected_count(), 1)
        self.assertTrue(self.server.has_clients())

    def test_extension_0_3_0_and_0_3_1_are_both_welcome(self):
        """The 0.3.1 add-on keeps protocol v2, so an
        app must welcome the 0.3.0 and the 0.3.1 extension alike."""
        for version in ("0.3.0", "0.3.1"):
            with self.subTest(version=version):
                s = self.connect()
                reply = self.hello(s, version=version)
                self.assertEqual(reply["type"], "welcome")
                self.assertEqual(reply["re"], "h1")
                s.close()

    def test_heartbeat_pong_carries_re_and_refreshes_time(self):
        s = self.connect()
        self.hello(s)
        self.clock.now += 7
        self.send(s, {"v": 2, "type": "ping", "id": "p7"})
        pong = self.recv(s)
        self.assertEqual(pong["type"], "pong")
        self.assertEqual(pong["re"], "p7")
        self.clock.now += 9
        self.server.hub.expire(self.clock.now)
        self.assertEqual(self.server.connected_count(), 1,
                         "a pong within 10 s must keep the client connected")

    def test_ten_seconds_of_silence_marks_disconnected(self):
        s = self.connect()
        self.hello(s)
        self.clock.now += 10.1
        lost = self.server.hub.expire(self.clock.now)
        self.assertEqual(lost, ["heartbeat lost"])
        self.assertEqual(self.server.connected_count(), 0)
        self.assertFalse(self.server.has_clients())

    def test_unknown_type_gets_an_error_with_re(self):
        s = self.connect()
        self.send(s, {"v": 2, "type": "nonsense", "id": "u1"})
        err = self.recv(s)
        self.assertEqual(err["type"], "error")
        self.assertEqual(err["re"], "u1")
        self.assertIn("unknown", err["message"].lower())

    def test_incompatible_protocol_is_refused(self):
        s = self.connect()
        self.send(s, {"v": 2, "type": "hello", "id": "old", "protocol": 1})
        reply = self.recv(s)
        self.assertEqual(reply["type"], "incompatible")
        self.assertEqual(reply["re"], "old")
        self.assertEqual(reply["min_version"], 2)
        self.assertEqual(self.server.connected_count(), 0)

    def test_restart_accepts_a_fresh_handshake(self):
        s = self.connect()
        self.hello(s)
        self.server.stop()
        self.server = ExtensionServer(self.app, path=self.sock, clock=self.clock)
        self.server.start()
        self.addCleanup(self.server.stop)
        s2 = self.connect()
        self.assertEqual(self.hello(s2)["type"], "welcome")
        self.assertEqual(self.server.connected_count(), 1)

    def test_redetect_request_is_v2_and_ack_is_tracked(self):
        s = self.connect()
        self.hello(s)
        job = self.app.engine.jobs()
        self.assertEqual(job, [])
        # no job needed to prove the push envelope
        nonce = "abc123"
        self.app.expect_redetect(nonce, 3)
        self.server.push({"v": 2, "type": "redetect.request", "id": nonce,
                          "job_id": 3, "page_url": "https://page.test/x",
                          "stream_key": "https://cdn.test/x.m3u8"})
        req = self.recv(s)
        self.assertEqual(req["type"], "redetect.request")
        self.assertEqual(req["id"], nonce)
        self.send(s, {"v": 2, "type": "redetect.ack", "id": "a1",
                      "re": nonce, "job_id": 3, "found": True})
        ack = self.recv(s)
        self.assertTrue(ack["ok"])
        self.assertEqual(ack["re"], "a1")


if __name__ == "__main__":
    unittest.main()
