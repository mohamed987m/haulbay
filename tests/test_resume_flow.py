"""Waiting jobs, the real Resume dialog and app flow.

A fake extension speaks the real Unix-socket protocol. Every test stays on
localhost and in a throw-away XDG/home sandbox.
"""

import http.server
import json
import os
import re
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import urlsplit

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import sandbox_paths, sandboxed_xdg, wait_stopped

_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QMessageBox

from app.platform import channel
from app.store import settings as cfg
from app.media import tools
from app.context import App
from app.ipc.server import ExtensionServer
from fixture_stream import build_hls_tracks
from test_pipeline import fresh_capture, wait_qt

HAVE_FFMPEG = tools.find_tool("ffmpeg") is not None
SEGMENT_RE = re.compile(r"v-(\d+)\.m4s")


class Site(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        path = urlsplit(self.path).path
        with self.server.tracker["lock"]:
            self.server.tracker["paths"].append(path)
        if getattr(self.server, "refuse", None):
            self.send_response(int(self.server.refuse))
            self.end_headers()
            return
        if path.endswith((".m4s", ".mp4")):
            time.sleep(getattr(self.server, "delay", 0.15))
        return super().do_GET()


def start_site(site):
    handler = lambda *a, **kw: Site(*a, directory=site, **kw)  # noqa: E731
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    httpd.tracker = {"lock": threading.Lock(), "paths": []}
    httpd.refuse = None
    httpd.delay = 0.15
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}"


class FakeExtension:
    def __init__(self, path, auto_ack=True):
        self.auto_ack = auto_ack
        self.messages = []
        self._lock = threading.Lock()
        self._send_lock = threading.Lock()
        self.sock = channel.connect(path, 0.05)
        self._running = True
        self.thread = threading.Thread(target=self._reader, daemon=True)
        self.thread.start()
        self.send({"v": 2, "type": "hello", "id": "hello-1",
                   "extension_version": "0.3.0", "protocol": 2})

    def send(self, message):
        data = (json.dumps(message) + "\n").encode()
        with self._send_lock:
            self.sock.sendall(data)

    def _reader(self):
        buf = b""
        while self._running:
            try:
                chunk = self.sock.recv(65536)
            except socket.timeout:
                continue
            except OSError:
                return
            if not chunk:
                return
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                with self._lock:
                    self.messages.append(msg)
                if self.auto_ack and msg.get("type") == "redetect.request":
                    self.send({"v": 2, "type": "redetect.ack", "re": msg.get("id"),
                               "job_id": msg.get("job_id"), "found": True})

    def find(self, mtype):
        with self._lock:
            return [m for m in self.messages if m.get("type") == mtype]

    def wait_for(self, mtype, timeout=5):
        end = time.time() + timeout
        while time.time() < end:
            found = self.find(mtype)
            if found:
                return found[-1]
            time.sleep(0.01)
        return None

    def close(self):
        self._running = False
        try:
            self.sock.close()
        except OSError:
            pass


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class ResumeFlowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])
        cls.fixture = tempfile.mkdtemp(prefix="sg-flow-")
        cls.site = build_hls_tracks(cls.fixture, seconds=32, seg=4)
        cls.httpd, cls.base = start_site(cls.site)
        cls.playlist = Path(cls.site, "v.m3u8").read_text()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        shutil.rmtree(cls.fixture, ignore_errors=True)

    def setUp(self):
        Path(self.site, "v.m3u8").write_text(self.playlist)
        try:
            Path(self.site, "new.m3u8").unlink()
        except OSError:
            pass
        self.httpd.refuse = None
        self.httpd.delay = 0.4
        with self.httpd.tracker["lock"]:
            self.httpd.tracker["paths"].clear()
        self.work = tempfile.mkdtemp(prefix="sg-flow-run-")
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))
        sandbox_paths(self, cache=self.work, db=Path(self.work) / "t.db", settings=Path(self.work) / "s.json")
        os.makedirs(Path(self.work, "out"), exist_ok=True)
        self.app = App()
        self.app.set_clock(lambda: time.monotonic())
        self.sock_path = Path(self.work) / "s.sock"
        self.server = ExtensionServer(self.app, path=self.sock_path)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.ext = FakeExtension(self.sock_path)
        self.addCleanup(self.ext.close)
        from app.ui.main_window import MainWindow
        self.window = MainWindow(self.app, self.server)
        self.addCleanup(self.window.hide)
        self.addCleanup(self.app.engine.shutdown)
        self.addCleanup(self._stop_window)
        self.assertTrue(wait_qt(self.qt, self.server.has_clients, 5))

    def _stop_window(self):
        self.window._waiting_timer.stop()
        self.window._browser_timer.stop()
        self.window.close()
        self.window.deleteLater()
        self.qt.processEvents()

    def _job(self):
        return self.app.create_job(
            stream_url=self.base + "/v.m3u8", capture=fresh_capture(),
            mode="full", start=None, end=None, exact=False, quality="",
            title="Resume", filename_base="Resume",
            out_dir=os.path.join(self.work, "out"),
            page_url=self.base + "/watch#part", is_master=False)

    def _cancel_after_two(self, job):
        self.app.engine.submit(job)
        self.assertTrue(wait_qt(
            self.qt, lambda: job.segments_done >= 1, 60), job.error)
        self.app.engine.cancel(job.id)
        # wait for the runner to end (the stop happened), not 20 s
        self.assertEqual(wait_stopped(self.app.engine, job, self.qt), "cancelled",
                         job.error)
        self.assertTrue(job.tmp_dir and Path(job.tmp_dir).is_dir())
        return sorted(int(p.stem[1:]) for p in Path(job.tmp_dir).glob("v*.seg"))

    def _waiting(self, job, expect_ack=True):
        self.httpd.refuse = 403
        self.app.engine.continue_job(job.id)
        self.assertTrue(wait_qt(
            self.qt, lambda: job.state == "needs_link", 20), job.error)
        self.assertTrue(wait_qt(
            self.qt, lambda: job.id in self.app.waiting_job_ids(), 5))
        self.assertTrue(self.ext.wait_for("redetect.request"), "no watch request")
        if expect_ack:
            nonce = self.app.waiting_nonce(job.id)
            self.assertTrue(wait_qt(
                self.qt, lambda: self.app.redetect_ack_state(nonce) is True, 3),
                "no acknowledgement within 3 seconds")
        self.httpd.refuse = None

    def _payload(self, job, playlist="v.m3u8", page=None):
        cap = fresh_capture()
        url = self.base + "/" + playlist
        return {
            "v": 2, "type": "stream.detected", "for_job": job.id,
            "page": {"url": page or (self.base + "/watch#part"),
                     "title": "Resume"},
            "stream": {
                "playlistUrl": url,
                "kind": "hls",
                "pageUrl": page or (self.base + "/watch#part"),
                "capture": {
                    "headers": cap.headers, "userAgent": cap.user_agent,
                    "capturedAt": cap.captured_at,
                },
            },
        }

    def _schedule_dialog(self, choice="resume", name=None, check=None):
        state = {}

        def answer(attempt=0):
            dialog = self.window.last_resume_dialog
            if dialog is None:
                if attempt < 100:
                    QTimer.singleShot(30, lambda: answer(attempt + 1))
                return
            # the Continue dialog defaults to "Not now" (never Start over)
            state["default"] = dialog.cancel_btn.isDefault()
            state["verdict"] = dialog.verdict_label.text()
            if name:
                dialog.name_edit.setText(name)
            if check:
                check[0](dialog)
            dialog.choose(choice)

        QTimer.singleShot(30, answer)
        return state

    def _send(self, payload):
        self.ext.send(payload)
        self.assertTrue(wait_qt(
            self.qt, lambda: any(
                m.get("for_job") == payload.get("for_job")
                for m in self.ext.find("ack")), 5),
                "extension never saw the ack")

    def _requested(self):
        with self.httpd.tracker["lock"]:
            paths = list(self.httpd.tracker["paths"])
        out = []
        for path in paths:
            m = SEGMENT_RE.search(path)
            if m:
                out.append(int(m.group(1)))
        return set(out)

    def test_matching_stream_defaults_to_resume_and_fetches_only_missing(self):
        job = self._job()
        kept = set(self._cancel_after_two(job))
        self._waiting(job)
        with self.httpd.tracker["lock"]:
            self.httpd.tracker["paths"].clear()
        state = self._schedule_dialog("resume", name="Renamed")
        self._send(self._payload(job))
        self.assertTrue(wait_qt(
            self.qt, lambda: job.state in ("done", "failed"), 120), job.error)
        self.assertEqual(job.state, "done", job.error)
        self.assertTrue(state.get("default"), "the dialog must default to Not now")
        self.assertIn("same video", state.get("verdict", ""))
        self.assertNotIn(kept, self._requested())
        # the confirmed name is the file name; the page title stays
        self.assertEqual(job.name, "Renamed")
        self.assertNotEqual(job.title, "Renamed")
        self.assertIn("Renamed", Path(job.path).name)
        self.assertTrue(self.ext.find("redetect.request"))

    def test_changed_durations_default_to_start_over_and_delete_old_folder(self):
        job = self._job()
        self._cancel_after_two(job)
        old_folder = Path(job.tmp_dir)
        self._waiting(job)
        lines = []
        for line in Path(self.site, "v.m3u8").read_text().splitlines():
            lines.append("#EXTINF:6.000000," if line.startswith("#EXTINF:") else line)
        Path(self.site, "v.m3u8").write_text("\n".join(lines) + "\n")
        with self.httpd.tracker["lock"]:
            self.httpd.tracker["paths"].clear()
        state = self._schedule_dialog("start_over")
        self._send(self._payload(job))
        self.assertTrue(wait_qt(
            self.qt, lambda: job.state in ("done", "failed"), 120), job.error)
        self.assertEqual(job.state, "done", job.error)
        # Start over is explicit and never the default; "Not now" is
        self.assertTrue(state.get("default"), "a changed stream must default to Not now")
        self.assertIn("duration", state.get("verdict", "").lower())
        self.assertFalse(old_folder.exists(), "Start over must delete the old parts")
        expected = set(range(len(re.findall(
            r"^#EXTINF:", Path(self.site, "v.m3u8").read_text(), re.M))))
        self.assertTrue(expected <= self._requested(),
                        f"expected {sorted(expected)}, got {sorted(self._requested())}")

    def test_cancel_in_resume_dialog_keeps_parts_and_link(self):
        job = self._job()
        kept = set(self._cancel_after_two(job))
        folder = Path(job.tmp_dir)
        self._waiting(job)
        self._schedule_dialog("cancel")
        self._send(self._payload(job))
        self.assertTrue(wait_qt(self.qt, lambda: job.state == "cancelled", 5))
        self.assertTrue(folder.is_dir(), "Cancel must keep the partial folder")
        self.assertTrue(self.app.engine.links.exists(job.id),
                        "Cancel must keep the saved link for Retry")
        self.assertIn("cancelled", job.error.lower())
        self.assertEqual(
            kept, {int(p.stem[1:]) for p in folder.glob("v*.seg")})

    def test_no_connected_extension_fails_waiting_immediately(self):
        job = self._job()
        self._cancel_after_two(job)
        folder = Path(job.tmp_dir)
        self.ext.close()
        self.assertTrue(wait_qt(self.qt, lambda: not self.server.has_clients(), 5))
        self.httpd.refuse = 403
        self.app.engine.continue_job(job.id)
        # the row keeps needing a link, with the
        # reason; it is never failed for a missing browser
        self.assertTrue(wait_qt(self.qt, lambda: job.state == "needs_link"
                                and job.error == "Open the video page in Firefox", 10),
                        (job.state, job.error))
        self.qt.processEvents()
        self.assertEqual(job.state, "needs_link")
        self.assertTrue(folder.is_dir())

    def test_different_stream_key_same_page_asks_before_dialog(self):
        job = self._job()
        self._cancel_after_two(job)
        self._waiting(job)
        Path(self.site, "new.m3u8").write_text(self.playlist)
        asked = []
        with mock.patch.object(
                QMessageBox, "question",
                side_effect=lambda *a, **k: asked.append(a[2]) or QMessageBox.No):
            self._send(self._payload(job, playlist="new.m3u8"))
            self.assertTrue(wait_qt(self.qt, lambda: bool(asked), 10))
        self.assertIn("different stream", asked[0].lower())
        self.assertEqual(job.state, "needs_link")
        self.assertIsNone(self.window.last_resume_dialog)
        self.assertTrue(wait_qt(self.qt, lambda: len(
            self.ext.find("redetect.request")) == 2, 5),
            "No must restart the browser watch")

    def test_fresh_link_list_picks_the_same_rendition(self):
        # the extension sends every playlist seen within 3 s; the first
        # is another stream, the second the job's own: no question, resumed
        job = self._job()
        self._cancel_after_two(job)
        self._waiting(job)
        Path(self.site, "new.m3u8").write_text(self.playlist)
        payload = self._payload(job, playlist="new.m3u8")
        payload["streams"] = [dict(payload["stream"]), self._payload(job)["stream"]]
        asked = []
        state = self._schedule_dialog("resume")
        with mock.patch.object(
                QMessageBox, "question",
                side_effect=lambda *a, **k: asked.append(a[2]) or QMessageBox.No):
            self._send(payload)
            self.assertTrue(wait_qt(self.qt, lambda: bool(asked) or job.state in (
                "done", "failed"), 120), job.error)
        self.assertEqual(asked, [])
        self.assertEqual(job.state, "done", job.error)
        self.assertIn("same video", state.get("verdict", ""))

    def test_stop_waiting_keeps_parts_and_cancels_browser_watch(self):
        job = self._job()
        self._cancel_after_two(job)
        folder = Path(job.tmp_dir)
        self._waiting(job)
        self.window.refresh()
        # "Stop waiting" is the row's Cancel (button and context menu)
        self.window.select_job(job.id)
        self.window.trigger("cancel")
        self.assertTrue(wait_qt(self.qt, lambda: job.state == "cancelled", 5))
        self.assertTrue(folder.is_dir(), "stopping must keep the kept parts")
        cancel = self.ext.wait_for("redetect.cancel")
        self.assertIsNotNone(cancel, "the extension watch was not cancelled")
        self.assertIn("Stopped waiting", job.error)

    def test_two_minute_timeout_cancels_watch_and_keeps_parts(self):
        job = self._job()
        self._cancel_after_two(job)
        folder = Path(job.tmp_dir)
        self._waiting(job)
        now = time.monotonic()
        job.waiting_until = now + 120
        self.app.set_clock(lambda: now + 121)
        self.window.tick_waiting()
        self.assertTrue(wait_qt(self.qt, lambda: job.state == "failed", 5))
        self.assertIn("2 minutes", job.error)
        self.assertTrue(folder.is_dir())
        self.assertIsNotNone(self.ext.wait_for("redetect.cancel"))

    def test_extension_timeout_message_fails_waiting_job(self):
        job = self._job()
        self._cancel_after_two(job)
        folder = Path(job.tmp_dir)
        self._waiting(job)
        self.ext.send({
            "v": 2, "type": "redetect.timeout", "job_id": job.id,
            "nonce": self.ext.find("redetect.request")[-1].get("id"),
        })
        self.assertTrue(wait_qt(self.qt, lambda: job.state == "failed", 5))
        self.assertIn("browser stopped looking", job.error)
        self.assertTrue(folder.is_dir(), "a browser timeout must keep kept parts")

    def test_missing_ack_fails_with_plain_language(self):
        self.ext.auto_ack = False
        job = self._job()
        self._cancel_after_two(job)
        self._waiting(job, expect_ack=False)
        nonce = self.app.waiting_nonce(job.id)
        self.window._redetect_ack_timeout(nonce)
        self.assertTrue(wait_qt(self.qt, lambda: job.state == "failed", 5))
        self.assertIn("did not acknowledge", job.error)
        self.assertIsNotNone(self.ext.wait_for("redetect.cancel"))

    def test_disconnect_while_waiting_keeps_needs_link_and_asks_again(self):
        # a live wait that loses the extension keeps
        # "needs link" (it was failed at once), and asks again on reconnect
        job = self._job()
        self._cancel_after_two(job)
        folder = Path(job.tmp_dir)
        self._waiting(job)
        self.ext.close()
        self.assertTrue(wait_qt(self.qt, lambda: "disconnected" in (job.error or ""), 8),
                        job.error)
        wait_qt(self.qt, lambda: job.state != "needs_link", 1.0)   # it must not end
        self.assertEqual(job.state, "needs_link")
        self.assertNotIn(job.id, self.app.waiting_job_ids(), "no browser watch is open")
        self.assertTrue(folder.is_dir())
        again = FakeExtension(self.sock_path)
        self.addCleanup(again.close)
        self.assertTrue(wait_qt(self.qt, lambda: again.find("redetect.request"), 10),
                        "not asked again")
        self.assertEqual(job.state, "needs_link")

    def test_tab_detection_without_for_job_never_touches_waiting_job(self):
        job = self._job()
        self._cancel_after_two(job)
        self._waiting(job)
        self.app.signals.detect_requested.disconnect(self.window._on_detect_request)
        self.ext.send({
            "v": 2, "type": "stream.detected",
            "page": {"url": self.base + "/watch", "title": "Other"},
            "streams": [{"playlistUrl": self.base + "/v.m3u8",
                         "capture": {"headers": {}}}],
        })
        time.sleep(0.3)
        self.qt.processEvents()
        self.assertEqual(job.state, "needs_link")
        self.assertIsNone(self.window.last_resume_dialog)
        self.assertIn(job.id, self.app.waiting_job_ids())


if __name__ == "__main__":
    unittest.main()
