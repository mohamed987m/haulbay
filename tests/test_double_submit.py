"""Pressing Download twice for the same stream must not create
two jobs - the second press says the download is already queued.
"""

import os
import shutil
import socket
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import DialogPatcher, sandbox_paths, sandboxed_xdg

_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)

from app.store import settings as cfg
from app.context import App, DetectionRequest
from app.hls.capture import Capture
from app.ipc.server import ExtensionServer
from app.ui import main_window
from app.ui import window_flow, window_selection
from app.ui.main_window import MainWindow


class DoubleSubmitTest(unittest.TestCase):
    def _window(self):
        work = tempfile.mkdtemp(prefix="sg-double-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        sandbox_paths(self, cache=work, db=Path(work) / "t.db", settings=Path(work) / "s.json")
        app = App()
        sock = Path(work) / "s.sock"
        server = ExtensionServer(app, path=sock)
        server.start()
        window = MainWindow(app, server)
        self.addCleanup(window.hide)
        self.addCleanup(server.stop)
        return app, window, work

    def _submit_twice(self):
        from PySide6.QtWidgets import QApplication

        QApplication.instance() or QApplication([])
        app, window, work = self._window()
        # a server that accepts but never answers: the first job stays
        # active (preparing) instead of failing in milliseconds
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(4)
        self.addCleanup(listener.close)
        port = listener.getsockname()[1]
        url = f"http://127.0.0.1:{port}/x.m3u8"
        req = DetectionRequest(title="T", page_url="https://page.test/x")
        out = os.path.join(work, "out")
        os.makedirs(out, exist_ok=True)
        data = {"mode": "full", "start": None, "end": None, "exact": False,
                "quality": "", "filename": "T", "out_dir": out,
                "stream_url": url, "quality_uri": url, "quality_attrs": None,
                "quality_index": 0, "audio_key": None, "audio_name": ""}
        streams = [(url, Capture(headers={"Cookie": "a=1"}, user_agent="UA",
                                 origin_host="127.0.0.1"))]
        patch = DialogPatcher(main_window, window_flow, window_selection)
        shown = patch.shown
        with patch:
            window.submit_detection(req, data, streams)
            window.submit_detection(req, dict(data), streams)
        return app, window, shown

    def test_second_press_does_not_create_a_second_job(self):
        app, window, shown = self._submit_twice()
        self.assertEqual(len(app.engine.jobs()), 1,
                         [j.state for j in app.engine.jobs()])
        self.assertTrue(any("lready" in (text or "") for _t, text in shown),
                        f"the user was not told it is already queued: {shown}")

    def test_a_different_quality_is_still_allowed(self):
        from PySide6.QtWidgets import QApplication

        QApplication.instance() or QApplication([])
        app, window, work = self._window()
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(4)
        self.addCleanup(listener.close)
        port = listener.getsockname()[1]
        url = f"http://127.0.0.1:{port}/x.m3u8"
        req = DetectionRequest(title="T", page_url="https://page.test/x")
        out = os.path.join(work, "out")
        os.makedirs(out, exist_ok=True)

        def data(quality):
            return {"mode": "full", "start": None, "end": None, "exact": False,
                    "quality": quality, "filename": "T", "out_dir": out,
                    "stream_url": url, "quality_uri": url, "quality_attrs": None,
                    "quality_index": 0, "audio_key": None, "audio_name": ""}

        streams = [(url, Capture(headers={"Cookie": "a=1"}, user_agent="UA",
                                 origin_host="127.0.0.1"))]
        patch = DialogPatcher(main_window, window_flow, window_selection)
        shown = patch.shown
        with patch:
            window.submit_detection(req, data("360p"), streams)
            window.submit_detection(req, data("720p"), streams)
        self.assertEqual(len(app.engine.jobs()), 2,
                         "different qualities must stay independent")


if __name__ == "__main__":
    unittest.main()
