"""The size of a stream BEFORE Start, measured by
the app with the planning's sampler and given to the popup (protocol
`size.request` / `size.result`) and the download dialog. The site
advertises a BANDWIDTH 2.5 times the real rate and its parts vary in size;
the answers must stay within the 5e tolerances, come from ONE worker thread
with one probe at a time, and be cached for the session. Also the socket
server's limits: a hello deadline, a client cap, and replies and
pushes that never interleave."""

import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import sandbox_paths, sandboxed_xdg  # noqa: E402

from PySide6.QtWidgets import QApplication  # noqa: E402

from app.platform import channel  # noqa: E402
from app.context import App  # noqa: E402
from app.core import stream_size  # noqa: E402
from app.hls import size as hls_size  # noqa: E402
from app.hls.capture import Capture  # noqa: E402
from app.ipc.server import ExtensionServer  # noqa: E402
from app.media import tools  # noqa: E402
from fixtures.signed_hls import SignedHlsSite, build_content  # noqa: E402
from test_pipeline import wait_for, wait_qt  # noqa: E402

HAVE_FFMPEG = tools.find_tool("ffmpeg") is not None
# the 5e planning tolerance: 5 samples of parts that differ by up to 60 KB
TOLERANCE = 0.15

_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


def capture_for(site):
    h = site.capture_headers()
    return Capture(headers=dict(h), user_agent=h["User-Agent"], origin_host="127.0.0.1")


class Client:
    """A raw socket client of the app (what the native host relays)."""

    def __init__(self, path, version="0.4.0", hello=True):
        self.sock = channel.connect(path, 0.05)
        self.buf = b""
        self.lines = []
        if hello:
            self.send({"v": 2, "type": "hello", "id": "h", "extension_version": version,
                       "protocol": 2})

    def send(self, msg):
        self.sock.sendall((json.dumps(msg) + "\n").encode())

    def read(self, until, timeout=10):
        end = time.time() + timeout
        while time.time() < end:
            for line in self.lines:
                if until(line):
                    return line
            try:
                chunk = self.sock.recv(1 << 20)
            except socket.timeout:
                continue
            if not chunk:
                return None
            self.buf += chunk
            while b"\n" in self.buf:
                raw, self.buf = self.buf.split(b"\n", 1)
                self.lines.append(json.loads(raw))   # a broken line raises here
        return None

    def closed(self, timeout=10):
        end = time.time() + timeout
        while time.time() < end:
            try:
                if self.sock.recv(65536) == b"":
                    return True
            except socket.timeout:
                continue
            except OSError:
                return True
        return False

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass


class AppCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-size-before-")
        self.addCleanup(shutil.rmtree, self.work, True)
        sandbox_paths(self, cache=self.work, db=Path(self.work) / "h.db",
                      settings=Path(self.work) / "s.json")
        self.app = App()
        self.addCleanup(self.app.engine.shutdown)

    def server(self, **kw):
        server = ExtensionServer(self.app, path=Path(self.work) / "s.sock", **kw)
        server.start()
        self.addCleanup(server.stop)
        return server


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class SizeAnswerTest(AppCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.content_dir = tempfile.mkdtemp(prefix="sg-size-before-site-")
        cls.content = build_content(cls.content_dir, seconds=60, seg=2)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.content_dir, ignore_errors=True)

    def site(self, **kw):
        kw.setdefault("bandwidth_factor", 2.5)
        kw.setdefault("variable_sizes", True)
        site = SignedHlsSite(self.content, **kw).start()
        self.addCleanup(site.stop)
        return site

    def ask(self, site):
        got, threads = [], []

        def done(answer):
            threads.append(threading.current_thread().name)
            got.append(answer)

        self.app.sizes.request(site.master_url, capture_for(site), done)
        self.assertTrue(wait_for(lambda: got, 30))
        return got[0], threads[0]

    def test_the_answer_is_close_on_the_worker_and_cached(self):
        site = self.site()
        answer, thread = self.ask(site)
        self.assertEqual(thread, "stream-size", "measured on the size worker")
        self.assertEqual(answer.quality, hls_size.SAMPLED)
        # the popup's default is the highest variant: both serve the same
        # parts here, with the audio track the default rendition picks
        real = site.raw_bytes()
        self.assertLessEqual(abs(answer.total - real) / real, TOLERANCE,
                             f"{answer.total} vs {real}")
        asked = len(site.requests)
        again, _t = self.ask(site)
        self.assertIs(again, answer)
        self.assertEqual(len(site.requests), asked, "the second answer is the cached one")

    def test_a_few_workers_at_most_even_for_several_questions(self):
        # qualities are measured in parallel (5 at most, within
        # the per-host cap); never more workers, and no HEAD sampler thread
        sites = [self.site() for _ in range(3)]
        seen = {"samplers": 0, "workers": 0}
        stop = threading.Event()
        # only threads of this test: other tests may leave idle workers or
        # an abandoned probe behind in this process
        before = set(threading.enumerate())

        def watch():
            while not stop.is_set():
                names = [t.name for t in threading.enumerate() if t not in before]
                seen["samplers"] = max(seen["samplers"], names.count("size-sample"))
                seen["workers"] = max(seen["workers"], names.count("stream-size"))
                time.sleep(0.002)

        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        got = []
        for site in sites:
            self.app.sizes.request(site.master_url, capture_for(site), got.append)
        self.assertTrue(wait_for(lambda: len(got) == 3, 60))
        stop.set()
        watcher.join(2)
        self.assertEqual(seen["samplers"], 0)
        self.assertGreaterEqual(seen["workers"], 1)
        self.assertLessEqual(seen["workers"], stream_size.WORKERS)

    def test_the_popup_question_over_the_socket(self):
        site = self.site()
        server = self.server()
        client = Client(server.path)
        self.addCleanup(client.close)
        self.assertTrue(client.read(lambda m: m.get("type") == "welcome"))
        h = site.capture_headers()
        client.send({"v": 2, "type": "size.request", "id": "s1", "streams": [
            {"streamId": "one", "playlistUrl": site.master_url,
             "capture": {"headers": h, "userAgent": h["User-Agent"]}},
            {"streamId": "gone", "playlistUrl": site.playlist_origin + "/nothing.m3u8",
             "capture": {"headers": h}}]})
        reply = client.read(lambda m: m.get("re") == "s1", 30)
        self.assertEqual(reply["type"], "size.result")
        sizes = {s["streamId"]: s for s in reply["sizes"]}
        real = site.raw_bytes()
        self.assertLessEqual(abs(sizes["one"]["total"] - real) / real, TOLERANCE)
        self.assertEqual(sizes["one"]["quality"], hls_size.SAMPLED)
        self.assertIsNone(sizes["gone"]["total"], "no answer, never a guess")

    def test_the_dialog_line_is_replaced_by_the_answer(self):
        from app.ui.dialogs import DownloadDialog

        site = self.site()
        dlg = DownloadDialog(self.app, "An invented page title",
                             [(site.master_url, capture_for(site))], position=None)
        self.addCleanup(dlg.deleteLater)
        self.assertTrue(wait_qt(self.qt, lambda: dlg.size_text().startswith("Size: ~"), 60),
                        dlg.size_text())
        number, unit = dlg.size_text()[len("Size: ~"):].split()
        shown = float(number) * {"KiB": 1024, "MiB": 1024 ** 2}[unit]
        real = site.raw_bytes()
        self.assertLessEqual(abs(shown - real) / real, TOLERANCE, (dlg.size_text(), real))
        self.assertIn("real parts", dlg.size_label.toolTip())
        self.assertEqual(dlg.size_estimate()[1], hls_size.SAMPLED)


class ProtocolTest(AppCase):
    def test_a_malformed_size_question_gets_an_error_and_the_link_stays(self):
        server = self.server()
        client = Client(server.path)
        self.addCleanup(client.close)
        self.assertTrue(client.read(lambda m: m.get("type") == "welcome"))
        client.send({"v": 2, "type": "size.request", "id": "bad", "streams": "x"})
        err = client.read(lambda m: m.get("re") == "bad")
        self.assertEqual((err["type"], err["code"]), ("error", "bad-message"))
        client.send({"v": 2, "type": "ping", "id": "p"})
        self.assertTrue(client.read(lambda m: m.get("re") == "p"))

    def test_an_old_extension_still_gets_its_welcome(self):
        server = self.server()
        for version in ("0.3.0", "0.3.1", "0.4.0"):
            with self.subTest(version=version):
                client = Client(server.path, version=version)
                self.addCleanup(client.close)
                self.assertTrue(client.read(lambda m: m.get("type") == "welcome"))

    def test_a_connection_without_hello_is_closed_after_the_deadline(self):
        server = self.server(hello_deadline=0.5)
        silent = Client(server.path, hello=False)
        self.addCleanup(silent.close)
        talker = Client(server.path)
        self.addCleanup(talker.close)
        self.assertTrue(silent.closed(6), "the silent connection stayed open")
        talker.send({"v": 2, "type": "ping", "id": "p"})
        self.assertTrue(talker.read(lambda m: m.get("re") == "p"), "the greeted one stays")

    def test_the_client_cap(self):
        server = self.server(max_clients=3)
        clients = [Client(server.path) for _ in range(3)]
        for c in clients:
            self.addCleanup(c.close)
            self.assertTrue(c.read(lambda m: m.get("type") == "welcome"))
        extra = Client(server.path, hello=False)
        self.addCleanup(extra.close)
        self.assertTrue(extra.closed(5), "a connection over the cap was kept")
        clients[0].send({"v": 2, "type": "ping", "id": "p"})
        self.assertTrue(clients[0].read(lambda m: m.get("re") == "p"))

    def test_replies_and_pushes_never_interleave(self):
        # pushes (another thread) and replies on one connection
        server = self.server()
        client = Client(server.path)
        self.addCleanup(client.close)
        self.assertTrue(client.read(lambda m: m.get("type") == "welcome"))
        big = "x" * 200_000

        def pushes():
            for n in range(40):
                server.push({"v": 2, "type": "redetect.cancel", "job_id": n, "pad": big})

        def pings():
            for n in range(200):
                client.send({"v": 2, "type": "ping", "id": f"p{n}"})

        client.sock.settimeout(2.0)     # the sender may wait while we read
        pusher = threading.Thread(target=pushes, daemon=True)
        pinger = threading.Thread(target=pings, daemon=True)
        pusher.start()
        pinger.start()
        # every line must parse (read raises on a broken line)
        self.assertTrue(client.read(lambda m: m.get("re") == "p199", 30))
        # keep reading (a silent client would be dropped after 10 s)
        self.assertTrue(client.read(
            lambda m: m.get("type") == "redetect.cancel" and m.get("job_id") == 39, 30))
        pusher.join(5)
        self.assertEqual(sum(1 for m in client.lines if m.get("type") == "pong"), 200)


class StreamSizeUnitTest(unittest.TestCase):
    def test_no_answer_without_samples_or_a_rate(self):
        answer = stream_size.StreamSize(0, hls_size.ROUGH, {}, None, 0)
        self.assertIsNone(answer.range_total(None, None, True))


if __name__ == "__main__":
    unittest.main()
