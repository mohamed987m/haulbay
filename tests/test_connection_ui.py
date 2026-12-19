"""Real MainWindow browser status and re-detect failure."""

import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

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

from PySide6.QtWidgets import QApplication

from app.platform import channel
from app.store import settings as cfg
from app.context import App
from app.hls.capture import Capture
from app.ipc.server import ExtensionServer


class BrowserStatusTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-status-")
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))
        sandbox_paths(self, cache=self.work, db=Path(self.work) / "t.db", settings=Path(self.work) / "s.json")
        self.app = App()
        self.sock = Path(self.work) / "s.sock"
        self.server = ExtensionServer(self.app, path=self.sock)
        self.server.start()
        self.addCleanup(self.server.stop)
        from app.ui.main_window import MainWindow
        self.window = MainWindow(self.app, self.server)
        self.addCleanup(self.window.hide)

    def test_status_line_is_visible_before_and_after_hello(self):
        # three indicators; this one is the extension's
        self.assertIn("Extension:", self.window.browser_label.text())
        self.assertNotIn("connected", self.window.browser_label.text().replace("not connected", ""))
        s = channel.connect(self.sock)
        self.addCleanup(s.close)
        s.sendall((json.dumps({"v": 2, "type": "hello", "id": "h",
                               "extension_version": "0.1.0",
                               "protocol": 2}) + "\n").encode())
        deadline = time.time() + 2
        while time.time() < deadline:
            self.qt.processEvents()
            if "0.1.0 connected" in self.window.browser_label.text():
                break
            time.sleep(0.02)
        text = self.window.browser_label.text()
        self.assertIn("Extension: browser add-on 0.1.0 connected", text)
        self.assertEqual(self.window.browser_pill.text(), "Browser: open")
        self.assertIn("Extension:", text)

    def test_redetect_without_a_client_waits_for_the_browser(self):
        job = self.app.create_job(
            stream_url="https://cdn.test/x.m3u8",
            capture=Capture(headers={}, user_agent="", captured_at=0,
                            origin_host="cdn.test"),
            mode="full", start=None, end=None, exact=False, quality="",
            title="old", filename_base="old", out_dir=self.work,
            page_url="https://page.test/x", is_master=False)
        job.id = 901
        job.state = "failed"
        job.tmp_dir = ""
        self.app.engine.register(job)
        self.window.refresh()
        row = self.window.job_row(901)
        self.window.table.selectRow(row)
        shown = []
        # without the live connection Re-detect is disabled and says
        # why (row button, menu and status line), instead of a message box
        # Re-detect is offered also without the browser; the row then
        # waits for a link with the reason and asks once the browser connects
        self.assertTrue(self.window.action_state(901, "redetect").enabled)
        self.window.trigger("redetect")
        self.qt.processEvents()
        job = self.app.engine.job(901)
        self.assertEqual((job.state, job.error), ("needs_link", "Open the video page in Firefox"))
        self.assertIn("fresh link", self.window.status_label.text())
        self.assertFalse(shown)
        self.assertNotIn(901, self.app.redetect_nonces().values())

    def test_missing_and_false_ack_have_plain_language(self):
        self.app.expect_redetect("abc", 902)
        self.app.pending_redetect["abc"] = 902
        self.window._redetect_ack_timeout("abc")
        self.assertTrue(self.window.status_label.text().startswith(
            "The extension did not answer"))
        self.app.note_redetect_ack({"re": "abc", "job_id": 902, "found": False})
        self.window._redetect_ack_timeout("abc")
        self.assertIn("no longer on the page", self.window.status_label.text())


if __name__ == "__main__":
    unittest.main()


class DisconnectNoteTest(unittest.TestCase):
    def test_the_disconnect_note_names_no_single_browser(self):
        # the job's note said "The Firefox
        # extension disconnected" while the Chrome add-on may be the one
        from pathlib import Path
        src = (Path(__file__).resolve().parent.parent / "app/ui/window_selection.py").read_text(
            encoding="utf-8")
        call = src[src.index("keep_waiting_without_browser("):]
        note = call[:call.index("):")]
        self.assertIn("disconnected", note)
        self.assertNotIn("Firefox", note)
