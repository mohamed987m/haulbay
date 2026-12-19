"""The audio track must follow the BROWSER, end to end.

Fixture: a path-signed master that re-signs its PATH-style URIs on every
fetch (`/videoplayback/itag/.../sig/<rotating>/ip/2001:db8::<n>/...`), three
video variants and FOUR audio renditions - the original plus three dubs -
served as real ffmpeg-built tracks, each with its own sample rate so the file
says which one the app picked (en 44100, es 32000, fr 48000, de 22050).

The tests drive the REAL dialog -> real _submit -> real engine path, exactly
like test_rotating_urls.py does.
"""

import http.server
import logging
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
from urllib.parse import unquote, urlparse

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
from app.context import App, DetectionRequest, DetectedStream
from app.hls.capture import Capture
from app.ipc.server import ExtensionServer
from app.ui.dialogs import DownloadDialog
from app.ui.main_window import MainWindow
from test_pipeline import HAVE_FFMPEG, wait_qt

SECONDS = 30
# itag -> (file, sample rate). The rate proves which track was downloaded.
AUDIO_TRACKS = {
    "aud-en": 44100,
    "aud-es": 32000,
    "aud-fr": 48000,
    "aud-de": 22050,
}
TRACK_NAMES = {
    "aud-en": "English (US) original",
    "aud-es": "Español (Latinoamérica)",
    "aud-fr": "Français",
    "aud-de": "Deutsch",
}
VARIANTS = [("v1", 360, 500000), ("v2", 540, 1500000), ("v3", 720, 4000000)]
RATE_OF_NAME = {name: rate for tag, rate in AUDIO_TRACKS.items()
                for name in (TRACK_NAMES[tag],)}


def build_site(work: str) -> str:
    """Three video variants and four audio tracks, all real fMP4 HLS."""
    site = os.path.join(work, "site")
    os.makedirs(site, exist_ok=True)
    common = ["-g", "75", "-keyint_min", "75", "-sc_threshold", "0",
              "-hls_time", "5", "-hls_list_size", "0",
              "-hls_segment_type", "fmp4"]
    for tag, height, _bw in VARIANTS:
        tools.run(["-y", "-f", "lavfi", "-i",
                   f"testsrc2=size=640x{height}:rate=15:duration={SECONDS}",
                   "-c:v", "libx264", "-preset", "ultrafast", *common,
                   "-hls_fmp4_init_filename", f"init-{tag}.mp4",
                   "-hls_segment_filename", f"{tag}-%d.m4s",
                   f"{tag}.m3u8"], timeout=300, cwd=site)
    freqs = {"aud-en": 440, "aud-es": 330, "aud-fr": 550, "aud-de": 220}
    for tag, rate in AUDIO_TRACKS.items():
        tools.run(["-y", "-f", "lavfi", "-i",
                   f"sine=frequency={freqs[tag]}:sample_rate={rate}:duration={SECONDS}",
                   "-c:a", "aac", *common,
                   "-hls_fmp4_init_filename", f"init-{tag}.mp4",
                   "-hls_segment_filename", f"{tag}-%d.m4s",
                   f"{tag}.m3u8"], timeout=300, cwd=site)
    return site


def build_site_uneven(work: str, seconds: int = 50) -> str:
    """Like build_site but the AUDIO track uses 4 s segments
    while the video uses 5 s ones - the two tracks' boundaries never line up,
    exactly like a real site."""
    site = os.path.join(work, "site")
    os.makedirs(site, exist_ok=True)
    common = ["-g", "75", "-keyint_min", "75", "-sc_threshold", "0",
              "-hls_list_size", "0", "-hls_segment_type", "fmp4"]
    for tag, height, _bw in VARIANTS:
        tools.run(["-y", "-f", "lavfi", "-i",
                   f"testsrc2=size=640x{height}:rate=15:duration={seconds}",
                   "-c:v", "libx264", "-preset", "ultrafast", *common,
                   "-hls_time", "5",
                   "-hls_fmp4_init_filename", f"init-{tag}.mp4",
                   "-hls_segment_filename", f"{tag}-%d.m4s",
                   f"{tag}.m3u8"], timeout=300, cwd=site)
    freqs = {"aud-en": 440, "aud-es": 330, "aud-fr": 550, "aud-de": 220}
    for tag, rate in AUDIO_TRACKS.items():
        tools.run(["-y", "-f", "lavfi", "-i",
                   f"sine=frequency={freqs[tag]}:sample_rate={rate}:duration={seconds}",
                   "-c:a", "aac", *common,
                   "-hls_time", "4",
                   "-hls_fmp4_init_filename", f"init-{tag}.mp4",
                   "-hls_segment_filename", f"{tag}-%d.m4s",
                   f"{tag}.m3u8"], timeout=300, cwd=site)
    return site


class AudioChoiceHandler(http.server.BaseHTTPRequestHandler):
    """Serves the stream; every master is re-generated with fresh path-style
    signatures (`sig`, `lsig`, `ip`, `expire` all rotate per request)."""

    site_dir = "."
    state = None   # {"n": 0, "lock": Lock, "default": "de"|"en"|None}

    def log_message(self, *a):
        pass

    def do_GET(self):
        if "session=abc" not in self.headers.get("Cookie", ""):
            self.send_response(403)
            self.end_headers()
            self.wfile.write(b"no session")
            return
        with self.state["lock"]:
            self.state["n"] += 1
            n = self.state["n"]
        path = urlparse(self.path).path
        if path == "/master.m3u8":
            body = self._master(n).encode()
            ctype = "application/vnd.apple.mpegurl"
        else:
            name = self._file_for(path)
            full = os.path.join(self.site_dir, name or "")
            if not name or not os.path.isfile(full):
                self.send_response(404)
                self.end_headers()
                return
            with open(full, "rb") as f:
                body = f.read()
            ctype = ("application/vnd.apple.mpegurl" if name.endswith(".m3u8")
                     else "video/mp4")
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    # ---- the signed-URI scheme -------------------------------------------

    @staticmethod
    def _signed(itag: str, n: int, kind: str) -> str:
        """A path-style signed URI - exactly the shape that rotates."""
        return (f"/videoplayback/itag/{itag}/sig/sig{n}/lsig/lsig{n}/"
                f"ip/2001:db8::{n % 250}/expire/{99000 + n}/mime/{kind}/mp4")

    @staticmethod
    def _itag_of(path: str) -> str | None:
        parts = [unquote(p) for p in path.split("/")]
        for i, p in enumerate(parts):
            if p == "itag" and i + 1 < len(parts):
                return parts[i + 1]
        return None

    def _file_for(self, path: str) -> str | None:
        # segment URIs are relative and resolve deep inside the signed path,
        # so dispatch on the basename first, then on the itag pair
        if path.endswith(".m4s") or path.endswith(".mp4"):
            name = os.path.basename(path)
            return name if os.path.isfile(os.path.join(self.site_dir, name)) else None
        itag = self._itag_of(path)
        if itag in {v[0] for v in VARIANTS} or itag in AUDIO_TRACKS:
            return f"{itag}.m3u8"
        return None

    def _master(self, n: int) -> str:
        lines = ["#EXTM3U", "#EXT-X-VERSION:7"]
        for tag, height, bw in VARIANTS:
            lines.append(
                f'#EXT-X-STREAM-INF:BANDWIDTH={bw},RESOLUTION=640x{height},'
                f'CODECS="avc1.4d401f,mp4a.40.2",AUDIO="aud"')
            lines.append(self._signed(tag, n, "video"))
        default_atag = self.state.get("default")
        for atag in ("aud-es", "aud-fr", "aud-en", "aud-de"):  # original 3rd
            attrs = ["TYPE=AUDIO", 'GROUP-ID="aud"',
                     f'NAME="{TRACK_NAMES[atag]}"',
                     f'LANGUAGE="{atag.split("-")[1]}"',
                     f'DEFAULT={"YES" if atag == default_atag else "NO"}',
                     f'AUTOSELECT={"YES" if atag == "aud-en" else "NO"}']
            if atag == "aud-es":
                attrs.append(
                    'CHARACTERISTICS="public.accessibility.describes-music-and-sound"')
            attrs.append(f'URI="{self._signed(atag, n, "audio")}"')
            lines.append("#EXT-X-MEDIA:" + ",".join(attrs))
        return "\n".join(lines) + "\n"


class LogCapture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        self.records.append(record)

    def lines(self, needle: str) -> list:
        return [r.getMessage() for r in self.records if needle in r.getMessage()]


def ffprobe_field(path, which: str, field: str) -> str:
    ffprobe = tools.find_tool("ffprobe") or tools.find_tool("ffmpeg")
    out = subprocess.run(
        [ffprobe, "-v", "error", "-select_streams", f"{which}:0",
         "-show_entries", f"stream={field}", "-of", "csv=p=0", path],
        capture_output=True, text=True, timeout=180)
    return out.stdout.strip()


def audio_tags(path) -> dict:
    """The language/title tags the file carries (empty dict when none)."""
    ffprobe = tools.find_tool("ffprobe") or tools.find_tool("ffmpeg")
    out = subprocess.run(
        [ffprobe, "-v", "error", "-select_streams", "a:0",
         "-show_entries", "stream_tags=language,title",
         "-of", "default=noprint_wrappers=1", path],
        capture_output=True, text=True, timeout=180).stdout
    tags = {}
    for line in out.splitlines():
        if "=" not in line:
            continue
        key, value = line.strip().split("=", 1)
        tags[key.replace("TAG:", "")] = value
    return tags


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class BrowserFollowsTheAudioTest(unittest.TestCase):
    """The real dialog -> submit -> engine path against a rotating master."""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.qt = QApplication.instance() or QApplication([])
        cls.work = tempfile.mkdtemp(prefix="sg-audio-")
        cls.site = build_site(cls.work)
        cls.state = {"n": 0, "lock": threading.Lock(), "default": None}
        handler = type("H", (AudioChoiceHandler,),
                       {"site_dir": cls.site, "state": cls.state})
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.master = f"{cls.base}/master.m3u8"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        shutil.rmtree(cls.work, ignore_errors=True)

    def setUp(self):
        self.state["default"] = None
        self.addCleanup(lambda: self.state.__setitem__("default", None))
        self.cap = LogCapture()
        logger = logging.getLogger("haulbay")
        logger.setLevel(logging.INFO)
        logger.addHandler(self.cap)
        self.addCleanup(logger.removeHandler, self.cap)

    # ---- harness ----------------------------------------------------------

    def _app_window(self):
        work = tempfile.mkdtemp(dir=self.work, prefix="run-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        sandbox_paths(self, cache=work, db=work + "/t.db", settings=Path(work) / "s.json")
        app = App()
        app.settings.output_dir = os.path.join(work, "out")
        os.makedirs(app.settings.output_dir, exist_ok=True)
        sock = os.path.join(work, "s.sock")
        server = ExtensionServer(app, path=sock)
        server.start()
        window = MainWindow(app, server)
        window.show()
        self.addCleanup(window.hide)
        self.addCleanup(server.stop)
        return app, window, work

    def _capture(self):
        return Capture(headers={"Referer": "https://page.test/watch",
                                "Cookie": "session=abc",
                                "User-Agent": "FF"},
                       user_agent="FF", captured_at=time.time(),
                       origin_host="127.0.0.1")

    def _browser_loaded_original(self, n: int = 999999) -> str:
        """The original track's playlist, signed differently from the master's."""
        return (f"{self.base}/videoplayback/itag/aud-en/sig/sig-n{n}/"
                f"lsig/lsig-n{n}/ip/2001:db8::7/expire/99001/mime/audio/mp4")

    def _open_dialog(self, app, tab_streams):
        streams = [(url, self._capture()) for url in tab_streams]
        req = DetectionRequest(title="Dubbed Video", page_url="https://page.test/w",
                               position=None, video_duration=float(SECONDS))
        req.streams = [DetectedStream(
            playlist_url=url,
            capture={"headers": {"Referer": "https://page.test/watch",
                                 "Cookie": "session=abc", "User-Agent": "FF"},
                     "userAgent": "FF", "capturedAt": time.time()})
            for url in tab_streams]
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
        # the master row is the one the dialog was pointed at; the extension
        # can also send the audio playlists it saw the tab load
        for row in range(dlg.stream_combo.count()):
            if dlg.stream_combo.itemData(row) == 0:
                dlg.stream_combo.setCurrentIndex(row)
                break
        self.qt.processEvents()
        # the lowest quality row keeps the video assertions cheap
        for row in range(dlg.quality_combo.count()):
            if dlg.quality_combo.itemText(row).startswith("360p"):
                dlg.quality_combo.setCurrentIndex(row)
                break
        self.qt.processEvents()
        return dlg, req, streams

    def _wait_probe(self, dlg, timeout=60):
        def done():
            self.qt.processEvents()
            return dlg.stream_combo.count() > 0 and dlg.quality_combo.count() > 0

        self.assertTrue(wait_qt(self.qt, done, timeout), "probing never finished")
        for _ in range(4):
            self.qt.processEvents()
            time.sleep(0.02)

    def _run(self, arrangement, browser_atag="aud-en", pick_atag=None):
        """Full path; returns the finished job."""
        self.state["default"] = arrangement
        app, window, work = self._app_window()
        tab_streams = [self.master]
        if browser_atag:
            tab_streams.append(self._browser_loaded_original() if browser_atag == "aud-en"
                               else self._signed_url(browser_atag))
        dlg, req, streams = self._open_dialog(app, tab_streams)
        if browser_atag:
            self.assertEqual(dlg.audio_combo.currentData()["name"],
                             TRACK_NAMES[browser_atag],
                             "the dialog must preselect the track the browser plays")
        if pick_atag is not None:
            row = [i for i in range(dlg.audio_combo.count())
                   if dlg.audio_combo.itemData(i)["name"] == TRACK_NAMES[pick_atag]]
            self.assertTrue(row, "the dialog must list every track")
            dlg.audio_combo.setCurrentIndex(row[0])
            self.qt.processEvents()
        dlg.accept_with_current()
        self.assertTrue(dlg.result_data, "the dialog did not produce a result")
        window.submit_detection(req, dlg.result_data, streams)
        job = app.engine.jobs()[0]
        self._wait_done(job)
        return app, window, job

    def _signed_url(self, atag: str) -> str:
        return AudioChoiceHandler._signed(atag, 424242, "audio").replace(
            "/videoplayback", self.base + "/videoplayback")

    def _wait_done(self, job, timeout=300):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if job.state in ("done", "failed", "cancelled"):
                return True
            time.sleep(0.05)
        return False

    # ---- the three DEFAULT arrangements ------------------------------------

    def _assert_original(self, job):
        self.assertEqual(job.state, "done", job.error)
        rate = int(ffprobe_field(job.path, "a", "sample_rate"))
        self.assertEqual(rate, AUDIO_TRACKS["aud-en"],
                         f"the downloaded audio is the dub ({rate} Hz), not the original")
        self.assertEqual(job.audio_name, TRACK_NAMES["aud-en"])
        lines = self.cap.lines("audio renditions")
        self.assertTrue(lines, "the diagnostic line is missing")
        line = lines[0]
        # the dialog preselects from the same rule and carries the key along,
        # so the engine resolves it as the user's confirmed choice
        self.assertRegex(line, r"chose 'English \(US\) original' by rule (browser|user)")
        self.assertIn("rule ", line)
        self.assertNotIn("http://", line)

    def test_original_default_but_listed_third(self):
        _app, _win, job = self._run(arrangement="en")
        self._assert_original(job)

    def test_no_default_at_all_original_listed_third(self):
        _app, _win, job = self._run(arrangement=None)
        self._assert_original(job)

    def test_dub_marked_default_still_plays_the_browser_track(self):
        # the bug: DEFAULT=YES picked the dub, the browser played the original
        _app, _win, job = self._run(arrangement="de")
        self._assert_original(job)

    def test_browser_loaded_the_dub_picks_the_dub(self):
        _app, _win, job = self._run(arrangement=None, browser_atag="aud-es")
        self.assertEqual(job.state, "done", job.error)
        self.assertEqual(int(ffprobe_field(job.path, "a", "sample_rate")),
                         AUDIO_TRACKS["aud-es"])
        self.assertEqual(job.audio_name, TRACK_NAMES["aud-es"])

    def test_dialog_choice_downloads_that_track(self):
        _app, _win, job = self._run(arrangement="en", pick_atag="aud-fr")
        self.assertEqual(job.state, "done", job.error)
        self.assertEqual(int(ffprobe_field(job.path, "a", "sample_rate")),
                         AUDIO_TRACKS["aud-fr"])
        self.assertEqual(job.audio_name, TRACK_NAMES["aud-fr"])

    def test_video_is_still_the_chosen_quality(self):
        _app, _win, job = self._run(arrangement="de")
        height = int(ffprobe_field(job.path, "v", "height"))
        self.assertEqual(height, 360)

    def test_path_signed_uris_match_without_a_warning(self):
        """The same site re-signs its variant URIs path-style
        on every fetch; the shared normalizer matches them (rule b), so no
        'variant match failed' warning may appear."""
        _app, _win, job = self._run(arrangement="en")
        self.assertEqual(job.state, "done", job.error)
        warnings = self.cap.lines("variant match failed")
        self.assertEqual(warnings, [],
                         "a path-signed master must match by the stable key")


class AudioMetadataWrittenTest(BrowserFollowsTheAudioTest):
    """The chosen track's language and NAME land in the file."""

    def _assert_tags(self, job, name):
        self.assertEqual(job.state, "done", job.error)
        tags = audio_tags(job.path)
        self.assertEqual(tags.get("language"), "fra" if name == "Français" else "eng",
                         f"the file must say which language it carries: {tags}")
        # MP4 keeps the track name in the handler atom (ffprobe does not list
        # it as a stream tag), so look at the raw bytes too
        with open(job.path, "rb") as f:
            data = f.read()
        self.assertIn(name.encode("utf-8"), data,
                      "the file does not carry the chosen track's name")

    def test_full_download_carries_language_and_title(self):
        _app, _win, job = self._run(arrangement="en")
        self._assert_tags(job, TRACK_NAMES["aud-en"])

    def test_exact_cut_carries_language_and_title(self):
        from helpers import cpu_encoder
        cpu_encoder(self)           # the exact cut needs an encoder
        self.state["default"] = "en"
        app, window, work = self._app_window()
        dlg, req, streams = self._open_dialog(app, [self.master,
                                                    self._browser_loaded_original()])
        self.assertEqual(dlg.audio_combo.currentData()["name"],
                         TRACK_NAMES["aud-en"])
        dlg.exact_check.setChecked(True)      # the exact cut mode
        self.qt.processEvents()
        dlg.accept_with_current()
        self.assertTrue(dlg.result_data)
        window.submit_detection(req, dlg.result_data, streams)
        job = app.engine.jobs()[0]
        self._wait_done(job)
        self._assert_tags(job, TRACK_NAMES["aud-en"])

    def test_a_dubbed_choice_carries_its_own_language(self):
        _app, _win, job = self._run(arrangement="en", pick_atag="aud-fr")
        self._assert_tags(job, TRACK_NAMES["aud-fr"])


class FinishedFileAudioCheckTest(BrowserFollowsTheAudioTest):
    """The finished file must really carry the audio."""

    def test_a_good_file_carries_no_note(self):
        _app, _win, job = self._run(arrangement="en")
        self.assertEqual(job.state, "done", job.error)
        # Convert to MP4 is off; joining the sound track is said, no warning
        from app.media.assemble import SOUND_COPY
        self.assertIn(job.note or "", ("", SOUND_COPY),
                      "a healthy download must not warn")
        self.assertTrue(int(ffprobe_field(job.path, "a", "sample_rate")))

    def test_missing_audio_fails_the_job_and_removes_the_file(self):
        from unittest import mock

        with mock.patch("app.media.contents.probe_audio_state",
                        return_value={"audio": False, "audio_duration": None,
                                      "video_duration": 30.0}):
            _app, _win, job = self._run(arrangement="en")
        self.assertEqual(job.state, "failed")
        self.assertIn("audio track", (job.error or "").lower())
        self.assertIn("Settings", job.error)
        # a missing-audio failure means the parts are
        # bad, so (unlike other failures) they are NOT kept
        self.assertEqual(job.tmp_dir, "",
                         "bad parts must be dropped so Retry cannot reuse them")
        self.assertEqual(job.path or "", "", "no finished output may stay behind")

    def test_missing_audio_can_be_allowed(self):
        from unittest import mock

        self.state["default"] = "en"
        app, window, work = self._app_window()
        app.settings.allow_no_audio = True     # the setting, default off
        dlg, req, streams = self._open_dialog(app, [self.master])
        with mock.patch("app.media.contents.probe_audio_state",
                        return_value={"audio": False, "audio_duration": None,
                                      "video_duration": 30.0}):
            dlg.accept_with_current()
            window.submit_detection(req, dlg.result_data, streams)
            job = app.engine.jobs()[0]
            self._wait_done(job)
        self.assertEqual(job.state, "done", job.error)
        self.assertIn("No audio track", job.note)

    def test_short_audio_warns_on_the_job(self):
        from unittest import mock

        with mock.patch("app.media.contents.probe_audio_state",
                        return_value={"audio": True, "audio_duration": 4.0,
                                      "video_duration": 30.0}), \
             mock.patch("app.media.contents.audio_mean_volume", return_value=-12.0):
            _app, _win, job = self._run(arrangement="en")
        self.assertEqual(job.state, "done", job.error)
        self.assertIn("audio track is much shorter", job.note or "")
        self.assertNotIn("silent", job.note or "")

    def test_silent_audio_warns_on_the_job(self):
        from unittest import mock

        with mock.patch("app.media.contents.probe_audio_state",
                        return_value={"audio": True, "audio_duration": 30.0,
                                      "video_duration": 30.0}), \
             mock.patch("app.media.contents.audio_mean_volume", return_value=-63.2):
            _app, _win, job = self._run(arrangement="en")
        self.assertEqual(job.state, "done", job.error)
        self.assertIn("silent", job.note or "")
        self.assertNotIn("shorter", job.note or "")


class UnevenBoundariesFastCutTest(BrowserFollowsTheAudioTest):
    """Video segments are 5 s, audio segments are 4 s. A fast
    12-41 cut with the original selected must cover at least 12-41, carry
    video AND the original audio, and start both within 0.2 s."""

    UNEVEN_SECONDS = 50

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.qt = QApplication.instance() or QApplication([])
        cls.work = tempfile.mkdtemp(prefix="sg-audio-uneven-")
        cls.site = build_site_uneven(cls.work, seconds=cls.UNEVEN_SECONDS)
        cls.state = {"n": 0, "lock": threading.Lock(), "default": None}
        handler = type("H", (AudioChoiceHandler,),
                       {"site_dir": cls.site, "state": cls.state})
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        cls.master = f"{cls.base}/master.m3u8"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        shutil.rmtree(cls.work, ignore_errors=True)

    def test_fast_range_covers_the_request_with_the_original_audio(self):
        self.state["default"] = "en"
        app, window, work = self._app_window()
        dlg, req, streams = self._open_dialog(
            app, [self.master, self._browser_loaded_original()])
        self.assertEqual(dlg.audio_combo.currentData()["name"],
                         TRACK_NAMES["aud-en"],
                         "the dialog must preselect the original")
        dlg.radio_part.setChecked(True)
        dlg.start_edit.setText("12")
        dlg.end_edit.setText("41")
        self.qt.processEvents()
        dlg.accept_with_current()
        self.assertTrue(dlg.result_data, "the dialog did not produce a result")
        window.submit_detection(req, dlg.result_data, streams)
        job = app.engine.jobs()[0]
        self._wait_done(job)
        self.assertEqual(job.state, "done", job.error)
        # covers at least 12-41
        v_dur = float(ffprobe_field(job.path, "v", "duration"))
        self.assertGreaterEqual(v_dur, 29.0 - 1.0,
                                f"the fast cut is shorter than 12-41 ({v_dur:.2f}s)")
        # video AND the original audio, identified by the language tag
        self.assertTrue(int(ffprobe_field(job.path, "a", "sample_rate")) == 44100)
        tags = audio_tags(job.path)
        self.assertEqual(tags.get("language"), "eng", tags)
        # both tracks start together
        v_start = float(ffprobe_field(job.path, "v", "start_time"))
        a_start = float(ffprobe_field(job.path, "a", "start_time"))
        self.assertLessEqual(abs(a_start - v_start), 0.2,
                             f"audio starts at {a_start}s, video at {v_start}s")


if __name__ == "__main__":
    unittest.main()
