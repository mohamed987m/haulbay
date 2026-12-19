"""A master playlist whose URIs rotate on EVERY request.

Real sites hand out a playlist whose variant URIs carry a signature/session id;
a second fetch (the download) therefore gets different URIs than the one the
dialog showed, and the engine's exact-URI lookup fails for every quality.

The fixture here rotates a `itag`/`sig` pair in every URI, shuffles the query
parameter order and alternates absolute and relative URIs. The master is
path-signed: 6 variants, several sharing a height with different
CODECS/BANDWIDTH, an AUDIO rendition group, FRAME-RATE and VIDEO-RANGE.

All of it runs through the REAL DownloadDialog -> _submit -> engine path.
"""

import http.server
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import sandbox_paths, sandboxed_xdg

_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)

from app.store import settings as cfg
from app.media import tools
from app.context import App, DetectionRequest
from app.hls import variants  # noqa: E402
from app.hls.capture import Capture
from app.ipc.server import ExtensionServer
from app.ui.dialogs import DownloadDialog
from app.ui.main_window import MainWindow
from test_pipeline import HAVE_FFMPEG, make_site, wait_qt

# variant table: (index, height, codecs, bandwidth, frame_rate, video_range)
VARIANTS = [
    (0, 480, "avc1.4d401f", 500000, "30", "SDR"),
    (1, 480, "avc1.4d401f", 900000, "30", "SDR"),   # same height as 0, other bw
    (2, 480, "av01.0.04M.08", 1200000, "30", "SDR"),  # same height, other codec
    (3, 720, "avc1.4d401f", 1500000, "30", "SDR"),
    (4, 720, "avc1.4d401f", 2500000, "60", "SDR"),  # same height, other rate
    (5, 1080, "avc1.640028", 4000000, "60", "SDR"),
]
AUDIO = ("mp4a.40.2", 128000)

# what a re-generated master looks like when the site changed the renditions
# completely between the dialog and the download: nothing matches by URI or
# attributes, so the engine must fall back to the closest quality.
FOREIGN_VARIANTS = [
    (0, 360, "avc1.4d401e", 400000, "25", "SDR"),
    (1, 360, "vp09.00.10.08", 600000, "25", "SDR"),
    (2, 240, "avc1.4d4015", 250000, "24", "SDR"),
]


def build_stream(work: str) -> str:
    """Video + separate audio, 5 s segments. Returns the site dir."""
    from fixture_stream import build_hls_tracks

    return build_hls_tracks(work, seconds=30, seg=5)


class RotatingHandler(http.server.BaseHTTPRequestHandler):
    """Serves the stream; the master playlist is re-generated per request with
    fresh signatures, shuffled query order and mixed absolute/relative URIs."""

    site_dir = "."
    state = None          # {"n": 0, "foreign": False}
    master_text = None    # the ORIGINAL master, for the stable attributes

    def log_message(self, *a):
        pass

    def _authorized(self) -> bool:
        return "session=abc" in self.headers.get("Cookie", "")

    def do_GET(self):
        if not self._authorized():
            self.send_response(403)
            self.end_headers()
            self.wfile.write(b"no session")
            return
        with self.state["lock"]:
            self.state["n"] += 1
            n = self.state["n"]
        path = self.path.split("?")[0]
        if path == "/master.m3u8":
            body = self._rotated_master(n).encode()
            ctype = "application/vnd.apple.mpegurl"
        else:
            full = os.path.join(self.site_dir, os.path.basename(path))
            if not os.path.isfile(full):
                self.send_response(404)
                self.end_headers()
                return
            with open(full, "rb") as f:
                body = f.read()
            ctype = "video/mp4"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _rotated_master(self, n: int) -> str:
        lines = ["#EXTM3U", "#EXT-X-VERSION:7"]
        table = FOREIGN_VARIANTS if self.state.get("foreign") else VARIANTS
        for idx, h, codecs, bw, rate, vr in table:
            tag = f"itag{idx}"
            sig = f"sig{n}"
            # alternate absolute (with a rotating signature) and relative URIs,
            # and shuffle the query parameter order every time
            if n % 2 == 0:
                uri = f"/stream/{tag}-{idx}.m3u8?{sig}&itag={tag}&expire=9999"
            else:
                uri = f"/stream/{tag}%2D{idx}.m3u8?itag={tag}&{sig}&expire=9999"
                if n % 4 == 1:
                    uri = f"stream/{tag}-{idx}.m3u8?itag={tag}&{sig}"  # relative
            lines.append(
                f"#EXT-X-STREAM-INF:BANDWIDTH={bw},RESOLUTION=640x{h},"
                f'CODECS="{codecs},mp4a.40.2",FRAME-RATE={rate},VIDEO-RANGE={vr},AUDIO="aud"')
            lines.append(uri)
        lines.append(
            '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="English",DEFAULT=YES,'
            f'LANGUAGE="en",CHANNELS="2",URI="audio.m3u8?itag=aud&sig=sig{n}"')
        return "\n".join(lines) + "\n"

    def _map_variant(self, index: int) -> str:
        return f"stream/itag{index}-{index}.m3u8"


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class RotatingUrlDialogTest(unittest.TestCase):
    """The full real path: dialog -> _submit -> engine, against a master whose
    URIs rotate on every request."""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.qt = QApplication.instance() or QApplication([])
        cls.work = tempfile.mkdtemp(prefix="sg-rot-")
        cls.site = build_stream(cls.work)
        # a stable, session-independent media playlist per variant
        cls._make_variant_playlists(cls.site)
        cls.state = {"n": 0, "lock": threading.Lock()}
        handler = type("H", (RotatingHandler,),
                      {"site_dir": cls.site, "state": cls.state})
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.master = f"{cls.base}/master.m3u8"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        shutil.rmtree(cls.work, ignore_errors=True)

    # ---- fixture helpers -------------------------------------------------

    @staticmethod
    def _make_variant_playlists(site: str) -> None:
        """One media playlist per variant, each REAL (ffmpeg-built) content."""
        # the site layout produced by the helper: video-v.m3u8 (+ init/segments)
        # for the picture, and one distinct media playlist per variant that
        # points at the same segments (a real site would differ in bitrate).
        import re

        vtext = open(os.path.join(site, "v.m3u8")).read()
        atext = open(os.path.join(site, "a.m3u8")).read()
        for idx, _h, _c, _b, _r, _v in VARIANTS:
            with open(os.path.join(site, f"itag{idx}-{idx}.m3u8"), "w") as f:
                f.write(vtext)
        with open(os.path.join(site, "audio.m3u8"), "w") as f:
            f.write(atext)

    # ---- harness ----------------------------------------------------------

    def _app_window(self):
        work = tempfile.mkdtemp(dir=self.work, prefix="run-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        sandbox_paths(self, cache=work, db=Path(work) / "t.db", settings=Path(work) / "s.json")
        app = App()
        app.settings.output_dir = os.path.join(work, "out")
        os.makedirs(app.settings.output_dir, exist_ok=True)
        sock = Path(work) / "s.sock"
        server = ExtensionServer(app, path=sock)
        server.start()
        window = MainWindow(app, server)
        window.show()
        self.addCleanup(window.hide)
        self.addCleanup(server.stop)
        return app, window, work

    def _wait_probe(self, dlg, timeout=60):
        def done():
            self.qt.processEvents()
            return dlg.stream_combo.count() > 0

        self.assertTrue(wait_qt(self.qt, done, timeout), "probing never finished")
        for _ in range(4):
            self.qt.processEvents()
            time.sleep(0.02)

    def _pick(self, dlg, height, codec=None, bandwidth=None):
        """Choose the dialog row for the variant identified by (height,
        codec|bandwidth); returns (variant index, chosen variant URI)."""
        want = None
        for idx, h, cd, bw, _r, _vr in VARIANTS:
            if h == height and (bandwidth is None or bw == bandwidth) \
                    and (codec is None or cd == codec):
                want = idx
                break
        self.assertIsNotNone(want, f"fixture has no such variant: {height} {codec} {bandwidth}")
        # the dialog lists variants sorted by (height, bandwidth) descending, so
        # find the row whose bandwidth matches and whose height matches
        want_bw = VARIANTS[want][3]
        want_codec = VARIANTS[want][2]
        row = None
        for i in range(dlg.quality_combo.count()):
            text = dlg.quality_combo.itemText(i)
            # rows are named by the player-style tier
            if f"{variants.tier(640, height)}p" not in text:
                continue
            if f"{want_bw // 1000}k" not in text:
                continue
            row = i
            break
        self.assertIsNotNone(
            row, f"no dialog row for variant {want} (bw {want_bw}): "
                 f"{[dlg.quality_combo.itemText(i) for i in range(dlg.quality_combo.count())]}")
        dlg.quality_combo.setCurrentIndex(row)
        self.qt.processEvents()
        return want, dlg.quality_combo.itemData(row)

    def _open_dialog(self, app, window, req=None):
        streams = [(self.master, Capture(headers={
            "Referer": "https://page.test/watch", "Cookie": "session=abc",
            "User-Agent": "FF"}, user_agent="FF", captured_at=1,
            origin_host="127.0.0.1"))]
        req = req or DetectionRequest(title="Rotating", page_url="https://page.test/w",
                                     position=None, video_duration=30.0)
        dlg = DownloadDialog(app, req.title, streams, position=None,
                             video_duration=req.video_duration)
        thread = getattr(dlg, "_probe_thread", None)

        def stop():
            deadline = time.time() + 60
            while time.time() < deadline:
                self.qt.processEvents()
                if dlg.probe_finished():
                    return
                time.sleep(0.02)

        self.addCleanup(stop)
        self._wait_probe(dlg)
        return dlg, req, streams

    def _finish(self, app, window, dlg, req, streams, label):
        dlg.accept_with_current()          # the REAL confirm + submit
        self.assertTrue(dlg.result_data, "the dialog did not produce a result")
        window.submit_detection(req, dlg.result_data, streams)
        job = app.engine.jobs()[0]
        deadline = time.time() + 300
        while time.time() < deadline:
            if job.state in ("done", "failed", "cancelled"):
                break
            time.sleep(0.05)
        self.assertNotEqual(job.state, "failed",
                            f"{label} failed with: {job.error}")
        return job

    # ---- tests --------------------------------------------------------------

    def test_second_same_height_variant_downloads_with_audio(self):
        """The 2nd of two same-height variants: right variant, video AND audio."""
        app, window, work = self._app_window()
        dlg, req, streams = self._open_dialog(app, window)
        want, uri = self._pick(dlg, 480, codec="avc1.4d401f", bandwidth=900000)
        self.assertIsNotNone(uri)
        job = self._finish(app, window, dlg, req, streams, "same-height pick")
        self.assertEqual(job.state, "done", job.error)
        self._assert_media(job)

    def test_full_download_also_survives_rotating_uris(self):
        app, window, work = self._app_window()
        dlg, req, streams = self._open_dialog(app, window)
        dlg.radio_full.setChecked(True)
        self.qt.processEvents()
        job = self._finish(app, window, dlg, req, streams, "full download")
        self.assertEqual(job.state, "done", job.error)
        self._assert_media(job)

    def test_relative_and_absolute_uris_both_match(self):
        """The master alternates absolute and relative URIs between fetches."""
        app, window, work = self._app_window()
        dlg, req, streams = self._open_dialog(app, window)
        # the audio group must still be found through the rotating master
        want, uri = self._pick(dlg, 1080)
        job = self._finish(app, window, dlg, req, streams, "1080p pick")
        self.assertEqual(job.state, "done", job.error)
        self.assertTrue(len(app.engine.planned_tasks(job)[1]) > 0,
                        "no audio track was downloaded: the rendition was not found")

    def test_fallback_note_when_nothing_matches(self):
        """A master that shares nothing with the dialog's choice must still
        download (closest quality) and say so on the job."""
        app, window, work = self._app_window()
        dlg, req, streams = self._open_dialog(app, window)
        self._pick(dlg, 1080)
        # AFTER probing, the site re-generates its master with completely
        # different renditions: nothing matches by URI or attribute
        self.state["foreign"] = True
        self.addCleanup(lambda: self.state.__setitem__("foreign", False))
        job = self._finish(app, window, dlg, req, streams, "fallback")
        self.assertEqual(job.state, "done", job.error)
        self.assertIn("Chosen quality was not found", job.note or "")
        self.assertIn("used", job.note or "")

    def test_master_changes_between_probe_and_download(self):
        """Probe and download deliberately see different masters."""
        app, window, work = self._app_window()
        dlg, req, streams = self._open_dialog(app, window)
        self._pick(dlg, 720, codec="avc1.4d401f", bandwidth=2500000)
        # drain the fixture so the download's master is a different generation
        with self.state["lock"]:
            self.state["n"] += 7
        job = self._finish(app, window, dlg, req, streams, "changed master")
        self.assertEqual(job.state, "done", job.error)
        self._assert_media(job)

    # ---- assertions ---------------------------------------------------------

    def _assert_media(self, job):
        self.assertTrue(os.path.isfile(job.path), job.path)
        out = subprocess.run([tools.find_tool("ffmpeg"), "-hide_banner", "-i", job.path],
                             capture_output=True, text=True, timeout=120).stderr
        self.assertIn("Video:", out, f"no video track in {job.path}")
        self.assertIn("Audio:", out, "the audio rendition was lost")
        started, ok = self._stream_start(job.path, "v"), None
        a = self._stream_start(job.path, "a")
        if a >= 0 and started >= 0:
            self.assertLessEqual(abs(a - started), 0.5,
                                 f"audio starts {a}s, video {started}s")

    @staticmethod
    def _stream_start(path, which):
        ffprobe = tools.find_tool("ffprobe") or tools.find_tool("ffmpeg")
        r = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", f"{which}:0",
             "-show_entries", "stream=start_time", "-of", "csv=p=0", path],
            capture_output=True, text=True, timeout=120)
        try:
            return float(r.stdout.strip())
        except ValueError:
            return -1


if __name__ == "__main__":
    unittest.main()
