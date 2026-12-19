"""A fast cut must never be SHORTER than the requested range.

Fast mode copies whole segments (no re-encode), so it can only start at a
segment boundary: it must not trim with -ss/-t (which leaves the audio cut to
length while the video can only start at the next keyframe). The output must
cover the requested [start, end] window with the range only growing outward,
and both streams must start together - with and without a separate audio
rendition. Exact mode keeps frame accuracy.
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

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import cpu_encoder, sandbox_paths  # noqa: E402

from app.store import settings as cfg
from app.media import tools
from app.context import App
from app.hls.capture import Capture
from test_pipeline import GOOD_HEADERS
from helpers import make_engine

SEG = 5.0              # seconds per segment
NSEG = 10              # segments -> 50 s of video
VIDEO = SEG * NSEG
REQ_START, REQ_END = 12.0, 41.0
HAVE_FFMPEG = tools.find_tool("ffmpeg") is not None


class Handler(http.server.BaseHTTPRequestHandler):
    site_dir = "."

    def log_message(self, *a):
        pass

    def do_GET(self):
        path = self.path.split("?")[0]
        if "session=abc" not in self.headers.get("Cookie", ""):
            self.send_response(403)
            self.end_headers()
            self.wfile.write(b"no session")
            return
        full = os.path.join(self.site_dir, os.path.basename(path))
        if not os.path.isfile(full):
            self.send_response(404)
            self.end_headers()
            return
        with open(full, "rb") as f:
            body = f.read()
        ctype = ("application/vnd.apple.mpegurl" if path.endswith(".m3u8")
                 else "video/mp4")
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def build_site(work: str, with_audio: bool) -> str:
    site = os.path.join(work, "site")
    os.makedirs(site, exist_ok=True)
    common = ["-g", "75", "-keyint_min", "75", "-sc_threshold", "0",
              "-hls_time", str(int(SEG)), "-hls_list_size", "0",
              "-hls_segment_type", "fmp4"]
    if with_audio:
        # a master with a separate audio rendition in its own group
        tools.run(["-y", "-f", "lavfi", "-i",
                   f"testsrc2=size=320x240:rate=15:duration={int(VIDEO)}",
                   "-c:v", "libx264", "-preset", "ultrafast", *common,
                   "-hls_fmp4_init_filename", "init-v.mp4",
                   "-hls_segment_filename", "v-%d.m4s", "v.m3u8"],
                  timeout=240, cwd=site)
        tools.run(["-y", "-f", "lavfi", "-i",
                   f"sine=frequency=330:sample_rate=44100:duration={int(VIDEO)}",
                   "-c:a", "aac", *common,
                   "-hls_fmp4_init_filename", "init-a.mp4",
                   "-hls_segment_filename", "a-%d.m4s", "a.m3u8"],
                  timeout=240, cwd=site)
        master = ["#EXTM3U",
                  f'#EXT-X-STREAM-INF:BANDWIDTH=900000,RESOLUTION=320x240,AUDIO="aud"',
                  "v.m3u8",
                  '#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="English",'
                  'DEFAULT=YES,URI="a.m3u8"']
        with open(os.path.join(site, "master.m3u8"), "w") as f:
            f.write("\n".join(master) + "\n")
    else:
        # video only, single media playlist
        tools.run(["-y", "-f", "lavfi", "-i",
                   f"testsrc2=size=320x240:rate=15:duration={int(VIDEO)}",
                   "-c:v", "libx264", "-preset", "ultrafast", *common,
                   "-hls_fmp4_init_filename", "init.mp4",
                   "-hls_segment_filename", "seg-%d.m4s", "out.m3u8"],
                  timeout=240, cwd=site)
    return site


def listed_starts(path: str) -> list[float]:
    text = open(path).read()
    out, t = [], 0.0
    for d in [float(x) for x in re.findall(r"#EXTINF:([\d.]+),", text)]:
        out.append(t)
        t += d
    return out


def listed_duration(path: str) -> float:
    text = open(path).read()
    return sum(float(x) for x in re.findall(r"#EXTINF:([\d.]+),", text))


def ffprobe(path, which, field) -> float:
    out = _probe(path, which, f"stream={field}")
    try:
        return float(out)
    except ValueError:
        pass
    if field == "duration":
        # MPEG-TS keeps no per-stream duration; some ffprobe builds answer
        # N/A (Windows): the span of the track's own packets
        ends = [(float(pts), float(pts) + (float(dur) if dur not in ("", "N/A") else 0.0))
                for pts, dur, *_ in
                (ln.split(",") for ln in _probe(path, which, "packet=pts_time,duration_time")
                 .splitlines() if ln.count(",") >= 1) if pts not in ("", "N/A")]
        if ends:
            return max(e for _s, e in ends) - min(s for s, _e in ends)
    return -1


def _probe(path, which, entries) -> str:
    ffprobe = tools.find_tool("ffprobe") or tools.find_tool("ffmpeg")
    return subprocess.run(
        [ffprobe, "-v", "error", "-select_streams", f"{which}:0",
         "-show_entries", entries, "-of", "csv=p=0", path],
        capture_output=True, text=True, timeout=180).stdout.strip()


def has_audio(path) -> bool:
    out = subprocess.run([tools.find_tool("ffmpeg"), "-hide_banner", "-i", path],
                         capture_output=True, text=True, timeout=180).stderr
    return "Audio:" in out


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class FastCutNeverShorter(unittest.TestCase):
    def _run(self, with_audio: bool, exact: bool = False):
        work = tempfile.mkdtemp(prefix="sg-cut-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        site = build_site(work, with_audio)
        handler = type("H", (Handler,), {"site_dir": site})
        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.shutdown)

        sandbox_paths(self, cache=work, db=os.path.join(work, "t.db"), settings=os.path.join(work, "s.json"))
        engine, _ = make_engine(self, work)
        cap = Capture(headers=dict(GOOD_HEADERS), user_agent="FF", captured_at=1,
                      origin_host="127.0.0.1")
        playlist = f"{base}/master.m3u8" if with_audio else f"{base}/out.m3u8"
        job = App.__new__(App).create_job(
            stream_url=playlist, capture=cap, mode="range",
            start=REQ_START, end=REQ_END, exact=exact, quality="",
            title="Cut", filename_base="Cut [12-41]",
            out_dir=os.path.join(work, "out"), page_url="https://page.test/x",
            is_master=with_audio)
        os.makedirs(os.path.join(work, "out"), exist_ok=True)
        engine.submit(job)
        end = time.time() + 400
        while time.time() < end:
            if job.state in ("done", "failed", "cancelled"):
                break
            time.sleep(0.05)
        self.assertEqual(job.state, "done", f"{job.state}: {job.error}")
        media_playlist = os.path.join(site, "v.m3u8" if with_audio else "out.m3u8")
        return job, site, media_playlist

    def _assert_covers(self, job, site, playlist):
        """playlist is the on-disk media-playlist path for the video track."""
        path = job.path
        self.assertTrue(os.path.isfile(path), path)
        vdur = ffprobe(path, "v", "duration")
        # never shorter than the request
        self.assertGreaterEqual(
            vdur, (REQ_END - REQ_START) - 1.0,
            f"fast cut is SHORTER than requested ({vdur:.2f}s < {REQ_END - REQ_START}s)")
        # never longer than the whole stream
        self.assertLessEqual(vdur, listed_duration(playlist) + 2.0)
        # both streams start together
        av, aa = ffprobe(path, "v", "start_time"), ffprobe(path, "a", "start_time")
        if aa >= 0:
            self.assertLessEqual(abs(av - aa), 0.15,
                                 f"audio starts at {aa}s, video at {av}s")

    def test_fast_cut_video_only(self):
        job, site, playlist = self._run(with_audio=False)
        self._assert_covers(job, site, playlist)

    def test_fast_cut_with_separate_audio(self):
        job, site, playlist = self._run(with_audio=True)
        self.assertTrue(has_audio(job.path), "the audio rendition went missing")
        self._assert_covers(job, site, playlist)

    def test_range_column_and_filename_show_the_saved_range(self):
        job, site, playlist = self._run(with_audio=False)
        # 12-41 with 5s segments -> the saved range is 10.0-45.0
        shown = job.display_range()
        self.assertTrue(shown.startswith("10:00") or "10" in shown, shown)
        self.assertIn("45", shown)
        self.assertIn("[", os.path.basename(job.path),
                      "the file name must carry the saved range")
        name = os.path.basename(job.path)
        self.assertIn("10", name)
        self.assertIn("45", name)

    def test_exact_cut_is_still_frame_accurate(self):
        cpu_encoder(self)           # the exact cut needs an encoder
        job, site, playlist = self._run(with_audio=True, exact=True)
        path = job.path
        self.assertTrue(has_audio(job.path), "the audio rendition went missing")
        vdur = ffprobe(path, "v", "duration")
        self.assertAlmostEqual(vdur, REQ_END - REQ_START, delta=1.0,
                               msg="exact cut must stay frame-accurate")
        av, aa = ffprobe(path, "v", "start_time"), ffprobe(path, "a", "start_time")
        self.assertLessEqual(abs(av - aa), 0.15,
                             f"audio starts at {aa}s, video at {av}s")


class NoAudioTrackNoteTest(unittest.TestCase):
    """A finished file without audio must say so on the job row."""

    def _run(self):
        work = tempfile.mkdtemp(prefix="sg-noa-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        site = build_site(work, with_audio=False)      # video only by design
        handler = type("H", (Handler,), {"site_dir": site})
        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.shutdown)

        sandbox_paths(self, cache=work, db=os.path.join(work, "t.db"), settings=os.path.join(work, "s.json"))
        engine, _ = make_engine(self, work)
        cap = Capture(headers=dict(GOOD_HEADERS), user_agent="FF", captured_at=1,
                      origin_host="127.0.0.1")
        job = App.__new__(App).create_job(
            stream_url=f"{base}/out.m3u8", capture=cap, mode="full",
            start=None, end=None, exact=False, quality="", title="NoAudio",
            filename_base="NoAudio", out_dir=os.path.join(work, "out"),
            page_url="https://page.test/x", is_master=False)
        os.makedirs(os.path.join(work, "out"), exist_ok=True)
        engine.submit(job)
        end = time.time() + 400
        while time.time() < end:
            if job.state in ("done", "failed", "cancelled"):
                break
            time.sleep(0.05)
        return job

    def test_row_says_no_audio_track(self):
        job = self._run()
        self.assertEqual(job.state, "done", job.error)
        self.assertFalse(has_audio(job.path), "the fixture should have no audio")
        self.assertIn("No audio track in this file", job.note)

    def test_row_stays_quiet_when_audio_is_present(self):
        # a job WITH audio must not carry the note
        work = tempfile.mkdtemp(prefix="sg-hasa-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        site = build_site(work, with_audio=True)
        handler = type("H", (Handler,), {"site_dir": site})
        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.shutdown)

        sandbox_paths(self, cache=work, db=os.path.join(work, "t.db"), settings=os.path.join(work, "s.json"))
        engine, _ = make_engine(self, work)
        cap = Capture(headers=dict(GOOD_HEADERS), user_agent="FF", captured_at=1,
                      origin_host="127.0.0.1")
        job = App.__new__(App).create_job(
            stream_url=f"{base}/master.m3u8", capture=cap, mode="full",
            start=None, end=None, exact=False, quality="", title="HasAudio",
            filename_base="HasAudio", out_dir=os.path.join(work, "out"),
            page_url="https://page.test/x", is_master=True)
        os.makedirs(os.path.join(work, "out"), exist_ok=True)
        engine.submit(job)
        end = time.time() + 400
        while time.time() < end:
            if job.state in ("done", "failed", "cancelled"):
                break
            time.sleep(0.05)
        self.assertEqual(job.state, "done", job.error)
        self.assertTrue(has_audio(job.path))
        self.assertNotIn("No audio track", job.note or "")


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class RangeEdgeCases(unittest.TestCase):
    """Cuts: every range shape through the real engine path."""

    def _run_range(self, start, end, with_audio=True, exact=False):
        work = tempfile.mkdtemp(prefix="sg-edge-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        site = build_site(work, with_audio)
        handler = type("H", (Handler,), {"site_dir": site})
        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.shutdown)

        sandbox_paths(self, cache=work, db=os.path.join(work, "t.db"), settings=os.path.join(work, "s.json"))
        engine, _ = make_engine(self, work)
        cap = Capture(headers=dict(GOOD_HEADERS), user_agent="FF", captured_at=1,
                      origin_host="127.0.0.1")
        playlist = f"{base}/master.m3u8" if with_audio else f"{base}/out.m3u8"
        job = App.__new__(App).create_job(
            stream_url=playlist, capture=cap, mode="range",
            start=start, end=end, exact=exact, quality="",
            title="Edge", filename_base="Edge",
            out_dir=os.path.join(work, "out"), page_url="https://page.test/x",
            is_master=with_audio)
        os.makedirs(os.path.join(work, "out"), exist_ok=True)
        engine.submit(job)
        end_t = time.time() + 400
        while time.time() < end_t:
            if job.state in ("done", "failed", "cancelled"):
                break
            time.sleep(0.05)
        self.assertEqual(job.state, "done", f"{job.state}: {job.error}")
        return job

    def _assertcovers(self, job, start, end, tol=1.0):
        span = end - start
        vdur = ffprobe(job.path, "v", "duration")
        self.assertGreaterEqual(
            vdur, span - tol,
            f"fast cut is SHORTER than requested ({vdur:.2f}s < {span}s)")

    def test_start_zero(self):
        job = self._run_range(0.0, 41.0)
        self._assertcovers(job, 0.0, 41.0)
        self.assertTrue(has_audio(job.path))

    def test_end_beyond_the_duration(self):
        job = self._run_range(12.0, 999.0)
        # clamped to the whole stream: the full content, never an error
        vdur = ffprobe(job.path, "v", "duration")
        self.assertGreaterEqual(vdur, 29.0,
                                f"clamping to the full stream lost content ({vdur:.2f}s)")

    def test_start_inside_the_first_segment(self):
        job = self._run_range(2.0, 41.0)
        self._assertcovers(job, 2.0, 41.0)

    def test_end_exactly_on_a_boundary(self):
        job = self._run_range(12.0, 40.0)
        self._assertcovers(job, 12.0, 40.0)

    def test_one_second_range(self):
        job = self._run_range(20.0, 21.0)
        vdur = ffprobe(job.path, "v", "duration")
        self.assertGreaterEqual(vdur, 1.0 - 1.0)
        # whole covering segments, so much longer than a second
        self.assertGreaterEqual(vdur, 4.0)

    def test_range_at_the_short_tail(self):
        # the last segment is shorter than the rest (unequal durations)
        job = self._run_range(44.0, 49.0)
        self._assertcovers(job, 44.0, 49.0)

    def test_exact_edges(self):
        cpu_encoder(self)
        job = self._run_range(12.0, 41.0, exact=True)
        vdur = ffprobe(job.path, "v", "duration")
        self.assertAlmostEqual(vdur, 29.0, delta=1.0)


def build_ts_site(work: str) -> str:
    """The same shape over MPEG-TS segments, not fMP4."""
    site = os.path.join(work, "ts-site")
    os.makedirs(site, exist_ok=True)
    tools.run(["-y", "-f", "lavfi", "-i",
               f"testsrc2=size=320x240:rate=15:duration={int(VIDEO)}",
               "-f", "lavfi", "-i",
               f"sine=frequency=330:sample_rate=44100:duration={int(VIDEO)}",
               "-c:v", "libx264", "-preset", "ultrafast",
               "-g", "75", "-keyint_min", "75", "-sc_threshold", "0",
               "-c:a", "aac",
               "-f", "hls", "-hls_time", str(int(SEG)), "-hls_list_size", "0",
               "-hls_segment_filename", "seg-%d.ts", "out.m3u8"],
              timeout=240, cwd=site)
    return site


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class TsContainerCutTest(unittest.TestCase):
    def test_fast_cut_over_ts_segments(self):
        work = tempfile.mkdtemp(prefix="sg-ts-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        site = build_ts_site(work)
        handler = type("H", (Handler,), {"site_dir": site})
        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.shutdown)

        sandbox_paths(self, cache=work, db=os.path.join(work, "t.db"), settings=os.path.join(work, "s.json"))
        engine, _ = make_engine(self, work)
        cap = Capture(headers=dict(GOOD_HEADERS), user_agent="FF", captured_at=1,
                      origin_host="127.0.0.1")
        job = App.__new__(App).create_job(
            stream_url=f"{base}/out.m3u8", capture=cap, mode="range",
            start=REQ_START, end=REQ_END, exact=False, quality="",
            title="TsCut", filename_base="TsCut",
            out_dir=os.path.join(work, "out"), page_url="https://page.test/x",
            is_master=False)
        os.makedirs(os.path.join(work, "out"), exist_ok=True)
        engine.submit(job)
        end = time.time() + 400
        while time.time() < end:
            if job.state in ("done", "failed", "cancelled"):
                break
            time.sleep(0.05)
        self.assertEqual(job.state, "done", f"{job.state}: {job.error}")
        vdur = ffprobe(job.path, "v", "duration")
        self.assertGreaterEqual(vdur, (REQ_END - REQ_START) - 1.0,
                                _probe(job.path, "v", "stream=duration:format=duration"))
        self.assertTrue(has_audio(job.path), "the TS audio went missing")



class FfprobeHelperTest(unittest.TestCase):
    """On Windows the TS cut's video length read as -1, i.e. the
    stream gave no number (MPEG-TS keeps no per-stream duration and some
    ffprobe builds answer N/A). Then the length comes from the packets."""

    def test_no_stream_duration_falls_back_to_the_packets(self):
        from unittest import mock

        answers = {"stream=duration": "N/A",
                   "packet=pts_time,duration_time": "10.000000,0.066667\n"
                                                    "44.933333,0.066667\n20.0,0.066667\n"}

        def run(cmd, **kw):
            return mock.Mock(stdout=answers[cmd[cmd.index("-show_entries") + 1]])
        with mock.patch.object(subprocess, "run", side_effect=run):
            self.assertAlmostEqual(ffprobe("x.ts", "v", "duration"), 35.0, places=3)
            answers["packet=pts_time,duration_time"] = "10.0,N/A\n45.0,N/A\n"   # TS packets often
            self.assertAlmostEqual(ffprobe("x.ts", "v", "duration"), 35.0, places=3)
            answers["packet=pts_time,duration_time"] = ""
            self.assertEqual(ffprobe("x.ts", "v", "duration"), -1)

if __name__ == "__main__":
    unittest.main()
