"""Choosing a quality in the dialog must not drop the audio track.

The master playlist carries a separate AUDIO rendition; two variants share a
height so the labels are ambiguous. The test drives the REAL dialog -> real
_submit -> real engine path, picks the second variant, and asserts the output
has both video and audio and is the chosen variant (different duration).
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
from app.context import App
from app.hls.capture import Capture
from app.ui.dialogs import DownloadDialog
from app.ui.main_window import MainWindow
from app.ipc.server import ExtensionServer
from app.media import tools
from test_pipeline import SiteHandler, fresh_capture, wait_qt

VAR_A_SECONDS = 12      # the first variant's length
VAR_B_SECONDS = 20      # the second variant's length (the one we will pick)
AUDIO_SECONDS = VAR_B_SECONDS

MASTER_WITH_AUDIO = """#EXTM3U
#EXT-X-STREAM-INF:BANDWIDTH=800000,RESOLUTION=640x480,AUDIO="aud",CODECS="avc1.4d401f,mp4a.40.2"
v480a.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=1600000,RESOLUTION=640x480,AUDIO="aud",CODECS="avc1.4d401f,mp4a.40.2"
v480b.m3u8
#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="English",DEFAULT=YES,URI="audio.m3u8",LANGUAGE="en"
"""


def _hls(work: str, name: str, seconds: int, rate: int = 10) -> None:
    site = os.path.join(work, "site")
    tools.run([
        "-y", "-f", "lavfi", "-i", f"testsrc2=size=320x240:rate={rate}:duration={seconds}",
        "-c:v", "libx264", "-preset", "ultrafast", "-g", "40",
        "-keyint_min", "40", "-sc_threshold", "0",
        "-f", "hls", "-hls_time", "4", "-hls_segment_type", "fmp4",
        "-hls_fmp4_init_filename", f"init-{name}.mp4",
        "-hls_segment_filename", f"{name}-%d.m4s",
        f"{name}.m3u8",
    ], timeout=180, cwd=site)


def _audio_hls(work: str) -> None:
    site = os.path.join(work, "site")
    tools.run([
        "-y", "-f", "lavfi", "-i",
        f"sine=frequency=440:sample_rate=44100:duration={AUDIO_SECONDS}",
        "-c:a", "aac",
        "-f", "hls", "-hls_time", "4", "-hls_segment_type", "fmp4",
        "-hls_fmp4_init_filename", "init-audio.mp4",
        "-hls_segment_filename", "audio-%d.m4s",
        "audio.m3u8",
    ], timeout=180, cwd=site)


def build_site(work: str) -> str:
    site = os.path.join(work, "site")
    os.makedirs(site, exist_ok=True)
    _hls(work, "v480a", VAR_A_SECONDS)
    _hls(work, "v480b", VAR_B_SECONDS)
    _audio_hls(work)
    with open(os.path.join(site, "master.m3u8"), "w") as f:
        f.write(MASTER_WITH_AUDIO)
    return site


def playlist_duration(path: str) -> float:
    """Sum of EXTINF values - the muxer drops the priming segment."""
    with open(path) as f:
        text = f.read()
    return sum(float(x) for x in re.findall(r"#EXTINF:([\d.]+),", text))


def stream_types(path) -> dict:
    out = subprocess.run([tools.find_tool("ffmpeg"), "-hide_banner", "-i", path],
                         capture_output=True, text=True, timeout=120).stderr
    return {"video": "Video:" in out, "audio": "Audio:" in out}


def media_duration(path) -> float:
    out = subprocess.run([tools.find_tool("ffmpeg"), "-hide_banner", "-i", path],
                         capture_output=True, text=True, timeout=120).stderr
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", out)
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))


def stream_duration(path, which: str) -> float:
    """Duration of one stream ('v' or 'a') - the container duration can follow
    an edit list, so compare stream to stream."""
    ffprobe = tools.find_tool("ffprobe")
    if not ffprobe:
        return -1
    out = subprocess.run(
        [ffprobe, "-v", "error", "-select_streams", f"{which}:0",
         "-show_entries", "stream=duration", "-of", "csv=p=0", path],
        capture_output=True, text=True, timeout=120).stdout.strip()
    try:
        return float(out)
    except ValueError:
        return -1


class QualityKeepsAudioTest(unittest.TestCase):
    """Items 1 (+ row show-off): real dialog -> _submit -> engine."""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.qt = QApplication.instance() or QApplication([])
        cls.work = tempfile.mkdtemp(prefix="sg-qa-")
        cls.site = build_site(cls.work)
        # the muxer drops the priming segment, so trust the playlist itself
        cls.dur_a = playlist_duration(os.path.join(cls.site, "v480a.m3u8"))
        cls.dur_b = playlist_duration(os.path.join(cls.site, "v480b.m3u8"))
        handler = type("H", (SiteHandler,), {"site_dir": cls.site})
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        shutil.rmtree(cls.work, ignore_errors=True)

    def _window(self):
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

    def test_chosen_quality_keeps_audio_and_uses_that_variant(self):
        from app.context import DetectionRequest

        app, window, work = self._window()
        master = f"{self.base}/master.m3u8"
        req = DetectionRequest(title="QA Video", page_url="https://page.test/w",
                               position=None, video_duration=20.0)
        from app.context import DetectedStream
        req.streams = [DetectedStream(playlist_url=master,
                                      capture={"headers": dict(
                                          {"Referer": "https://page.test/w",
                                           "Cookie": "session=abc",
                                           "User-Agent": "FF"}),
                                          "userAgent": "FF",
                                          "capturedAt": time.time()})]
        streams = [(master, app.capture_from(req.streams[0]))]

        # the real dialog: both variants share the height 480, so the labels
        # repeat - the SECOND row is the variant we pick
        dlg = self._track(DownloadDialog(app, req.title, streams, position=None,
                                         video_duration=req.video_duration))
        self._wait_probe(dlg)
        self.assertEqual(dlg.quality_combo.count(), 2)
        # both rows share the height, so the labels repeat: the dialog can only
        # tell them apart by the variant URI it carries
        self.assertTrue(all("480p" in dlg.quality_combo.itemText(i)
                            for i in range(2)))
        want = f"{self.base}/v480b.m3u8"
        rows = [i for i in range(dlg.quality_combo.count())
                if (dlg.quality_combo.itemData(i) or {}).get("uri") == want]
        self.assertTrue(rows, "the chosen variant is not in the dialog")
        dlg.quality_combo.setCurrentIndex(rows[0])   # pick that variant
        self.qt.processEvents()
        self.assertEqual(dlg.quality_combo.currentData()["uri"], want)

        # the real confirm + submit
        dlg.accept_with_current()
        self.assertTrue(dlg.result_data)
        streams_for_submit = [(u, c) for u, c in
                              [(dlg.result_data["stream_url"], None)]]
        # _submit resolves the capture from the dialog's stream list
        window.submit_detection(req, dlg.result_data, streams)

        job = app.engine.jobs()[0]
        self.assertIsNotNone(job.id)
        self.assertTrue(wait_for_state(job), f"{job.state}: {job.error}")
        self.assertEqual(job.state, "done", job.error)
        self.assertTrue(os.path.isfile(job.path), job.path)

        kinds = stream_types(job.path)
        self.assertTrue(kinds["video"], f"no video track in {job.path}")
        self.assertTrue(kinds["audio"],
                        "the chosen quality lost the audio rendition")
        # the output is the SECOND variant (20 s), not the first (12 s)
        self.assertAlmostEqual(stream_duration(job.path, "v"), self.dur_b,
                               delta=2.0,
                               msg="the chosen variant was not the one downloaded")
        self.assertNotAlmostEqual(stream_duration(job.path, "v"), self.dur_a,
                                  delta=1.0)
        # the job must still know the master URL (an audio group lives there)
        self.assertTrue(job.stream.is_master,
                        "job.stream.playlist_url must stay the master")
        self.assertIn("v480b", job.variant_uri or "",
                      "job.variant_uri must record the chosen variant")

    def _track(self, dlg):
        thread = getattr(dlg, "_probe_thread", None)

        def stop():
            deadline = time.time() + 60
            while time.time() < deadline:
                self.qt.processEvents()
                if dlg.probe_finished():
                    return
                time.sleep(0.02)

        self.addCleanup(stop)
        return dlg


def wait_for_state(job, timeout=240):
    end = time.time() + timeout
    while time.time() < end:
        if job.state in ("done", "failed", "cancelled"):
            return True
        time.sleep(0.05)
    return False


if __name__ == "__main__":
    unittest.main()
