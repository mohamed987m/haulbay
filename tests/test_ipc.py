"""The extension channel in app/ipc speaks protocol v2 only.

- a malformed v2 message gets an `error` reply, the connection stays and no
  traceback reaches the console;
- a ping is answered within 0.5 s while a fresh link is being inspected
  (the inspection runs on a worker thread, not on the socket thread);
- extensions 0.3.0 and 0.3.1 (both send v2 with `type`; 0.3.0 differs only
  in its stream detection) get a welcome and their detections are accepted;
- a message in the old `action` form is ignored with one log line;
- `redetect.result` (never sent by an extension) is an unknown type;
- `--no-ui` answers a detection honestly instead of acknowledging and
  dropping it;
- a focus request reaches the GUI thread through the Qt bridge.
"""

import http.server
import io
import json
import logging
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import sandbox_paths, sandboxed_xdg  # noqa: E402

from PySide6.QtCore import QObject, Slot  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.context import App  # noqa: E402
from app.core import states  # noqa: E402
from app.hls.capture import Capture  # noqa: E402
from app.ipc.server import ExtensionServer  # noqa: E402
from fixtures.fake_firefox import FakeNativePort  # noqa: E402

_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


class Lines(logging.Handler):
    def __init__(self):
        super().__init__()
        self.stream = io.StringIO()
        self.setFormatter(logging.Formatter("%(levelname)s %(message)s"))

    def emit(self, record):
        self.stream.write(self.format(record) + "\n")

    def text(self):
        return self.stream.getvalue()


class SlowPlaylist(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        time.sleep(3.0)          # a slow site while the fresh link is read
        body = b"#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:2.0,\ns0.ts\n#EXT-X-ENDLIST\n"
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class IpcCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-ipc-")
        self.addCleanup(shutil.rmtree, self.work, True)
        sandbox_paths(self, cache=self.work, db=Path(self.work) / "t.db",
                      settings=Path(self.work) / "s.json")
        self.app = App()
        self.addCleanup(self.app.history.close)
        self.sock = str(Path(self.work) / "s.sock")
        self.server = ExtensionServer(self.app, path=Path(self.sock))
        self.server.start()
        self.addCleanup(self.server.stop)
        self.log = Lines()
        logger = logging.getLogger("haulbay")
        logger.addHandler(self.log)
        self.addCleanup(logger.removeHandler, self.log)
        self.addCleanup(logger.setLevel, logger.level)
        logger.setLevel(logging.INFO)

    def port(self, version="0.3.1"):
        p = FakeNativePort(self.sock).connect()
        self.addCleanup(p.close)
        self.assertEqual(p.hello(version=version).get("type"), "welcome")
        return p


class MalformedTest(IpcCase):
    def test_malformed_v2_gets_an_error_and_the_connection_stays(self):
        p = self.port()
        bad = [{"tabId": "x"}, {"streams": [1]}, {"streams": "all"},
               {"page": "nope"}, {"for_job": "abc"},
               {"streams": [{"playlistUrl": "u", "capture": "cookie"}]}]
        for i, extra in enumerate(bad):
            with self.subTest(extra=extra):
                p.send(dict({"v": 2, "type": "stream.detected", "id": f"b{i}"}, **extra))
                reply = p.recv()
                self.assertEqual((reply.get("type"), reply.get("code"), reply.get("re")),
                                 ("error", "bad-message", f"b{i}"))
                self.assertEqual(p.ping().get("type"), "pong")
        self.assertNotIn("Traceback", self.log.text())
        self.assertNotIn("ERROR", self.log.text())

    def test_unknown_and_removed_types(self):
        p = self.port()
        for mtype in ("nonsense", "redetect.result", None):
            with self.subTest(mtype=mtype):
                p.send({"v": 2, "type": mtype, "id": "u"})
                reply = p.recv()
                self.assertEqual((reply.get("type"), reply.get("code")),
                                 ("error", "unknown-type"))
        self.assertEqual(p.ping().get("type"), "pong")

    def test_old_action_form_is_ignored_with_a_log_line(self):
        p = FakeNativePort(self.sock).connect()
        self.addCleanup(p.close)
        p.send({"action": "ping"})
        p.send({"action": "detect", "tabId": 1})
        with self.assertRaises(OSError):      # nothing comes back
            p.recv(timeout=0.5)
        self.assertEqual(self.log.text().count("without protocol v2"), 2)
        self.assertEqual(p.ping().get("type"), "pong")


class ExtensionVersionsTest(IpcCase):
    def test_0_3_0_and_0_3_1_connect_and_detect(self):
        got = []
        self.app.signals.detect_requested.connect(got.append)
        for version in ("0.3.0", "0.3.1"):
            with self.subTest(version=version):
                p = self.port(version)
                # the shipped form: v2 + type, plus the old `action` field
                p.send({"v": 2, "type": "stream.detected", "action": "detect",
                        "id": "d", "tabId": 3, "position": None, "streamId": "",
                        "page": {"url": "https://page.example.invalid/w", "title": "T"},
                        "video": {"duration": None},
                        "streams": [{"streamId": "s", "playlistUrl": "http://127.0.0.1:1/m.m3u8",
                                     "kind": "hls", "capture": {"headers": {}},
                                     "resourceType": "xmlhttprequest", "at": 1}]})
                reply = p.recv()
                self.assertEqual((reply.get("type"), reply.get("ok")), ("stream.ack", True))
                self.assertIn(f"version {version}", self.log.text())
        end = time.time() + 2
        while len(got) < 2 and time.time() < end:
            self.qt.processEvents()
            time.sleep(0.02)
        self.assertEqual(len(got), 2)

    def test_any_addon_version_with_protocol_2_gets_a_welcome(self):
        """App and add-on versions are apart; the
        published add-on 0.8.1 and a later one connect to any app version."""
        for version in ("0.8.1", "9.9.9"):
            with self.subTest(version=version):
                self.assertEqual(self.port(version).ping().get("type"), "pong")
                self.assertIn(f"version {version}, protocol 2", self.log.text())

    def test_headless_detection_is_answered_honestly(self):
        self.server.headless = True
        p = self.port()
        reply = p.stream_detected("http://127.0.0.1:1/m.m3u8",
                                  "https://page.example.invalid/w", {})
        self.assertEqual((reply.get("ok"), reply.get("error")), (False, "no-window"))
        self.assertIn("window", reply.get("message", ""))


class AddonFactsTest(IpcCase):
    """The add-on's facts, checked word by word,
    logged under the request id; never an address or title."""

    def detect(self, diag=None, streams_diag=(None,)):
        streams = []
        for n, d in enumerate(streams_diag):
            s = {"streamId": f"s{n}", "playlistUrl": f"http://127.0.0.1:1/m{n}.m3u8",
                 "kind": "hls", "capture": {"headers": {}}, "resourceType": "xmlhttprequest",
                 "at": 1}
            if d is not None:
                s["diag"] = d
            streams.append(s)
        msg = {"v": 2, "type": "stream.detected", "id": "d", "tabId": 3, "position": None,
               "streamId": "", "page": {"url": "https://page.example.invalid/w?t=secret",
                                        "title": "Secret Title"},
               "video": {"duration": 600}, "streams": streams}
        if diag is not None:
            msg["diag"] = diag
        p = self.port()
        with self.assertLogs("app.diag", "INFO") as logs:
            p.send(msg)
            reply = p.recv()
        self.assertEqual((reply.get("type"), reply.get("ok")), ("stream.ack", True))
        from app.support.report import scrub_report
        lines = [r.getMessage() for r in logs.records]
        for line in lines:
            self.assertTrue(line.startswith(f"diag request {reply['requestId']}: "), line)
            for word in ("http", "127.0.0.1", "example", "secret", "Secret"):
                self.assertNotIn(word, line)
            self.assertEqual(scrub_report(line, home="/home" + "/fakeuser", user="fakeuser",
                                          computer="fakebox"), line)
        return [line.split(": ", 1)[1] for line in lines]

    def test_the_click_and_its_streams(self):
        self.assertEqual(self.detect(
            {"titleFrom": "frame", "tabTitle": False, "frameTitle": True, "depth": 1,
             "cross": True},
            [{"depth": 1, "cross": True, "clickFrame": True, "ageS": 8, "loads": 2},
             {"depth": 0, "cross": False, "clickFrame": False, "ageS": 103, "loads": 1},
             {"depth": 2, "cross": None, "clickFrame": None, "ageS": 9999, "loads": 99}]), [
            "title from=frame tab_title=empty frame_title=set click depth=1 cross=yes",
            "streams=3 s1=depth1,cross,click-frame,age8s,loads2 "
            "s2=depth0,same,other-frame,age103s,loads1 "
            "s3=depth2+,site-unknown,frame-unknown,age9999s,loads99"])

    def test_an_older_addon_sends_none(self):
        self.assertEqual(self.detect(), [
            "title from=unknown tab_title=unknown frame_title=unknown click depth=unknown "
            "cross=unknown", "streams=1 s1=unknown"])

    def test_a_line_that_cannot_be_built_never_stops_the_click(self):
        from unittest import mock
        from app.ipc import protocol
        got = []
        self.app.signals.detect_requested.connect(got.append)
        p = self.port()
        with mock.patch.object(protocol, "stream_facts", side_effect=RuntimeError("boom")):
            reply = p.stream_detected("http://127.0.0.1:1/m.m3u8",
                                      "https://page.example.invalid/w", {})
        self.assertEqual((reply.get("type"), reply.get("ok")), ("stream.ack", True))
        end = time.time() + 2
        while not got and time.time() < end:
            self.qt.processEvents()
            time.sleep(0.02)
        self.assertEqual(len(got), 1)

    def test_odd_values_are_other_and_never_echoed(self):
        self.assertEqual(self.detect(
            {"titleFrom": "https://secret.example/", "tabTitle": "yes", "depth": 7,
             "cross": 1},
            [{"depth": True, "cross": "x", "clickFrame": 0, "ageS": -1, "loads": 1.5}, "s"]), [
            "title from=other tab_title=other frame_title=unknown click depth=other "
            "cross=other",
            "streams=2 s1=depth-other,site-other,frame-other,age-other,loads-other "
            "s2=unknown"])


class SocketThreadTest(IpcCase):
    def test_ping_answered_during_inspection(self):
        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), SlowPlaylist)
        httpd.daemon_threads = True
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        url = f"http://127.0.0.1:{httpd.server_address[1]}/v.m3u8"
        job = self.app.create_job(
            stream_url=url, capture=Capture(headers={"Referer": "https://page.example.invalid/w"},
                                            origin_host="127.0.0.1"),
            mode="full", start=None, end=None, exact=False, quality="", title="T",
            filename_base="T", out_dir=self.work, page_url="https://page.example.invalid/w",
            is_master=False)
        job.id = 61
        job.state = states.NEEDS_LINK
        self.app.engine.register(job)
        p = self.port()
        nonce = self.app.ask_redetect(61, self.server.push)
        request = p.recv()
        self.assertEqual(request.get("type"), "redetect.request")
        for legacy in ("action", "nonce", "tabId", "pageUrl", "playlistUrl"):
            self.assertNotIn(legacy, request)
        self.assertEqual(request.get("id"), nonce)
        start = time.monotonic()
        p.send({"v": 2, "type": "stream.detected", "id": "f", "for_job": 61,
                "page": {"url": "https://page.example.invalid/w", "title": "T"},
                "stream": {"playlistUrl": url, "capture": {"headers": {"Referer": "x"}},
                           "pageUrl": "https://page.example.invalid/w"}})
        ack = p.recv()
        self.assertEqual((ack.get("type"), ack.get("ok")), ("ack", True))
        self.assertEqual(p.ping().get("type"), "pong")
        self.assertLess(time.monotonic() - start, 0.5,
                        "the socket thread waited for the slow site")
        self.app.join_inspections(10)


class BridgeTest(IpcCase):
    def test_focus_runs_on_the_gui_thread(self):
        seen = []

        class Spy(QObject):
            @Slot()
            def hit(self):
                seen.append(threading.current_thread() is threading.main_thread())

        spy = Spy()
        self.app.signals.focus_requested.connect(spy.hit)
        p = FakeNativePort(self.sock).connect()
        self.addCleanup(p.close)
        p.send({"v": 2, "type": "focus", "id": "f"})
        self.assertEqual(p.recv().get("ok"), True)
        end = time.time() + 2
        while not seen and time.time() < end:
            self.qt.processEvents()
            time.sleep(0.02)
        self.assertEqual(seen, [True])

    def test_engine_events_from_a_worker_reach_the_gui_thread(self):
        seen = []

        class Spy(QObject):
            @Slot(object)
            def hit(self, job):
                seen.append(threading.current_thread() is threading.main_thread())

        spy = Spy()
        self.app.signals.job_event.connect(spy.hit)
        t = threading.Thread(target=lambda: self.app.signals.job_event.emit(object()))
        t.start()
        t.join()
        end = time.time() + 2
        while not seen and time.time() < end:
            self.qt.processEvents()
            time.sleep(0.02)
        self.assertEqual(seen, [True])


if __name__ == "__main__":
    unittest.main()
