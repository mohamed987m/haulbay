"""End-to-end pipeline tests: a local HTTP server that mimics a protected
HLS site (needs Referer + Cookie), a real ffmpeg-encoded playlist, and the
actual engine/dialog/extension-channel stack.

Skipped automatically when ffmpeg is not available.
"""

import glob
import http.server
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import make_engine, sandbox_paths, sandboxed_xdg

_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)

from app.platform import channel
from app.store import settings as cfg
from app.hls import playlist
from app.media import tools
from app.context import App
from app.hls.capture import Capture
from app.ipc.server import ExtensionServer

HAVE_FFMPEG = tools.find_tool("ffmpeg") is not None


def needs_ffmpeg(fn):
    return unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")(fn)


class SiteHandler(http.server.BaseHTTPRequestHandler):
    """Requires the browser's Referer/Cookie just like a real protected site."""

    site_dir = "."

    def log_message(self, *args):
        pass

    def _authorized(self) -> bool:
        return ("page.test" in self.headers.get("Referer", "")
                and "session=abc" in self.headers.get("Cookie", ""))

    def _send(self, code, body=b"", ctype="video/mp2t"):
        self.send_response(code)
        if code == 403:
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"forbidden: bad session")
            return
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path.startswith("/expired"):
            self._send(401, b'{"error":"expired token"}', "application/json")
            return
        if not self._authorized():
            self._send(403)
            return
        if path == "/out.m3u8":
            with open(os.path.join(self.site_dir, "out.m3u8"), "r") as f:
                text = f.read()
            try:
                time.sleep(float(os.environ.get("SG_TEST_DELAY", "0")))
            except ValueError:
                pass
            self._send(200, text.encode(), "application/vnd.apple.mpegurl")
            return
        name = path.lstrip("/")
        full = os.path.join(self.site_dir, name)
        if os.path.isfile(full):
            with open(full, "rb") as f:
                body = f.read()
            try:
                time.sleep(float(os.environ.get("SG_TEST_DELAY", "0")))
            except ValueError:
                pass
            self._send(200, body, "video/mp2t")
            return
        self._send(404)


def make_site(workdir: str, seconds: int = 24) -> tuple[str, float]:
    """Build a real fragmented-MP4 HLS stream. TS reading segfaults in the
    portable ffmpeg used here, and this exercises the EXT-X-MAP path.
    Returns (site_dir, listed_duration) - ffmpeg's muxer occasionally drops
    the priming fMP4 segment, so we trust the playlist itself as truth."""
    site = os.path.join(workdir, "site")
    os.makedirs(site, exist_ok=True)
    tools.run([
        "-y", "-f", "lavfi", "-i", f"testsrc2=size=320x240:rate=15:duration={seconds}",
        "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=44100:duration={seconds}",
        "-c:v", "libx264", "-preset", "ultrafast", "-g", "60",
        "-keyint_min", "60", "-sc_threshold", "0",
        "-c:a", "aac", "-ar", "44100",
        "-f", "hls", "-hls_time", "4",
        "-hls_segment_type", "fmp4",
        "-hls_fmp4_init_filename", "init.mp4",
        "-hls_segment_filename", "seg%d.m4s",
        "out.m3u8",
    ], timeout=180, cwd=site)
    return site, site_duration(site)


def site_duration(site: str) -> float:
    import re as _re

    text = open(os.path.join(site, "out.m3u8")).read()
    return sum(float(x) for x in _re.findall(r"#EXTINF:([\d.]+),", text))


def start_server(site_dir) -> tuple[http.server.ThreadingHTTPServer, str]:
    handler = type("BoundHandler", (SiteHandler,), {"site_dir": site_dir})
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}"


def ffprobe_duration(path) -> float:
    import subprocess

    ffprobe = tools.find_tool("ffprobe")
    if not ffprobe:
        return -1
    r = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration",
                        "-of", "default=noprint_wrappers=1:nokey=1", path],
                       capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return -1


def wait_for(predicate, timeout=120, step=0.1):
    end = time.time() + timeout
    while time.time() < end:
        if predicate():
            return True
        time.sleep(step)
    return bool(predicate())


def wait_qt(qt, predicate, timeout=180, step=0.02):
    """Wait while spinning the Qt event loop (queued signals need this)."""
    end = time.time() + timeout
    while time.time() < end:
        qt.processEvents()
        if predicate():
            return True
        time.sleep(step)
    qt.processEvents()
    return bool(predicate())


GOOD_HEADERS = {"Referer": "https://page.test/watch/42", "Cookie": "session=abc",
                "User-Agent": "Mozilla/5.0 Firefox"}


def fresh_capture() -> Capture:
    """A NEW capture every time: the engine scrubs captures when a job ends.
    origin_host mirrors what the extension sends (the playlist's own host)."""
    return Capture(headers=dict(GOOD_HEADERS), user_agent="Mozilla/5.0 Firefox",
                   captured_at=time.time(), origin_host="127.0.0.1")


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class EngineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.work = tempfile.mkdtemp(prefix="sg-test-")
        cls.site, cls.dur = make_site(cls.work, seconds=30)
        cls.httpd, cls.base = start_server(cls.site)
        with open(os.path.join(cls.site, "out.m3u8")) as f:
            cls.playlist_text = f.read()
        cls.playlist = playlist.parse_playlist(cls.playlist_text, cls.base + "/out.m3u8")
        cls.n_segments = len(cls.playlist.segments)
        cls.seg_len = max((s.duration for s in cls.playlist.segments), default=5.0)

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        shutil.rmtree(cls.work, ignore_errors=True)

    def _fresh_engine(self, delay=0, on_event=None, **settings_kw):
        work = tempfile.mkdtemp(dir=self.work, prefix="run-")
        os.environ["SG_TEST_DELAY"] = str(delay)
        engine, settings = make_engine(self, work, cfg.Settings(
            output_dir=os.path.join(work, "out"), concurrency=2, **settings_kw),
            on_event=on_event)
        self.addCleanup(lambda: os.environ.pop("SG_TEST_DELAY", None))
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        return engine, work

    def _url(self):
        return self.base + "/out.m3u8"

    def test_probe(self):
        from app.hls.probe import probe

        res = probe(self._url(), fresh_capture())
        self.assertTrue(res.ok, res.error)
        self.assertAlmostEqual(res.duration or 0, self.dur, delta=0.8)

    def test_full_download_plus_range(self):
        engine, work = self._fresh_engine()
        from app.context import App

        app = App.__new__(App)
        job = app.create_job(
            stream_url=self._url(), capture=fresh_capture(),
            mode="full", start=None, end=None, exact=False, quality="",
            title="Test Video", filename_base="Test Video",
            out_dir=os.path.join(work, "out"), page_url="https://page.test/watch/42",
            is_master=False)
        engine.submit(job)
        self.assertTrue(wait_for(lambda: job.state in ("done", "failed")), job.error)
        self.assertEqual(job.state, "done", job.error)
        self.assertTrue(os.path.isfile(job.path), job.path)
        dur = ffprobe_duration(job.path)
        self.assertGreaterEqual(dur, self.dur - 0.8)
        self.assertLessEqual(dur, self.dur + 0.8)
        self.assertFalse(job.capture.headers,
                         "capture must be scrubbed after the job (FR-009)")

        # range fast cut: 10 -> 16
        job2 = app.create_job(
            stream_url=self._url(), capture=fresh_capture(), mode="range",
            start=round(self.dur * 0.4, 3), end=round(self.dur * 0.6, 3),
            exact=False, quality="",
            title="Test Video", filename_base="Test Video part",
            out_dir=os.path.join(work, "out"), page_url="https://page.test/watch/42",
            is_master=False)
        engine.submit(job2)
        self.assertTrue(wait_for(lambda: job2.state in ("done", "failed")), job2.error)
        self.assertEqual(job2.state, "done", job2.error)
        # fast mode saves whole segments, so the range only grows outward:
        # never shorter than the request, never more than one segment over it
        span = round(self.dur * 0.2, 3)
        dur2 = ffprobe_duration(job2.path)
        self.assertGreaterEqual(dur2, span - 1.0,
                                "fast cut must not be shorter than requested")
        self.assertLessEqual(dur2, span + self.seg_len + 1.0,
                             "fast cut must not save more than one extra segment")
        self.assertEqual(job2.saved_range is not None, True,
                         "fast mode must record the range it actually saved")

        # exact cut mode (it needs an encoder; tests use the CPU's)
        from helpers import cpu_encoder
        cpu_encoder(self)
        job3 = app.create_job(
            stream_url=self._url(), capture=fresh_capture(), mode="range",
            start=round(self.dur * 0.4, 3), end=round(self.dur * 0.6, 3),
            exact=True, quality="",
            title="Test Video", filename_base="Test Vid exact",
            out_dir=os.path.join(work, "out"), page_url="https://page.test/watch/42",
            is_master=False)
        engine.submit(job3)
        self.assertTrue(wait_for(lambda: job3.state in ("done", "failed")), job3.error)
        self.assertEqual(job3.state, "done", job3.error)
        dur3 = ffprobe_duration(job3.path)
        self.assertAlmostEqual(dur3, span, delta=0.8)

    def test_a_cut_save_is_named_for_the_asked_range(self):
        # a part cut from the whole video holds
        # only the asked range; its name and Range column said the whole span
        engine, work = self._fresh_engine()
        from app.context import App

        from app.core.naming import default_filename
        start, end = round(self.dur * 0.4, 3), round(self.dur * 0.6, 3)
        job = App.__new__(App).create_job(
            stream_url=self._url(), capture=fresh_capture(), mode="range-full",
            start=start, end=end, exact=False, quality="", title="Cut Video",
            filename_base=default_filename("Cut Video", start, end),
            out_dir=os.path.join(work, "out"),
            page_url="https://page.test/watch/42", is_master=False)
        engine.submit(job)
        self.assertTrue(wait_for(lambda: job.state in ("done", "failed")), job.error)
        self.assertEqual(job.state, "done", job.error)
        self.assertIsNone(job.saved_range)
        self.assertEqual(Path(job.path).stem, default_filename("Cut Video", start, end))

    def test_expired_link_reports_and_keeps_partials_for_resume(self):
        engine, work = self._fresh_engine()
        from app.context import App

        app = App.__new__(App)
        job = app.create_job(
            stream_url=self.base + "/expired/token.m3u8", capture=fresh_capture(),
            mode="full", start=None, end=None, exact=False, quality="",
            title="Expired", filename_base="Expired",
            out_dir=os.path.join(work, "out"), page_url="https://page.test/watch/42",
            is_master=False)
        engine.submit(job)
        self.assertTrue(wait_for(lambda: job.state in ("done", "failed")), "timeout")
        self.assertEqual(job.state, "failed")
        self.assertIn("expired", (job.error or "").lower() + " ")
        self.assertTrue(job.tmp_dir and os.path.isdir(job.tmp_dir),
                        "failed partials are kept for resume")

    def test_missing_headers_fail_with_plain_message(self):
        engine, work = self._fresh_engine()
        from app.context import App

        app = App.__new__(App)
        bad = Capture(headers={"User-Agent": "curl"}, user_agent="curl")
        job = app.create_job(
            stream_url=self._url(), capture=bad,
            mode="full", start=None, end=None, exact=False, quality="",
            title="NoSession", filename_base="NoSession",
            out_dir=os.path.join(work, "out"), page_url="https://page.test/watch/42",
            is_master=False)
        engine.submit(job)
        self.assertTrue(wait_for(lambda: job.state in ("done", "failed")), "timeout")
        self.assertEqual(job.state, "failed")
        self.assertTrue(job.error)
        self.assertNotIn("Traceback", job.error)

    def test_pause_resume_and_cancel(self):
        gate = {"used": False}

        def pause_on_first_progress(job):
            if (job.state == "downloading" and job.segments_done >= 1
                    and not gate["used"]):
                gate["used"] = True
                engine.pause(job.id)

        engine, work = self._fresh_engine(delay=0.25, on_event=pause_on_first_progress)
        from app.context import App

        app = App.__new__(App)
        job = app.create_job(
            stream_url=self._url(), capture=fresh_capture(), mode="full",
            start=None, end=None, exact=False, quality="",
            title="Pausing", filename_base="Pausing",
            out_dir=os.path.join(work, "out"), page_url="https://page.test/watch/42",
            is_master=False)
        engine.submit(job)
        self.assertTrue(wait_for(lambda: job.state == "paused", 120), "job never paused")
        self.assertLess(job.segments_done, job.segments_total,
                        "pause should hold back remaining segments")
        time.sleep(0.4)
        self.assertEqual(job.state, "paused", "paused job must stay paused")
        self.assertEqual(job.tmp_dir != "", True, "partial files are kept while paused")
        engine.resume(job.id)
        self.assertTrue(wait_for(lambda: job.state == "done", 180), job.state)

        engine, work2 = self._fresh_engine(delay=0.25)
        job2 = app.create_job(
            stream_url=self._url(), capture=fresh_capture(), mode="full",
            start=None, end=None, exact=False, quality="",
            title="Cancel", filename_base="Cancel",
            out_dir=os.path.join(work2, "out"), page_url="https://page.test/watch/42",
            is_master=False)
        engine.submit(job2)
        self.assertTrue(wait_for(lambda: job2.state in ("downloading", "done"), 60))
        engine.cancel(job2.id)
        self.assertTrue(wait_for(lambda: job2.state in ("cancelled", "done"), 60))
        self.assertEqual(job2.state, "cancelled", job2.error)
        self.assertTrue(job2.tmp_dir and os.path.isdir(job2.tmp_dir),
                        "cancel keeps partials for resume")

    def test_section_failure_falls_back_to_full(self):
        """A range job whose segments fail repeatedly falls back to full + trim."""
        from app.core import engine as dl
        import requests as rq

        # drop the 3rd and 4th media segments of THIS generated playlist
        doomed = {os.path.basename(s.uri) for s in self.playlist.segments[2:4]}
        self.assertTrue(doomed, "fixture must have enough segments")
        original = dl.requests.get
        calls = {}
        plans = {"n": 0}

        def flaky(url, **kwargs):
            if "out.m3u8" in url:
                plans["n"] += 1  # 1st = range stage, 2nd = fallback stage
            name = url.rsplit("/", 1)[-1]
            if any(name == d for d in doomed) and plans["n"] <= 1:
                calls[name] = calls.get(name, 0) + 1
                raise rq.ConnectionError("simulated network drop")
            return original(url, **kwargs)

        dl.requests.get = flaky
        try:
            from app.context import App

            engine, work = self._fresh_engine()
            app = App.__new__(App)
            job = app.create_job(
                stream_url=self._url(), capture=fresh_capture(), mode="range",
                start=round(self.dur * 0.25, 3), end=round(self.dur * 0.5, 3),
                exact=False, quality="",
                title="Fallback", filename_base="Fallback",
                out_dir=os.path.join(work, "out"), page_url="https://page.test/watch/42",
                is_master=False)
            engine.submit(job)
            self.assertTrue(wait_for(lambda: job.state in ("done", "failed"), 240),
                            f"state={job.state} err={job.error}")
            self.assertEqual(job.state, "done", job.error)
            self.assertIn("full video", job.note or "")
        finally:
            dl.requests.get = original


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class ExtensionChannelTest(unittest.TestCase):
    """Full loop: extension-style message -> app socket -> dialog -> engine -> file."""

    @classmethod
    def setUpClass(cls):
        cls.work = tempfile.mkdtemp(prefix="sg-e2e-")
        cls.site, cls.dur = make_site(cls.work, seconds=12)
        cls.httpd, cls.base = start_server(cls.site)

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        shutil.rmtree(cls.work, ignore_errors=True)

    def test_detect_socket_to_file(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtCore import QTimer
        from PySide6.QtWidgets import QApplication

        from app.ui import main_window as mw
        from app.ui.dialogs import DownloadDialog

        qt = QApplication.instance() or QApplication([])
        work = tempfile.mkdtemp(dir=self.work, prefix="chan-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        sandbox_paths(self, cache=work, db=Path(work) / "t.db",
                      settings=Path(work) / "settings.json")

        app = App()
        app.settings.output_dir = os.path.join(work, "out")
        os.makedirs(app.settings.output_dir, exist_ok=True)

        sock_path = os.path.join(work, "test.sock")

        # The REAL dialog is used here: only the button press is automated,
        # then its own _confirm() validation runs and the flow continues.
        # every keyword the window passes goes through (the quality step added
        # tab_playlists; a stand-in that refused it opened an error box)
        def real_dialog(app, title, streams, position, **kw):
            dlg = DownloadDialog(app, title, streams, position, **kw)

            def confirm_after_probe():
                deadline = time.time() + 30
                while time.time() < deadline:
                    qt.processEvents()
                    if dlg.stream_combo.count() > 0:
                        break
                    time.sleep(0.02)
                for _ in range(5):
                    qt.processEvents()
                    time.sleep(0.02)
                dlg.accept_with_current()

            QTimer.singleShot(30, confirm_after_probe)
            return dlg

        mw.DownloadDialog = real_dialog
        # put the class back: a later module in the same process (the gate's
        # parallel groups) must see the real dialog
        self.addCleanup(setattr, mw, "DownloadDialog", DownloadDialog)
        server = ExtensionServer(app, path=sock_path)
        window = mw.MainWindow(app, server)
        server.start()

        capture = {
            "headers": dict(GOOD_HEADERS),
            "userAgent": "Mozilla/5.0 Firefox",
            "capturedAt": time.time(),
        }
        msg = {
            "v": 2, "type": "stream.detected", "id": "d1",
            "tabId": 7,
            "position": 3.0,
            "page": {"url": "https://page.test/watch/42",
                     "title": "Test Page Video"},
            "video": {"duration": 12.0},
            "streams": [
                {"streamId": self.base + "/out.m3u8",
                 "playlistUrl": self.base + "/out.m3u8", "kind": "hls",
                 "capture": capture},
                {"streamId": self.base + "/ads/preroll.m3u8",
                 "playlistUrl": self.base + "/expired/ad.m3u8", "kind": "hls",
                 "capture": capture},
            ],
        }
        s = channel.connect(sock_path)
        s.sendall((json.dumps(msg) + "\n").encode())
        reply = json.loads(s.recv(4096).decode())
        self.assertTrue(reply.get("ok"))

        def job_ready():
            return any(j.state in ("done", "failed") for j in app.engine.jobs())

        self.assertTrue(wait_qt(qt, job_ready, 180), "no job finished")
        # the real dialog must submit exactly one job for one detect message
        self.assertEqual(len(app.engine.jobs()), 1,
                         [j.state for j in app.engine.jobs()])
        job = app.engine.jobs()[0]
        self.assertEqual(job.state, "done", job.error)
        self.assertTrue(os.path.isfile(job.path))
        self.assertEqual(job.title, "Test Page Video")

        # old action-form messages are ignored; the channel keeps working (FR-010)
        s2 = channel.connect(sock_path)
        s2.sendall(b'{"action": "nonsense"}\n{"v": 2, "type": "ping", "id": "p"}\n')
        data = s2.recv(4096)
        self.assertTrue(data)
        reply2 = json.loads(data.decode().strip().split("\n")[-1])
        self.assertTrue(reply2.get("ok"))
        s2.close()

        # `redetect.result` was never sent by an extension and is gone;
        # it now gets an unknown-type error and changes nothing
        nonce = app.ask_redetect(job.id, lambda payload: server.push(payload))
        self.assertIn(nonce, app.redetect_nonces())
        s.sendall((json.dumps({
            "v": 2, "type": "redetect.result", "id": "r1", "nonce": nonce,
            "stream": {"playlistUrl": self.base + "/out.m3u8", "capture": capture},
        }) + "\n").encode())
        reply = json.loads(s.recv(4096).decode().strip().split("\n")[-1])
        self.assertEqual((reply.get("type"), reply.get("code")), ("error", "unknown-type"))
        self.assertIn(nonce, app.redetect_nonces())
        s.close()

        server.stop()
        window.hide()
        qt.processEvents()


if __name__ == "__main__":
    unittest.main()
