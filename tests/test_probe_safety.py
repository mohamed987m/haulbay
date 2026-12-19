"""real-site safety of the size probes.
The planning has no size probe (the HEAD-first sampler got
nothing on real sites); whatever a site answers to HEAD or a ranged GET,
the planning sends neither, never shows the declared rate, never waits
and never fails a job for it. The text below describes the old rule.

Planning may stop ONLY when BOTH the HEAD and the one-byte ranged GET of a
part are refused with 401, 403 or 410 (an expired link). Every other answer
- 404, 405, 5xx, a timeout, a dropped connection, a server that ignores
Range and sends the whole body, a missing length, a HEAD length that
differs from the GET - falls back to the rough estimate, never fails the
job, never delays Start beyond the sampling budget, and never downloads a
part's body. The real engine against a local server whose HEAD and ranged
GET answers are set per test; the downloads themselves (GET without Range)
always work."""

import http.server
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.context import App  # noqa: E402
from app.hls import size as hls_size  # noqa: E402
from app.hls.capture import Capture  # noqa: E402
from helpers import make_engine  # noqa: E402
from test_pipeline import wait_for  # noqa: E402

PARTS = 12
PART_BYTES = 4000
BANDWIDTH = 800_000          # the master's rate: the rough estimate
SECONDS = 2.0                # per part
ROUGH_TOTAL = int(PARTS * SECONDS * BANDWIDTH / 8)
BIG_BODY = 50 * 1024 * 1024  # what a server that ignores Range would send
# nothing is sampled at planning, so Start waits for the planning only
START_LIMIT = 1.5


class ProbeHandler(http.server.BaseHTTPRequestHandler):
    """`head` / `ranged`: an int status, "ok", "drop", "slow", "ignore"
    (ranged only: 200 with the whole, slowly sent body), "no-total" (206
    without a total), "missing" (HEAD 200 without Content-Length), or
    "wrong" (HEAD 200 with a length that is not the part's)."""
    protocol_version = "HTTP/1.1"
    head = "ok"
    ranged = "ok"
    probe_bytes = None      # [bytes sent to probes] per server
    downloads = None        # [paths of plain GETs of parts]

    def log_message(self, *a):
        pass

    def _playlists(self, path):
        if path == "/master.m3u8":
            body = ("#EXTM3U\n#EXT-X-VERSION:3\n"
                    f"#EXT-X-STREAM-INF:BANDWIDTH={BANDWIDTH},RESOLUTION=640x360\n"
                    "v.m3u8\n")
        elif path == "/v.m3u8":
            lines = ["#EXTM3U", "#EXT-X-VERSION:3", "#EXT-X-TARGETDURATION:2",
                     "#EXT-X-MEDIA-SEQUENCE:0", "#EXT-X-PLAYLIST-TYPE:VOD"]
            for i in range(PARTS):
                lines += [f"#EXTINF:{SECONDS:.1f},", f"p{i}.ts"]
            body = "\n".join(lines + ["#EXT-X-ENDLIST"]) + "\n"
        else:
            return None
        return body.encode()

    def _send(self, status, headers=(), body=b""):
        self.send_response(status)
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _misbehave(self, mode):
        if mode == "drop":
            self.close_connection = True
            self.connection.close()
            return True
        if mode == "slow":
            time.sleep(10)
            self._send(503, [("Content-Length", "0")])
            return True
        if isinstance(mode, int):
            self._send(mode, [("Content-Length", "0")])
            return True
        return False

    def do_HEAD(self):
        self.probes.append("HEAD")
        if self._misbehave(self.head):
            return
        length = {"missing": None, "wrong": PART_BYTES * 3}.get(self.head, PART_BYTES)
        self.send_response(200)
        if length is not None:
            self.send_header("Content-Length", str(length))
        self.end_headers()

    def do_GET(self):
        path = self.path.split("?")[0]
        body = self._playlists(path)
        if body is not None:
            return self._send(200, [("Content-Type", "application/vnd.apple.mpegurl"),
                                    ("Content-Length", str(len(body)))], body)
        if not self.headers.get("Range"):
            self.downloads.append(path)
            time.sleep(1.0)       # the planning's estimate is read before a part lands
            return self._send(200, [("Content-Length", str(PART_BYTES))], b"\0" * PART_BYTES)
        self.probes.append("ranged GET")
        if self._misbehave(self.ranged):
            return
        if self.ranged == "ignore":
            self.send_response(200)
            self.send_header("Content-Length", str(BIG_BODY))
            self.end_headers()
            chunk = b"\0" * 65536
            try:
                for _ in range(BIG_BODY // len(chunk)):
                    self.wfile.write(chunk)
                    self.probe_bytes[0] += len(chunk)
                    time.sleep(0.02)
            except OSError:
                pass
            return
        total = "*" if self.ranged == "no-total" else str(PART_BYTES)
        self._send(206, [("Content-Range", f"bytes 0-0/{total}"),
                         ("Content-Length", "1")], b"\0")


class ProbeCase(unittest.TestCase):
    def serve(self, head, ranged):
        handler = type("H", (ProbeHandler,), {"head": head, "ranged": ranged,
                                              "probe_bytes": [0], "downloads": [],
                                              "probes": []})
        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        httpd.daemon_threads = True
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        return handler, f"http://127.0.0.1:{httpd.server_address[1]}"

    def start(self, head, ranged):
        """Submit a download; return (job, seconds until it left planning, handler)."""
        handler, base = self.serve(head, ranged)
        work = tempfile.mkdtemp(prefix="sg-probe-")
        self.addCleanup(shutil.rmtree, work, True)
        engine, s = make_engine(self, work)
        self.addCleanup(engine.shutdown)
        job = App.__new__(App).create_job(
            stream_url=base + "/master.m3u8",
            capture=Capture(headers={"Referer": "https://page.example.invalid/x"},
                            origin_host="127.0.0.1"),
            mode="full", start=None, end=None, exact=False, quality="",
            title="Probe", filename_base="Probe", out_dir=s.output_dir,
            page_url="https://page.example.invalid/x", is_master=True)
        started = time.monotonic()
        engine.submit(job)
        self.assertTrue(wait_for(lambda: job.state not in ("queued", "preparing"), 30,
                                 step=0.01), job.state)
        took = time.monotonic() - started
        self.addCleanup(engine.cancel, job.id)
        return job, took, handler


class NoProbeAtPlanningTest(ProbeCase):
    """Every answer pattern of the old cases; the planning sends no HEAD
    and no ranged GET, so none of them can delay, fail or mis-size a job."""
    CASES = (
        ("404 both", 404, 404),
        ("timeouts", "slow", "slow"),
        ("Range ignored: 200 with the whole body", 405, "ignore"),
        ("HEAD length differs from the GET", "wrong", "ok"),
        ("only the HEAD refused", 403, 404),
        ("both refused", 403, 403),
    )

    def test_no_answer_pattern_reaches_the_planning(self):
        for label, head, ranged in self.CASES:
            with self.subTest(label):
                job, took, handler = self.start(head, ranged)
                self.assertEqual(job.state, "downloading", f"{label}: {job.error}")
                self.assertEqual(handler.probes, [], label)
                self.assertEqual(handler.probe_bytes[0], 0, label)
                self.assertNotEqual(job.size_estimate, ROUGH_TOTAL, label)
                self.assertNotEqual(job.size_quality, hls_size.ROUGH, label)
                self.assertLess(took, START_LIMIT, f"{label}: Start took {took:.1f} s")


if __name__ == "__main__":
    unittest.main()
