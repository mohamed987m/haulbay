"""A part whose body is cut off, or that stops sending,
is tried again like any other network failure; it no longer ends the
whole try with "Unexpected problem: ProtocolError".

The raw read of a part (urllib3 read1) raises urllib3's own
errors, which are not `requests` errors, so the part loop never retried them.
"""

import http.server
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest

import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import make_engine  # noqa: E402
from app.context import App  # noqa: E402
from app.hls import segments  # noqa: E402
from test_pipeline import (HAVE_FFMPEG, SiteHandler, ffprobe_duration,  # noqa: E402
                           fresh_capture, make_site, wait_for)

BODY = b"\x47" * 188 * 400


class Broken(http.server.BaseHTTPRequestHandler):
    """/cut.ts sends half its announced body then closes; /stall.ts sends
    a little and then goes quiet."""
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "video/mp2t")
        self.send_header("Content-Length", str(len(BODY)))
        self.end_headers()
        if self.path.startswith("/cut"):
            self.wfile.write(BODY[: len(BODY) // 2])
            self.wfile.flush()
            self.connection.shutdown(socket.SHUT_RDWR)
            self.close_connection = True
            return
        self.wfile.write(BODY[:188])
        self.wfile.flush()
        time.sleep(3)


def _serve(handler):
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}"


class BrokenBodyTest(unittest.TestCase):
    def setUp(self):
        self.httpd, self.base = _serve(Broken)
        self.addCleanup(self.httpd.shutdown)
        self.work = tempfile.mkdtemp(prefix="sg-cut-")
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))

    def test_a_cut_body_is_a_requests_error(self):
        with self.assertRaises(requests.RequestException):
            segments.download_segment(self.base + "/cut.ts", {},
                                      os.path.join(self.work, "a.seg"))

    def test_a_stalled_body_is_a_requests_error(self):
        with self.assertRaises(requests.RequestException):
            segments.download_segment(self.base + "/stall.ts", {},
                                      os.path.join(self.work, "b.seg"), timeout=(2, 0.5))


class CutOnce(SiteHandler):
    """The real test site, but the first answer for each of the first two
    parts is cut off half way."""
    cut = set()
    lock = threading.Lock()

    def _send(self, code, body=b"", ctype="video/mp2t"):
        name = self.path.split("?")[0]
        if code == 200 and name.endswith(".m4s"):
            with self.lock:
                first = name not in self.cut and len(self.cut) < 2
                if first:
                    self.cut.add(name)
            if first:
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body[: len(body) // 2])
                self.wfile.flush()
                self.connection.shutdown(socket.SHUT_RDWR)
                self.close_connection = True
                return
        super()._send(code, body, ctype)


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class EngineRetriesACutPartTest(unittest.TestCase):
    def test_the_download_finishes(self):
        work = tempfile.mkdtemp(prefix="sg-cut-engine-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        site, dur = make_site(work, seconds=12)
        handler = type("H", (CutOnce,), {"site_dir": site, "cut": set()})
        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        httpd.daemon_threads = True
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.shutdown)
        engine, _s = make_engine(self, work)
        job = App.__new__(App).create_job(
            stream_url=f"http://127.0.0.1:{httpd.server_address[1]}/out.m3u8",
            capture=fresh_capture(), mode="full", start=None, end=None, exact=False,
            quality="", title="Cut", filename_base="Cut",
            out_dir=os.path.join(work, "out"), page_url="https://page.test/watch/42",
            is_master=False)
        engine.submit(job)
        self.assertTrue(wait_for(lambda: job.state in ("done", "failed"), timeout=120))
        self.assertEqual(handler.cut and len(handler.cut), 2)
        self.assertEqual(job.state, "done", job.error)
        self.assertGreater(ffprobe_duration(job.path), dur - 1.5)


if __name__ == "__main__":
    unittest.main()
