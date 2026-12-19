"""A hand-test finding: after a restart, Retry /
Re-detect showed "installed but disabled / waiting up to 2 minutes" and
started over. The Continue flow must not depend on the add-on's file state
(the live connection decides), and no "waiting" status text may outlive the
job's needs-link state. Real MainWindow, real server, a FakeFirefox profile
whose add-on file says "disabled"."""

import json
import os
import shutil
import socket
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import sandbox_paths, sandboxed_xdg  # noqa: E402

from PySide6.QtWidgets import QApplication  # noqa: E402

from app.platform import channel  # noqa: E402
from app.context import App  # noqa: E402
from app.hls.capture import Capture  # noqa: E402
from app.ipc.server import ExtensionServer  # noqa: E402
from fixtures.fake_firefox import FakeFirefox  # noqa: E402

_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    root, _env = _sandbox.__enter__()
    fx = FakeFirefox(root)          # root/home is $HOME inside the sandbox
    fx.addon(fx.profile(), state="user_disabled")   # the add-on FILE says disabled


def tearDownModule():
    _sandbox.__exit__(None, None, None)


class ContinueWindowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-cont-ui-")
        self.addCleanup(shutil.rmtree, self.work, True)
        sandbox_paths(self, cache=self.work, db=Path(self.work) / "t.db",
                      settings=Path(self.work) / "s.json")
        self.app = App()
        self.sock = Path(self.work) / "s.sock"
        self.server = ExtensionServer(self.app, path=self.sock)
        self.server.start()
        self.addCleanup(self.server.stop)
        from app.ui.main_window import MainWindow

        self.window = MainWindow(self.app, self.server)
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(self.window.hide)
        self.port = self._connect()

    def _connect(self):
        s = channel.connect(self.sock)
        self.addCleanup(s.close)
        s.sendall((json.dumps({"v": 2, "type": "hello", "id": "h",
                               "extension_version": "0.3.1", "protocol": 2})
                   + "\n").encode())
        self._pump(lambda: self.server.has_clients())
        s.settimeout(0.1)
        return s

    def _pump(self, cond, timeout=3.0):
        end = time.time() + timeout
        while time.time() < end:
            self.qt.processEvents()
            if cond():
                return True
            time.sleep(0.02)
        return False

    def _pushed(self):
        out = b""
        end = time.time() + 1.0
        while time.time() < end:
            self.qt.processEvents()
            try:
                chunk = self.port.recv(65536)
            except (socket.timeout, BlockingIOError):
                continue
            if not chunk:
                break
            out += chunk
        return [json.loads(x) for x in out.decode().splitlines() if x.strip()]

    def _row_without_link(self, jid=950):
        """A cancelled row from an earlier session whose link file is gone."""
        self.app.history.insert(jid, {"title": "Earlier video", "mode": "full",
                                      "state": "cancelled", "name": "Earlier video",
                                      "stream_url": "http://127.0.0.1:1/v.m3u8",
                                      "page_url": "https://page.example.invalid/w"})
        self.window.refresh()
        return self.app.engine.adopt_history(self.app.history.recent(5)[0])

    def test_continue_asks_the_live_browser_although_the_file_says_disabled(self):
        # the live connection wins over the add-on file
        self._pump(lambda: "connected" in self.window.browser_label.text().lower())
        self.assertIn("connected", self.window.browser_label.text().lower())
        self.assertNotIn("disabled", self.window.browser_label.text().lower())
        job = self._row_without_link()
        self.app.engine.continue_job(job.id)
        self._pump(lambda: job.state == "needs_link")
        self.assertEqual(job.state, "needs_link")
        self.assertEqual(job.reason, "no_link")
        self.assertTrue(job.error)
        kinds = [m.get("type") for m in self._pushed()]
        self.assertIn("redetect.request", kinds, "the live browser was not asked")
        status = self.window.status_label.text().lower()
        self.assertIn("fresh link", status)     # the derived status line
        self.assertNotIn("disabled", status)
        self.assertNotIn("not connected", status)

    def test_no_waiting_text_survives_a_state_change(self):
        job = self._row_without_link(951)
        self.app.engine.continue_job(job.id)
        self._pump(lambda: "fresh link" in self.window.status_label.text().lower())
        self.assertIn("fresh link", self.window.status_label.text().lower())
        capture = Capture(headers={"Referer": "https://page.example.invalid/w"},
                          origin_host="cdn.example.invalid")
        self.app.engine.set_test_hooks(on_start=lambda j: None)
        self.app.engine.rebind(job.id, capture)
        self._pump(lambda: job.state != "needs_link")
        self.qt.processEvents()
        self.assertNotIn("fresh link", self.window.status_label.text().lower())
        self.app.engine.cancel(job.id)

    def test_the_cancelled_wait_leaves_no_waiting_text(self):
        job = self._row_without_link(952)
        self.app.engine.continue_job(job.id)
        self._pump(lambda: "fresh link" in self.window.status_label.text().lower())
        self.app.engine.cancel(job.id)
        self._pump(lambda: job.state == "cancelled")
        self.assertNotIn("fresh link", self.window.status_label.text().lower())


if __name__ == "__main__":
    unittest.main()
