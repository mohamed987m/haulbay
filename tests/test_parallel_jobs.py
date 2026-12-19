"""Several downloads at once: every
download gets its own `concurrency` connections; one download never shares
them with another.

A localhost site serves one fake HLS stream per prefix (/a/, /b/, /c/) and
records, per prefix, the most segment requests in flight at once.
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

SEGMENTS = 40
SEG_DELAY = 0.05


class CountingHandler(http.server.BaseHTTPRequestHandler):
    stats = None       # {"lock", "inflight": {prefix: n}, "peak": {prefix: n}, "total_peak"}

    def log_message(self, *a):
        pass

    def _send(self, body, ctype):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        prefix = path.strip("/").split("/")[0]
        if path.endswith(".m3u8"):
            self._send(playlist().encode(), "application/vnd.apple.mpegurl")
            return
        st = self.stats
        with st["lock"]:
            st["inflight"][prefix] = st["inflight"].get(prefix, 0) + 1
            st["peak"][prefix] = max(st["peak"].get(prefix, 0), st["inflight"][prefix])
            st["total_peak"] = max(st["total_peak"], sum(st["inflight"].values()))
        try:
            time.sleep(SEG_DELAY)
        finally:
            with st["lock"]:
                st["inflight"][prefix] -= 1
        self._send(b"\x00" * 512, "video/mp4")


def playlist() -> str:
    lines = ["#EXTM3U", "#EXT-X-VERSION:7", "#EXT-X-TARGETDURATION:1",
             "#EXT-X-MEDIA-SEQUENCE:0", "#EXT-X-PLAYLIST-TYPE:VOD",
             '#EXT-X-MAP:URI="init.mp4"']
    for i in range(SEGMENTS):
        lines += ["#EXTINF:0.100,", f"seg{i:03d}.m4s"]
    return "\n".join(lines + ["#EXT-X-ENDLIST"]) + "\n"


class ParallelVideosTest(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="hb-par-")
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))
        self.stats = {"lock": threading.Lock(), "inflight": {}, "peak": {},
                      "total_peak": 0}
        handler = type("Bound", (CountingHandler,), {"stats": self.stats})
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def _job(self, prefix: str):
        cap = Capture(headers=dict(GOOD_HEADERS), user_agent="FF",
                      captured_at=1, origin_host="127.0.0.1")
        return App.__new__(App).create_job(
            stream_url=f"{self.base}/{prefix}/out.m3u8", capture=cap, mode="full",
            start=None, end=None, exact=False, quality="",
            title=f"Par {prefix}", filename_base=f"Par {prefix}",
            out_dir=os.path.join(self.work, "out"),
            page_url="https://page.test/watch/42", is_master=False)

    def _run(self, prefixes, concurrency=2):
        engine, _ = make_engine(self, self.work, cfg.Settings(
            output_dir=os.path.join(self.work, "out"), concurrency=concurrency))
        jobs = [self._job(p) for p in prefixes]
        for job in jobs:
            engine.submit(job)
        done = lambda: all(j.segments_total and j.segments_done >= j.segments_total
                           for j in jobs)
        self.assertTrue(wait_for(done, 120, step=0.01), "a download stalled")
        return dict(self.stats["peak"]), self.stats["total_peak"]

    def test_two_videos_each_get_their_own_connections(self):
        peak, total = self._run(["a", "b"])
        print(f"\n  2 videos, concurrency 2: per job {peak}, total {total}")
        # each download has 2 of its own (before: 2 shared by all)
        self.assertGreater(total, 2, peak)
        self.assertTrue(all(n <= 2 for n in peak.values()), peak)

    def test_three_videos_each_get_their_own_connections(self):
        peak, total = self._run(["a", "b", "c"])
        print(f"\n  3 videos, concurrency 2: per job {peak}, total {total}")
        self.assertGreater(total, 2, peak)
        self.assertTrue(all(n <= 2 for n in peak.values()), peak)

    def test_a_new_setting_applies_to_the_next_download(self):
        engine, _ = make_engine(self, self.work, cfg.Settings(
            output_dir=os.path.join(self.work, "out"), concurrency=2))
        engine.set_concurrency(4)
        job = self._job("d")
        engine.submit(job)
        self.assertTrue(wait_for(lambda: job.segments_total
                                 and job.segments_done >= job.segments_total, 120, step=0.01))
        self.assertGreater(self.stats["peak"]["d"], 2, self.stats["peak"])


if __name__ == "__main__":
    unittest.main()
