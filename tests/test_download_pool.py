"""The download engine must use a bounded worker pool (concurrency)
instead of spawning one thread per segment.

300 tiny segments are served with a small delay; the test samples the live
thread count while running and the server records the maximum number of
in-flight segment requests. Both must stay within concurrency + 2.
"""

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

from app.store import settings as cfg
from app.context import App
from app.hls.capture import Capture
from test_pipeline import GOOD_HEADERS, wait_for
from helpers import make_engine

SEGMENTS = 300
SEG_SECONDS = 0.1
SEG_DELAY = 0.02


class PoolHandler(http.server.BaseHTTPRequestHandler):
    site_dir = "."
    playlist_text = ""
    seg_bytes = b"\x00" * 512
    stats = None  # {"seg_inflight": int, "seg_max": int, "lock": ...}

    def log_message(self, *a):
        pass

    def _authorized(self) -> bool:
        return ("session=abc" in self.headers.get("Cookie", "")
                and "page.test" in self.headers.get("Referer", ""))

    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if not self._authorized():
            self._send(403, b"forbidden", "text/plain")
            return
        stats = self.stats
        if path.startswith("/seg"):
            stats["lock"].acquire()
            stats["seg_inflight"] += 1
            stats["seg_max"] = max(stats["seg_max"], stats["seg_inflight"])
            stats["lock"].release()
            time.sleep(SEG_DELAY)
            stats["lock"].acquire()
            stats["seg_inflight"] -= 1
            stats["lock"].release()
            self._send(200, self.seg_bytes, "video/mp4")
            return
        time.sleep(SEG_DELAY)
        if path == "/out.m3u8":
            self._send(200, self.playlist_text.encode(),
                       "application/vnd.apple.mpegurl")
            return
        self._send(200, self.seg_bytes, "video/mp4")


def make_playlist() -> str:
    lines = ["#EXTM3U", "#EXT-X-VERSION:7",
             "#EXT-X-TARGETDURATION:1", "#EXT-X-MEDIA-SEQUENCE:0",
             "#EXT-X-PLAYLIST-TYPE:VOD",
             '#EXT-X-MAP:URI="init.mp4"']
    for i in range(SEGMENTS):
        lines.append(f"#EXTINF:{SEG_SECONDS:.3f},")
        lines.append(f"seg{i:03d}.m4s")
    lines.append("#EXT-X-ENDLIST")
    return "\n".join(lines) + "\n"


class PoolTest(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-pool-")
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))
        self.stats = {"seg_inflight": 0, "seg_max": 0, "lock": threading.Lock()}
        handler = type("Bound", (PoolHandler,), {
            "playlist_text": make_playlist(),
            "seg_bytes": b"\x00" * 512,
            "stats": self.stats,
        })
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def tearDown(self):
        self.httpd.shutdown()

    def test_worker_pool_bounded_by_concurrency(self):
        concurrency = 2
        engine, _ = make_engine(self, self.work, cfg.Settings(
            output_dir=os.path.join(self.work, "out"), concurrency=concurrency))
        cap = Capture(headers=dict(GOOD_HEADERS), user_agent="FF",
                      captured_at=1, origin_host="127.0.0.1")
        job = App.__new__(App).create_job(
            stream_url=f"{self.base}/out.m3u8", capture=cap, mode="full",
            start=None, end=None, exact=False, quality="",
            title="Pool", filename_base="Pool",
            out_dir=os.path.join(self.work, "out"),
            page_url="https://page.test/watch/42", is_master=False)

        observed = {"max": 0, "names": []}
        stop = threading.Event()
        baseline_names = {t.name for t in threading.enumerate()}

        def watch():
            while not stop.is_set():
                live = []
                for t in threading.enumerate():
                    if t.name in baseline_names:
                        continue
                    if "process_request_thread" in t.name:
                        continue  # the test HTTP server's own threads
                    live.append(t.name)
                if len(live) > observed["max"]:
                    observed["max"] = len(live)
                    observed["names"] = list(live)
                time.sleep(0.005)

        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
        # the init segment must be fetched in the same pass; latch the
        # observation while downloading (assembly may clean the tmp dir later)
        seen = {"init": False, "total": 0}

        def done():
            if job.tmp_dir and os.path.isfile(os.path.join(job.tmp_dir, "init-v.seg")):
                seen["init"] = True
            if job.segments_total:
                seen["total"] = job.segments_total
            return (job.segments_total > 0
                    and job.segments_done >= job.segments_total)

        try:
            engine.submit(job)
            self.assertTrue(wait_for(done, 180, step=0.005),
                            f"download stalled at {job.segments_done}/{job.segments_total}")
        finally:
            stop.set()
            watcher.join(timeout=2)
        self.assertEqual(seen["total"], SEGMENTS)  # media segments
        self.assertTrue(seen["init"],
                        "the EXT-X-MAP init segment was not downloaded")
        self.assertLessEqual(
            observed["max"], concurrency + 2,
            f"{observed['max']} download threads were alive for a pool of "
            f"{concurrency}: {observed['names'][:10]}")
        self.assertLessEqual(
            self.stats["seg_max"], concurrency + 2,
            f"the server saw {self.stats['seg_max']} concurrent segment requests")


class StopsOnFirstErrorTest(unittest.TestCase):
    """Once a worker set _worker_error, the pool must stop taking new
    segments (at most concurrency + 1 in-flight requests, not all 300)."""

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-stoperr-")
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))
        self.hits = []
        self._lock = threading.Lock()
        state = {"hits": self.hits, "lock": self._lock}

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                with state["lock"]:
                    path = self.path.split("?")[0]
                    state["hits"].append(path)
                    segs = len([h for h in state["hits"] if h.startswith("/seg")])
                if path == "/out.m3u8":
                    body = self._playlist().encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if segs >= 2:   # the second segment onwards is refused
                    self.send_response(403)
                    self.end_headers()
                    self.wfile.write(b"forbidden")
                    return
                body = b"\x00" * 512
                self.send_response(200)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        Handler._playlist = self._playlist
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.shutdown)

    def _playlist(self):
        lines = ["#EXTM3U", "#EXT-X-VERSION:7", "#EXT-X-TARGETDURATION:1",
                 "#EXT-X-MEDIA-SEQUENCE:0", "#EXT-X-PLAYLIST-TYPE:VOD"]
        for i in range(300):
            lines.append("#EXTINF:1.000,")
            lines.append(f"seg{i:03d}.m4s")
        lines.append("#EXT-X-ENDLIST")
        return "\n".join(lines) + "\n"

    def test_requests_stop_after_the_first_error(self):
        engine, _ = make_engine(self, self.work, cfg.Settings(
            output_dir=os.path.join(self.work, "out"), concurrency=2))
        cap = Capture(headers=dict(GOOD_HEADERS), user_agent="FF",
                      captured_at=1, origin_host="127.0.0.1")
        job = App.__new__(App).create_job(
            stream_url=f"{self.base}/out.m3u8", capture=cap, mode="full",
            start=None, end=None, exact=False, quality="",
            title="Stop", filename_base="Stop",
            out_dir=os.path.join(self.work, "out"),
            page_url="https://page.test/watch/42", is_master=False)
        engine.submit(job)
        self.assertTrue(wait_for(lambda: job.state in ("failed", "done"), 120),
                        f"state={job.state}")
        self.assertEqual(job.state, "failed")
        seg_hits = [h for h in self.hits if h.startswith("/seg")]
        self.assertLessEqual(len(seg_hits), 3,
                             f"{len(seg_hits)} segment requests were made after "
                             f"the first one was refused")


if __name__ == "__main__":
    unittest.main()
