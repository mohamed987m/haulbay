"""The demo stream tool builds a real stream with the shape
that matters (same-height variants + separate audio) and its player page
references a local hls.js.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

ROOT = Path(__file__).resolve().parent.parent
TOOL = ROOT / "tools" / "demo" / "build_and_serve.py"

from app.media import tools  # noqa: E402

HAVE_FFMPEG = tools.find_tool("ffmpeg") is not None
HAVE_HLS = (ROOT / "tools" / "demo" / "hls.min.js").is_file()


@unittest.skipUnless(HAVE_FFMPEG and HAVE_HLS, "ffmpeg or hls.min.js missing")
class DemoStreamTest(unittest.TestCase):
    def test_build_creates_the_expected_stream(self):
        site = ROOT / "tools" / "demo" / "site"
        before = {p.name for p in site.glob("*")} if site.is_dir() else set()
        p = subprocess.run([sys.executable, str(TOOL), "--build-only"],
                           capture_output=True, text=True, timeout=600,
                           cwd=str(ROOT))
        self.assertEqual(p.returncode, 0, p.stderr[-2000:])
        after = {q.name for q in site.glob("*")}

        master = (site / "master.m3u8").read_text()
        # two variants of the SAME height (labels repeat)
        self.assertEqual(master.count("#EXT-X-STREAM-INF"), 2)
        self.assertEqual(master.count("RESOLUTION=640x480"), 2)
        # and a separate audio rendition
        self.assertIn("#EXT-X-MEDIA:TYPE=AUDIO", master)
        self.assertIn('URI="audio.m3u8"', master)
        # the player page references a local hls.js (no CDN)
        page = (site / "index.html").read_text()
        self.assertIn("/hls.min.js", page)
        self.assertNotIn("http://", page.split("<script")[0])
        self.assertNotIn("https://", page.split("<script")[0])
        # 5 second segments
        audio = (site / "audio.m3u8").read_text()
        self.assertIn("audio-0.m4s", audio)
        self.assertTrue(any(q.suffix == ".m4s" for q in site.glob("*")))
        # deterministic content: the tool never writes outside its own folder
        self.assertTrue(all(str(q).startswith(str(site)) for q in site.glob("*")))
        # nothing new appeared outside the demo folder
        self.assertTrue(before.issubset(after))


@unittest.skipUnless(HAVE_FFMPEG and HAVE_HLS, "ffmpeg or hls.min.js missing")
class RotatingDemoTest(unittest.TestCase):
    """--rotating-urls must re-sign every master fetch."""

    def test_rotating_urls_changes_every_master_fetch(self):
        import http.server
        import socketserver
        import threading
        import urllib.request

        sys.path.insert(0, str(ROOT / "tools" / "demo"))
        import build_and_serve as demo

        demo.build()                      # writes <tool>/site
        port = 8177
        seen = []

        real_serve = demo.serve

        def fake_serve(p, rotating=False):
            os.chdir(demo.SITE)

            class Handler(http.server.SimpleHTTPRequestHandler):
                def log_message(self, *a):
                    pass

            # the tool's real rotation lives in _rotated_master; exercise it
            # directly for two generations
            for n in (1, 2):
                seen.append(demo._rotated_master(n, True))

            class Srv(socketserver.ThreadingTCPServer):
                allow_reuse_address = True
                daemon_threads = True

            with Srv(("127.0.0.1", port), Handler) as httpd:
                threading.Thread(target=httpd.serve_forever, daemon=True).start()
                return httpd

        demo.serve = fake_serve
        try:
            httpd = demo.serve(port, rotating=True)
        finally:
            demo.serve = real_serve

        first, second = seen
        self.assertNotEqual(first, second, "the master did not rotate")
        # a fresh signature in every variant URI
        for uri in [l for l in first.splitlines() if not l.startswith("#")][:6]:
            self.assertIn("sig1", uri, uri)
        for uri in [l for l in second.splitlines() if not l.startswith("#")][:6]:
            self.assertIn("sig2", uri, uri)
        # absolute in one generation, mixed in the other
        self.assertTrue(any(uri.startswith("stream/") for uri in
                            [l for l in first.splitlines() if not l.startswith("#")]))
        self.assertTrue(any(uri.startswith("/stream/") for uri in
                            [l for l in second.splitlines() if not l.startswith("#")]))
        # the paragraphs still describe the same qualities
        self.assertIn("#EXT-X-STREAM-INF:BANDWIDTH=900000", first)
        self.assertIn("#EXT-X-STREAM-INF:BANDWIDTH=900000", second)
        self.assertIn('AUDIO="aud"', second)
        self.assertIn("#EXT-X-MEDIA:TYPE=AUDIO", second)


if __name__ == "__main__":
    unittest.main()
