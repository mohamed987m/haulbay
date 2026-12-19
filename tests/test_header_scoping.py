"""Cookie/Authorization are replayed only to the playlist's own host;
Referer, Origin and User-Agent go to every host (CDNs, key servers).

Covers Capture.replay() and every request site: playlist, variant, key fetch
and segment fetch.
"""

import http.server
import os
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.context import App, DetectedStream
from app.hls.capture import Capture
from app.hls.probe import probe
from test_pipeline import GOOD_HEADERS, HAVE_FFMPEG, make_site, wait_for
from helpers import make_engine
from fixtures.loopback import serve

PLAIN_HEADERS = {
    "Referer": "https://page.test/watch/42",
    "Origin": "https://page.test",
    "User-Agent": "Mozilla/5.0 (Firefox)",
    "Accept": "*/*",
    "Cookie": "session=abc; theme=dark",
    "Authorization": "Bearer xyz",
    "Host": "cdn.playlist.test",
    "Connection": "keep-alive",
    "Accept-Encoding": "gzip",
}


def capture_for(origin_host: str = "playlist.test") -> Capture:
    return Capture(headers=dict(PLAIN_HEADERS), user_agent="", captured_at=1.0,
                   origin_host=origin_host)


class ReplayRules(unittest.TestCase):
    def test_same_host_gets_everything(self):
        hdr = capture_for().replay("https://playlist.test/vod/index.m3u8?token=t")
        self.assertEqual(hdr["Cookie"], "session=abc; theme=dark")
        self.assertEqual(hdr["Authorization"], "Bearer xyz")
        for k in ("Referer", "Origin", "User-Agent", "Accept"):
            self.assertIn(k, hdr)

    def test_other_host_loses_only_credentials(self):
        hdr = capture_for().replay("https://cdn.media.test/seg00001.ts")
        self.assertNotIn("Cookie", hdr)
        self.assertNotIn("Authorization", hdr)
        # everything non-credential still travels (FR-002: no manual headers)
        self.assertEqual(hdr["Referer"], "https://page.test/watch/42")
        self.assertEqual(hdr["Origin"], "https://page.test")
        self.assertEqual(hdr["User-Agent"], "Mozilla/5.0 (Firefox)")
        self.assertEqual(hdr["Accept"], "*/*")

    def test_case_insensitive_header_match(self):
        cap = Capture(headers={"cOOkie": "a=1"}, user_agent="", captured_at=0,
                      origin_host="a.test")
        self.assertIn("cOOkie", cap.replay("https://a.test/master.m3u8"))
        self.assertNotIn("cOOkie", cap.replay("https://b.test/seg.ts"))

    def test_hop_headers_still_dropped_everywhere(self):
        for url in ("https://playlist.test/x.m3u8", "https://other.test/seg.ts"):
            hdr = capture_for().replay(url)
            for hop in ("Host", "Connection", "Accept-Encoding"):
                self.assertNotIn(hop, hdr)

    def test_no_target_url_means_no_scoping(self):
        self.assertIn("Cookie", capture_for().replay(None))

    def test_unknown_origin_host_keeps_legacy_behaviour(self):
        hdr = Capture(headers=dict(PLAIN_HEADERS), user_agent="").replay(
            "https://anywhere.test/seg.ts")
        self.assertIn("Cookie", hdr)

    def test_user_agent_fallback_sent_to_every_host(self):
        cap = Capture(headers={"Referer": "https://page.test/x"},
                      user_agent="FallbackUA/1.0", origin_host="page.test")
        self.assertEqual(cap.replay("https://other.test/seg.ts")["User-Agent"],
                         "FallbackUA/1.0")

    def test_empty_header_values_are_dropped(self):
        cap = Capture(headers={"Cookie": "", "Referer": "https://page.test/x"},
                      user_agent="", origin_host="page.test")
        self.assertNotIn("Cookie", cap.replay("https://page.test/x"))


class CaptureOrigin(unittest.TestCase):
    def test_capture_from_detected_sets_origin_host(self):
        app = App.__new__(App)
        stream = DetectedStream(
            playlist_url="https://cdn.stream.test/video/master.m3u8",
            capture={"headers": {"Cookie": "a=1"}, "userAgent": "UA", "capturedAt": 5.0})
        cap = app.capture_from(stream)
        self.assertEqual(cap.origin_host, "cdn.stream.test")
        self.assertIn("Cookie", cap.replay("https://cdn.stream.test/video/720p.m3u8"))
        self.assertNotIn("Cookie", cap.replay("https://keys.other.test/key.bin"))


class ProbeReplayScoping(unittest.TestCase):
    """Variant playlists live on other hosts - cookies must not follow."""

    def test_variant_on_other_host_loses_cookie(self):
        from app.hls import fetch

        seen = []

        master = ("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=900000,RESOLUTION=640x360\n"
                  "v.m3u8\n#EXT-X-STREAM-INF:BANDWIDTH=2000000,RESOLUTION=1280x720\n"
                  "https://cdn.other.test/v-hd.m3u8\n")
        media = ("#EXTM3U\n#EXT-X-TARGETDURATION:10\n#EXTINF:10.0,\na.ts\n"
                 "#EXTINF:10.0,\nb.ts\n#EXT-X-ENDLIST\n")

        def fake_fetch(url, headers, timeout=15.0):
            seen.append((url, headers))
            return master if "master" in url else media

        orig = fetch.fetch_playlist
        fetch.fetch_playlist = fake_fetch
        try:
            res = probe("https://playlist.test/master.m3u8", capture_for())
        finally:
            fetch.fetch_playlist = orig
        self.assertTrue(res.ok, res.error)
        urls = [u for u, _ in seen]
        self.assertIn("https://cdn.other.test/v-hd.m3u8", urls)
        for url, headers in seen:
            if "other.test" in url:
                self.assertNotIn("Cookie", headers)
                self.assertEqual(headers["Referer"], PLAIN_HEADERS["Referer"])
            else:
                self.assertIn("Cookie", headers)


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class EngineReplayScoping(unittest.TestCase):
    """End-to-end: the playlist is served from 127.0.0.1 but its segments
    point at another hostname (localhost); the engine must strip credentials
    there while still working (the test server serves segments to anyone)."""

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-scope-")
        self.site, _ = make_site(self.work, seconds=12)
        self.seen: list[dict] = []
        self._lock = threading.Lock()
        handler = type("ScopeHandler", (self._Handler,),
                       {"site_dir": self.site, "seen": self.seen, "lock": self._lock})
        self.httpd = serve(handler)     # 127.0.0.1 and ::1: self.other is "localhost"
        self.port = self.httpd.port
        self.base = f"http://127.0.0.1:{self.port}"
        self.other = f"http://localhost:{self.port}"

    def tearDown(self):
        self.httpd.stop()

    class _Handler(http.server.BaseHTTPRequestHandler):
        site_dir = "."
        seen = None
        lock = None

        def log_message(self, *a):
            pass

        def _record(self):
            if self.seen is not None:
                with self.lock:
                    self.seen.append({
                        "path": self.path.split("?")[0],
                        "headers": {k.lower(): v for k, v in self.headers.items()},
                    })

        def _authorized(self):
            h = {k.lower() for k in self.headers.keys()}
            return ("referer" in h and "cookie" in self.headers
                    and "session=abc" in self.headers.get("Cookie", ""))

        def do_GET(self):
            self._record()
            path = self.path.split("?")[0]
            if path.startswith("/cross/out.m3u8"):
                if not self._authorized():
                    self.send_response(403)
                    self.end_headers()
                    self.wfile.write(b"no session")
                    return
                with open(os.path.join(self.site_dir, "out.m3u8")) as f:
                    text = f.read()
                # point every segment at the *other* host name
                text = text.replace("seg", f"{self.other_base()}/seg")
                body = text.encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            name = path.lstrip("/")
            full = os.path.join(self.site_dir, os.path.basename(name))
            if os.path.isfile(full):
                with open(full, "rb") as f:
                    body = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def other_base(self):
            return f"http://localhost:{self.server.server_address[1]}"

    def test_segments_do_not_receive_cookies(self):
        work = tempfile.mkdtemp(dir=self.work, prefix="run-")
        engine, _ = make_engine(self, work)
        cap = Capture(headers=dict(GOOD_HEADERS), user_agent="Mozilla/5.0 Firefox",
                      captured_at=time.time(), origin_host="127.0.0.1")
        job = App.__new__(App).create_job(
            stream_url=f"{self.base}/cross/out.m3u8", capture=cap, mode="full",
            start=None, end=None, exact=False, quality="",
            title="Scoped", filename_base="Scoped",
            out_dir=os.path.join(work, "out"), page_url="https://page.test/watch/42",
            is_master=False)
        engine.submit(job)
        self.assertTrue(wait_for(lambda: job.state in ("done", "failed"), 240),
                        f"state={job.state} err={job.error}")
        self.assertEqual(job.state, "done", job.error)

        playlist_hits = [h for h in self.seen if h["path"] == "/cross/out.m3u8"]
        self.assertTrue(playlist_hits, "playlist was never requested")
        self.assertIn("cookie", playlist_hits[0]["headers"],
                      "the playlist's own host must get the session cookie")

        seg_hits = [h for h in self.seen if h["path"].startswith("/seg")]
        self.assertTrue(seg_hits, "no segment requests were recorded")
        for hit in seg_hits:
            self.assertNotIn("cookie", hit["headers"],
                             f"segment {hit['path']} received a cookie")
            self.assertNotIn("authorization", hit["headers"])
            self.assertIn("referer", hit["headers"],
                          f"segment {hit['path']} lost its Referer")
            self.assertIn("user-agent", hit["headers"])

        # the init segment stays on the playlist's host, so it keeps its cookie
        init_hits = [h for h in self.seen if h["path"].endswith("/init.mp4")]
        self.assertTrue(init_hits, "init segment was not requested")
        self.assertIn("cookie", init_hits[0]["headers"])


class RedirectScoping(unittest.TestCase):
    """A 302 to another host must not carry Cookie/Authorization
    - requests drops them on redirect hops (Cookie is popped, Authorization
    is rebuilt); only Referer-style headers travel. Pinned here so a library
    change can never silently leak the session to a CDN."""

    def test_redirect_to_another_host_carries_no_credentials(self):
        import requests

        seen = {}

        class B(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                seen.update({k.lower(): v for k, v in self.headers.items()})
                body = b"data"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        class A(http.server.BaseHTTPRequestHandler):
            target = ""

            def log_message(self, *a):
                pass

            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", A.target)
                self.end_headers()

        hb = serve(B)                   # reached as "localhost": ::1 too
        self.addCleanup(hb.stop)
        A.target = f"http://localhost:{hb.port}/seg"
        ha = http.server.ThreadingHTTPServer(("127.0.0.1", 0), A)
        threading.Thread(target=ha.serve_forever, daemon=True).start()
        self.addCleanup(ha.shutdown)
        cap = Capture(headers={"Cookie": "session=abc",
                               "Authorization": "Bearer abc",
                               "Referer": "https://page.test/watch"},
                      user_agent="FF", origin_host="127.0.0.1")
        r = requests.get(f"http://127.0.0.1:{ha.server_address[1]}/x",
                         headers=cap.replay(f"http://127.0.0.1:{ha.server_address[1]}/x"),
                         timeout=30)
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("cookie", seen, "the redirect carried the Cookie")
        self.assertNotIn("authorization", seen,
                         "the redirect carried Authorization")
        self.assertIn("referer", seen, "the redirect lost the Referer")


if __name__ == "__main__":
    unittest.main()
