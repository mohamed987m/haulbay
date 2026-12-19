"""A stream job's plan, fetch and save lines
(logger "app.diag"), through the real engine against a localhost stream.
Numbers and fixed words only: every line survives the report scrub."""

import os
import re
import shutil
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.context import App  # noqa: E402
from app.core import states  # noqa: E402
from app.media import tools  # noqa: E402
from app.store import settings as cfg  # noqa: E402
from app.support.report import scrub_report  # noqa: E402
from fixtures.signed_hls import SignedHlsSite, build_content  # noqa: E402
from helpers import make_engine  # noqa: E402
from test_pipeline import wait_for  # noqa: E402
from test_size_record import capture_for  # noqa: E402

HAVE_FFMPEG = tools.find_tool("ffmpeg") is not None
TITLE = "Run lines page title"
NAME = "Run lines typed name"


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg is needed for the pipeline")
class RunLineTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.work = tempfile.mkdtemp(prefix="sg-runlines-")
        cls.content = build_content(cls.work, seconds=20, seg=2)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.work, ignore_errors=True)

    def setUp(self):
        self.run_dir = tempfile.mkdtemp(dir=self.work, prefix="run-")
        self.settings = cfg.Settings(output_dir=os.path.join(self.run_dir, "out"),
                                     remember_cookies=True, concurrency=2)
        self.engine, _ = make_engine(self, self.run_dir, settings=self.settings)
        self.addCleanup(self.engine.history.close)

    def site(self, **kw):
        site = SignedHlsSite(self.content, **kw).start()
        self.addCleanup(site.stop)
        return site

    def job(self, site, mode="full", start=None, end=None):
        return App.__new__(App).create_job(
            stream_url=site.master_url, capture=capture_for(site),
            mode=mode, start=start, end=end, exact=False, quality="",
            title=TITLE, filename_base=NAME, out_dir=self.settings.output_dir,
            page_url=site.page_url, is_master=True,
            tab_playlists=[(site.playlist_origin + "/hop/a/en", 9)])

    def run_job(self, job):
        with self.assertLogs("app.diag", "INFO") as logs:
            self.engine.submit(job)
            self.assertTrue(wait_for(lambda: job.state in ("done", "failed"), 120))
        return logs

    def lines(self, logs, kind):
        got = [r.getMessage() for r in logs.records if f": {kind} " in r.getMessage()]
        for line in got:
            for word in ("http", "127.0.0.1", "localhost", "/seg", ".mp4", TITLE, NAME,
                         self.run_dir):
                self.assertNotIn(word, line)
            self.assertEqual(scrub_report(line, home="/home" + "/fakeuser", user="fakeuser",
                                          computer="fakebox"), line)
        return got

    # F3 ------------------------------------------------------------------

    def test_the_plan_line_says_the_list_the_parts_and_the_breaks(self):
        site = self.site()
        real = site.media_text

        def with_a_break(track):     # an ad break before the third video part
            text = real(track)
            if track != "v":
                return text
            at = [m.start() for m in re.finditer("#EXTINF:", text)][2]
            return text[:at] + "#EXT-X-DISCONTINUITY\n" + text[at:]
        with mock.patch.object(site, "media_text", with_a_break):
            job = self.job(site)
            job.stream.duration = 19.5          # what the Download window measured
            logs = self.run_job(job)
        self.assertEqual(job.state, states.DONE, job.error)
        v, a = len(site.tracks["v"]), len(site.tracks["a"])
        seconds = sum(d for d, _n in site.tracks["v"])
        (line,) = self.lines(logs, "plan")
        self.assertRegex(line, rf"^diag job {job.id}: plan list=master type=VOD "
                               rf"height=\d+ rule=highest parts v={v}/{v} a={a}/{a} "
                               rf"duration={seconds:.1f} start_duration=19\.5 "
                               r"discontinuities=1 kept=0 mode=full$")

    def test_a_range_plan_says_the_parts_it_takes_of_the_list(self):
        site = self.site()
        job = self.job(site, mode="range", start=0.0, end=5.0)
        logs = self.run_job(job)
        self.assertEqual(job.state, states.DONE, job.error)
        v = len(site.tracks["v"])
        (line,) = self.lines(logs, "plan")
        self.assertRegex(line, rf" parts v=[1-4]/{v} a=[1-4]/\d+ duration=[0-9.]+ "
                               r"start_duration=none discontinuities=0 kept=0 mode=range$")

    # F4 ------------------------------------------------------------------

    def test_the_fetch_line_counts_the_parts_and_their_first_bytes(self):
        site = self.site()
        job = self.job(site)
        logs = self.run_job(job)
        self.assertEqual(job.state, states.DONE, job.error)
        parts = len(site.tracks["v"]) + len(site.tracks["a"])
        (line,) = self.lines(logs, "fetch")
        # the fixture's parts are fMP4, with one init section per track
        self.assertEqual(line, f"diag job {job.id}: fetch done={parts}/{parts} retried=0 "
                               f"attempts=0 codes=none stopped=no starts ts=0 fmp4={parts + 2} "
                               "audio=0 image=0 html=0 other=0")

    def test_the_fetch_line_names_why_parts_were_tried_again(self):
        import requests
        from app.hls import segments
        site = self.site()
        job = self.job(site)
        real, failed = segments.download_segment, []

        def flaky(url, *a, **k):
            name = url.split("?")[0].rsplit("/", 1)[1]
            if name in failed or len(failed) >= 3 or name.startswith("init-"):
                return real(url, *a, **k)
            failed.append(name)
            if len(failed) == 1:
                busy = requests.Response()
                busy.status_code = 429
                raise requests.RequestException("retryable status 429", response=busy)
            raise (requests.Timeout if len(failed) == 2 else
                   requests.exceptions.ChunkedEncodingError)(f"part {url}")
        with mock.patch.object(segments, "download_segment", flaky):
            logs = self.run_job(job)
        self.assertEqual(job.state, states.DONE, job.error)
        (line,) = self.lines(logs, "fetch")
        self.assertIn(" retried=3 attempts=3 codes=429:1,cut:1,timeout:1 stopped=no ", line)

    def test_a_stopped_fetch_still_writes_its_line(self):
        from app.core import lifecycle
        site = self.site(segment_delay=0.25)
        with self.assertLogs("app.diag", "INFO") as logs:
            job = self.engine.submit(self.job(site))
            self.assertTrue(wait_for(lambda: job.segments_total and
                                     job.segments_done >= 0.3 * job.segments_total, 60))
            lifecycle.shutdown(self.engine, deadline=3.0)
        (line,) = self.lines(logs, "fetch")
        self.assertRegex(line, r" fetch done=(\d+)/(\d+) .* stopped=yes starts ")
        done, total = map(int, re.search(r"done=(\d+)/(\d+)", line).groups())
        self.assertLess(done, total)

    def test_a_busy_answer_keeps_its_status_for_the_retry(self):
        # segments: a 429 is raised with its response, so the fetch line can say 429
        import http.server
        import threading
        import requests
        from app.hls import segments

        class Busy(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(429)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *a):
                pass
        server = http.server.HTTPServer(("127.0.0.1", 0), Busy)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with self.assertRaises(requests.RequestException) as caught:
            segments.download_segment(f"http://127.0.0.1:{server.server_port}/p", {},
                                      os.path.join(self.run_dir, "p.seg"))
        self.assertEqual(caught.exception.response.status_code, 429)


    # F5 ------------------------------------------------------------------

    def test_the_save_line_says_the_lengths(self):
        site = self.site()
        job = self.job(site)
        logs = self.run_job(job)
        self.assertEqual(job.state, states.DONE, job.error)
        seconds = sum(d for d, _n in site.tracks["v"])
        (line,) = self.lines(logs, "save")
        self.assertRegex(line, rf"^diag job {job.id}: save ffmpeg_errors=0 kinds=none "
                               rf"file video=[0-9.]+ audio=[0-9.]+ expected={seconds:.1f} "
                               r"short_by=-?[01]\.\d$")
        (record,) = [r for r in logs.records if ": save " in r.getMessage()]
        self.assertEqual(record.levelname, "INFO")

    def test_ffmpeg_complaints_on_a_good_save_are_counted_by_kind(self):
        import types
        from app.platform import spawn
        said = ("Non-monotonous DTS in output stream 0:1; previous: 5, current: 4; "
                "changing to 6. This may result in incorrect timestamps in the output file.",
                "Invalid data found when processing input",
                f"could not open {self.run_dir}/secret-name.mp4")
        talk = ("import subprocess, sys; sys.stderr.write(" + repr("\n".join(said) + "\n")
                + "); sys.exit(subprocess.call(sys.argv[1:]))")
        chatty = types.SimpleNamespace(
            low_priority=lambda cmd: [sys.executable, "-c", talk] + spawn.low_priority(cmd),
            popen_kwargs=spawn.popen_kwargs, frozen=spawn.frozen)    # Windows asks it
        site = self.site()
        job = self.job(site)
        with mock.patch.object(tools, "spawn", chatty):
            logs = self.run_job(job)
        self.assertEqual(job.state, states.DONE, job.error)
        (line,) = self.lines(logs, "save")
        self.assertNotIn("secret", line)
        runs = int(re.search(r"ffmpeg_errors=(\d+) ", line).group(1)) // 3
        self.assertGreaterEqual(runs, 1)
        self.assertIn(f" ffmpeg_errors={3 * runs} kinds=invalid-data:{runs},other:{runs},"
                      f"timestamps:{runs} file ", line)

    def test_a_file_much_shorter_than_planned_is_a_warning(self):
        from app.media import contents
        real = contents.probe_audio_state

        def short(path):
            state = real(path)
            state["video_duration"] = state["video_duration"] - 5.0
            return state
        site = self.site()
        job = self.job(site)
        with mock.patch.object(contents, "probe_audio_state", short):
            logs = self.run_job(job)
        (record,) = [r for r in logs.records if ": save " in r.getMessage()]
        self.assertEqual(record.levelname, "WARNING")
        self.assertRegex(record.getMessage(), r" short_by=[5-6]\.\d$")


    # more checks ----------------------------------------------------

    def test_a_failing_diagnosis_never_fails_the_download(self):
        import requests
        from app.core import diag
        from app.hls import segments
        site = self.site()
        job = self.job(site)
        real, failed = segments.download_segment, []

        def flaky(url, *a, **k):
            if not failed and "init-" not in url:
                failed.append(url)
                raise requests.ConnectionError("cut")
            return real(url, *a, **k)

        def broken(*a, **k):
            raise RuntimeError("a diagnosis bug")
        with mock.patch.object(segments, "download_segment", flaky), \
                mock.patch.object(diag, "fetch_retry", broken), \
                mock.patch.object(diag, "save_begin", broken):
            self.run_job(job)
        self.assertEqual(job.state, states.DONE, job.error)

    def test_a_fast_range_expects_its_whole_parts(self):
        site = self.site()
        job = self.job(site, mode="range", start=0.0, end=5.0)
        logs = self.run_job(job)
        self.assertEqual(job.state, states.DONE, job.error)
        (line,) = self.lines(logs, "save")
        first, last = job.saved_range
        self.assertIn(f" expected={last - first:.1f} ", line)

    def test_a_refused_part_ends_the_fetch_with_its_line(self):
        import requests
        from app.hls import segments

        def refused(*a, **k):
            gone = requests.Response()
            gone.status_code = 404
            raise requests.HTTPError("404", response=gone)
        site = self.site()
        job = self.job(site)
        with mock.patch.object(segments, "download_segment", refused):
            logs = self.run_job(job)
        self.assertEqual(job.state, states.FAILED)
        (line,) = self.lines(logs, "fetch")
        self.assertRegex(line, r" fetch done=0/\d+ retried=0 attempts=0 codes=none stopped=no ")


class KindsTest(unittest.TestCase):
    def test_why_a_try_failed_and_what_ffmpeg_said(self):
        import types
        import requests
        from app.core import diag
        job = types.SimpleNamespace(run_diag=None)
        diag.fetch_begin(job)
        task = types.SimpleNamespace(out_path="p")
        for error in (requests.ConnectionError("c"), requests.RequestException("o"),
                      requests.exceptions.ChunkedEncodingError("x")):
            diag.fetch_retry(job, task, error, None)
        self.assertEqual(dict(job.run_diag["codes"]), {"connection": 1, "other": 1, "cut": 1})
        self.assertEqual(dict(diag.error_kinds(["Error while decoding stream #0:0", "",
                                                "Packet corrupt (stream = 1)"])),
                         {"corrupt": 2})


class StartKindTest(unittest.TestCase):
    def test_each_first_bytes_kind(self):
        from app.core import diag
        cases = {b"\x47\x40\x00\x10": "ts", b"\x00\x00\x00\x18ftypiso6": "fmp4",
                 b"\x00\x00\x00\x18stypmsdh": "fmp4", b"\x00\x00\x01\x00moof": "fmp4",
                 b"ID3\x04\x00": "audio", b"\xff\xf1\x50\x80": "audio",
                 b"\x89PNG\r\n\x1a\n": "image", b"\xff\xd8\xff\xe0": "image",
                 b"GIF89a": "image", b"  <html>": "html", b"": "other",
                 b"\x00\x01\x02\x03\x04\x05\x06\x07": "other"}
        for head, kind in cases.items():
            self.assertEqual(diag.start_kind(head), kind, head)


if __name__ == "__main__":
    unittest.main()
