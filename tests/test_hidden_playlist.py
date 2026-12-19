"""Hidden playlists, on invented hosts.

- the app reads a playlist's first bytes and stops when they are not
  "#EXTM3U"; no playlist is read past its size cap; a byte-order mark is fine;
- `stream.detected` entries may be marked `candidate` (a bool only);
- the Download window hides a candidate that is not a playlist and keeps the
  one that is;
- the user's case downloads: a playlist at an extensionless path served as
  octet-stream, parts named NNNN.html served as octet-stream, a 16-byte
  AES-128 key from another host (no cookie sent there)."""

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from helpers import make_engine, sandbox_paths, sandboxed_xdg  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.context import App  # noqa: E402
from app.hls import fetch  # noqa: E402
from app.hls.capture import Capture  # noqa: E402
from app.hls.playlist import HlsError  # noqa: E402
from app.ipc import protocol  # noqa: E402
from app.media import contents, tools  # noqa: E402
from fixtures.file_site import FileSite  # noqa: E402

KEY = bytes.fromhex("00112233445566778899aabbccddeeff")


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


def wait_for(cond, timeout=60.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


class Case(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])
        cls.site = FileSite({"blob.bin": 4 * 1024 * 1024}).start()
        cls.work = tempfile.mkdtemp(prefix="hb-hidden-")
        if not tools.find_tool("ffmpeg"):
            raise unittest.SkipTest("ffmpeg not found")
        src = os.path.join(cls.work, "src")
        os.makedirs(src)
        keyinfo = os.path.join(src, "key.info")
        with open(os.path.join(src, "k.bin"), "wb") as f:
            f.write(KEY)
        # the key line of the playlist points at the OTHER host (origin b)
        with open(keyinfo, "w") as f:
            f.write(f"{cls.site.url('/f/k.key', origin='b')}\n{os.path.join(src, 'k.bin')}\n")
        subprocess.run([tools.find_tool("ffmpeg"), "-v", "error", "-y", "-f", "lavfi", "-i",
                        "testsrc=size=160x90:rate=25:duration=6", "-c:v", "libx264", "-preset",
                        "ultrafast", "-g", "50", "-hls_time", "2", "-hls_list_size", "0",
                        "-hls_key_info_file", keyinfo,
                        "-hls_segment_filename", os.path.join(src, "%04d.html"),
                        os.path.join(src, "index.m3u8")], check=True)
        cls.site.put("hls", Path(src, "index.m3u8").read_bytes())    # no extension
        cls.site.put("k.key", KEY)
        for part in sorted(Path(src).glob("*.html")):
            cls.site.put(part.name, part.read_bytes())
        cls.site.put("data.json", b'{"not": "a playlist"}' * 50)

    @classmethod
    def tearDownClass(cls):
        cls.site.stop()
        shutil.rmtree(cls.work, ignore_errors=True)


class FirstBytesTest(Case):
    def test_a_body_that_is_not_a_playlist_is_refused(self):
        with self.assertRaises(fetch.ExpiredError):
            fetch.fetch_playlist(self.site.url("/f/blob.bin"), {})

    def test_the_hidden_playlist_is_read(self):
        text = fetch.fetch_playlist(self.site.url("/f/hls"), {})
        self.assertTrue(text.startswith("#EXTM3U"))
        self.assertIn("0000.html", text)

    def test_a_byte_order_mark_is_fine_and_the_size_is_capped(self):
        self.site.put("bom", b"\xef\xbb\xbf#EXTM3U\n#EXT-X-ENDLIST\n")
        self.assertTrue(fetch.fetch_playlist(self.site.url("/f/bom"), {}).startswith("#EXTM3U"))
        self.site.put("long", b"#EXTM3U\n" + b"#EXTINF:1,\nx.ts\n" * 400)
        with mock.patch.object(fetch, "MAX_PLAYLIST_BYTES", 1000):
            with self.assertRaises(HlsError):
                fetch.fetch_playlist(self.site.url("/f/long"), {})


class ProtocolTest(unittest.TestCase):
    def test_candidate_is_a_bool_and_reaches_the_request(self):
        msg = {"v": 2, "type": "stream.detected", "tabId": 1,
               "streams": [{"playlistUrl": "https://media.example.invalid/hls/", "candidate": True}]}
        self.assertEqual(protocol.check(msg), "stream.detected")
        self.assertTrue(App.parse_detect(msg).streams[0].candidate)
        msg["streams"][0]["candidate"] = "yes"
        with self.assertRaises(protocol.ProtocolError):
            protocol.check(msg)


class DialogAndDownloadTest(Case):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="hb-hidden-run-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        sandbox_paths(self, cache=self.tmp, db=Path(self.tmp) / "h.db",
                      settings=Path(self.tmp) / "s.json")
        self.site.requests.clear()

    def capture(self):
        return Capture(headers={"Cookie": "session=invented", "Referer": "http://127.0.0.1/"},
                       user_agent="test-agent", origin_host="127.0.0.1")

    def test_the_window_keeps_only_the_candidate_that_is_a_playlist(self):
        from app.ui.dialogs import DownloadDialog
        app = App()
        self.addCleanup(app.history.close)
        hidden, other = self.site.url("/f/hls"), self.site.url("/f/data.json")
        dlg = DownloadDialog(app, "An invented page", [(other, self.capture()), (hidden, self.capture())],
                             None, candidates={hidden, other})
        self.addCleanup(dlg.deleteLater)
        self.assertTrue(wait_for(lambda: (self.qt.processEvents(), dlg.probe_finished())[1], 60))
        for _ in range(5):
            self.qt.processEvents()
        self.assertEqual(dlg.stream_combo.count(), 1)
        dlg.accept_with_current()
        self.assertEqual(dlg.result_data["stream_url"], hidden)

    def test_the_users_case_downloads(self):
        engine, _s = make_engine(self, self.tmp)
        job = App.__new__(App).create_job(
            stream_url=self.site.url("/f/hls"), capture=self.capture(), mode="full", start=None,
            end=None, exact=False, quality="", title="Hidden", filename_base="Hidden",
            out_dir=os.path.join(self.tmp, "out"), page_url="", is_master=False)
        engine.submit(job)
        self.assertTrue(wait_for(lambda: job.state in ("done", "failed"), 120), job.state)
        self.assertEqual(job.state, "done", job.error)
        self.assertTrue(contents.has_video(job.path))
        key = [r for r in self.site.requests if r.path.endswith("/k.key")]
        self.assertTrue(key and all(r.origin == "b" and not r.has_cookie for r in key),
                        "the key came from the other host, without the cookie")
        self.assertTrue(any(r.path.endswith(".html") and r.status == 200 for r in self.site.requests))


if __name__ == "__main__":
    unittest.main()
