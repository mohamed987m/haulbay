"""Server: oversized messages, malformed JSON, non-dict JSON and
unknown actions are all rejected without crashing; the socket is 0600 and
its directory 0700.
"""

import json
import os
import shutil
import socket
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import sandbox_paths, sandboxed_xdg
from tests.platform_skips import linux_only  # noqa: E402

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


class ServerHardeningTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="sg-hard-")
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        for sub in ("home", "cfg", "state", "cache", "runtime"):
            os.makedirs(os.path.join(self.root, sub), exist_ok=True)
        os.chmod(os.path.join(self.root, "runtime"), 0o700)
        sandbox_paths(self, cache=os.path.join(self.root, "cache"), db=Path(self.root) / "state" / "t.db", settings=Path(self.root) / "state" / "s.json")
        self.app = App()
        self.sock = os.path.join(self.root, "runtime", "test.sock")
        self.server = ExtensionServer(self.app, path=self.sock)
        self.server.start()
        self.addCleanup(self.server.stop)

    def test_a_failed_accept_does_not_end_the_channel(self):
        # one OSError (too many open files)
        # ended the accept loop for the session, silently
        import errno

        from unittest import mock
        from app.ipc import server as server_mod

        class Flaky:
            fails = 2

            def __init__(self, real):
                self.real = real

            def accept(self):
                if Flaky.fails:
                    Flaky.fails -= 1
                    raise OSError(errno.EMFILE, "Too many open files")
                return self.real.accept()

            def __getattr__(self, name):
                return getattr(self.real, name)

        listen = channel.listen
        other = os.path.join(self.root, "runtime", "flaky.sock")
        with self.assertLogs("haulbay", level="WARNING"), \
                mock.patch.object(server_mod.channel, "listen", lambda p: Flaky(listen(p))):
            flaky = ExtensionServer(self.app, path=other)
            flaky.start()
            self.addCleanup(flaky.stop)
            time.sleep(2.5)       # the loop meets both failures
        s = channel.connect(other, 10)
        self.addCleanup(s.close)
        s.sendall(b'{"v": 2, "type": "ping", "id": "p"}\n')
        line = self._recv_line(s)
        self.assertIsNotNone(line, "the channel stopped accepting")
        self.assertEqual(json.loads(line)["type"], "pong")

    def _connect(self):
        s = channel.connect(self.sock, 10)
        self.addCleanup(s.close)
        return s

    def _recv_line(self, s, timeout=10):
        end = time.time() + timeout
        buf = b""
        while time.time() < end:
            try:
                chunk = s.recv(4096)
            except socket.timeout:
                continue
            if not chunk:
                return None  # the server closed the connection
            buf += chunk
            if b"\n" in buf:
                return buf.split(b"\n", 1)[0]
        return None

    def test_ping_and_unknown_actions(self):
        s = self._connect()
        # v2 only; a message in the old action form is ignored (no reply)
        s.sendall(b'{"v": 2, "type": "ping", "id": "p"}\n{"action": "nonsense"}\n'
                  b'{"v": 2, "type": "ping", "id": "p"}\n')
        first = json.loads(self._recv_line(s).decode())
        time.sleep(0.5)
        s.sendall(b'{"v": 2, "type": "ping", "id": "p"}\n')
        last = json.loads(self._recv_line(s).decode())
        self.assertTrue(first.get("ok") and last.get("ok"),
                        "unknown actions must not break the channel")

    def test_malformed_json_does_not_kill_the_connection(self):
        s = self._connect()
        s.sendall(b"this is not json\n")
        time.sleep(0.3)
        s.sendall(b'{"v": 2, "type": "ping", "id": "p"}\n')
        reply = self._recv_line(s)
        self.assertIsNotNone(reply, "the server dropped the client on bad json")
        self.assertTrue(json.loads(reply.decode()).get("ok"))

    def test_non_dict_json_does_not_kill_the_connection(self):
        s = self._connect()
        s.sendall(b'[1, 2, 3]\n"just a string"\n42\n')
        time.sleep(0.3)
        s.sendall(b'{"v": 2, "type": "ping", "id": "p"}\n')
        reply = self._recv_line(s)
        self.assertIsNotNone(reply, "the server dropped the client on non-dict json")
        self.assertTrue(json.loads(reply.decode()).get("ok"))

    def _connection_closed(self, s, timeout=10):
        """True when the server closed its end (recv returns b"")."""
        s.settimeout(timeout)
        end = time.time() + timeout
        try:
            while time.time() < end:
                try:
                    chunk = s.recv(4096)
                except socket.timeout:
                    continue
                if chunk == b"":
                    return True
        except OSError:
            return True
        return False

    def test_oversized_message_is_dropped_and_server_survives(self):
        s = self._connect()
        try:
            for _ in range(32):
                s.sendall(b"x" * 65536)  # 2 MB, no newline: never a message
        except (BrokenPipeError, ConnectionResetError):
            pass  # the server already hung up: that is the point
        self.assertTrue(
            self._connection_closed(s),
            "an over-limit connection must be closed, not buffered forever")
        # the server itself is unaffected: a new client pings fine
        s2 = self._connect()
        s2.sendall(b'{"v": 2, "type": "ping", "id": "p"}\n')
        reply = self._recv_line(s2)
        self.assertIsNotNone(reply)
        self.assertTrue(json.loads(reply.decode()).get("ok"))

    @linux_only("the socket file's and its folder's POSIX modes; a named pipe has no file")
    def test_socket_and_directory_modes(self):
        st = os.stat(self.sock)
        self.assertEqual(stat.S_IMODE(st.st_mode), 0o600,
                         f"socket is {oct(stat.S_IMODE(st.st_mode))}, want 0600")
        dst = os.stat(os.path.join(self.root, "runtime"))
        self.assertEqual(stat.S_IMODE(dst.st_mode), 0o700,
                         f"dir is {oct(stat.S_IMODE(dst.st_mode))}, want 0700")


if __name__ == "__main__":
    unittest.main()
