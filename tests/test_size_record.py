"""The per-job size record.

Every HLS download leaves `<state>/sizes/<job id>.json` (folder 0700, file
0600, written atomically): the kind, the container, the tracks (part count,
summed durations, byte ranges, EXT-X-BITRATE), the declared rates, the
sampled part positions and sizes, every shown total with its seconds since
the run started and its quality code, the parts total and the final file
size. It never holds a URL, host, path or title. The newest 200 are kept;
the record survives a restart (a Continue appends a second run). The
`--size-report` command prints a plain summary of the last 20, without
names. The real SignedHlsSite and engine; units for the store and report."""

import json
import re
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests.platform_skips import assert_mode  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.context import App  # noqa: E402
from app.core import lifecycle, size_record, states  # noqa: E402
from app.hls import playlist  # noqa: E402
from app.hls import size as hls_size  # noqa: E402
from app.hls.capture import Capture  # noqa: E402
from app.media import tools  # noqa: E402
from app.platform import paths  # noqa: E402
from app.store import settings as cfg  # noqa: E402


_was_enabled = size_record.ENABLED


def setUpModule():
    # these tests check how a record is written: detailed logs on
    size_record.ENABLED = True


def tearDownModule():
    size_record.ENABLED = _was_enabled
from fixtures.signed_hls import SignedHlsSite, build_content  # noqa: E402
from helpers import make_engine, sandbox_paths, sandboxed_xdg  # noqa: E402
from test_pipeline import wait_for  # noqa: E402

HAVE_FFMPEG = tools.find_tool("ffmpeg") is not None
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TITLE = "Record page title"
NAME = "Record typed name"


class FakeClock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def sample_tracks():
    return {"v": hls_size.TrackSizes(count=30, samples=[1000, 1100, 900],
                                     init=0, positions=[0, 29, 14]),
            "a": hls_size.TrackSizes(count=30, samples=[200, 210],
                                     init=0, positions=[0, 29])}


TRACKS = [{"name": "v", "container": "ts", "parts": 30, "seconds": 60.0,
           "byte_ranges": False, "bitrate_tag": False},
          {"name": "a", "container": "ts", "parts": 30, "seconds": 60.0,
           "byte_ranges": False, "bitrate_tag": False}]


class RecordStoreTest(unittest.TestCase):
    def setUp(self):
        self.paths = sandbox_paths(self)

    def folder(self):
        return Path(self.paths["state"]) / "logs" / "sizes"

    def test_the_record_is_private_and_holds_the_plan(self):
        clock = FakeClock()
        rec = size_record.open_for(7, kind="hls", clock=clock)
        rec.plan(TRACKS, bandwidth=5_000_000, average_bandwidth=2_000_000,
                 mode="full")
        rec.samples(sample_tracks())
        clock.now += 2.5
        rec.shown(123_456, hls_size.SAMPLED)
        rec.save()
        path = self.folder() / "7.json"
        assert_mode(self, self.folder(), 0o700)
        assert_mode(self, path, 0o600)
        data = json.loads(path.read_text())
        self.assertEqual(data["version"], size_record.VERSION)
        self.assertEqual(data["kind"], "hls")
        self.assertEqual(data["container"], "ts")
        self.assertEqual(data["mode"], "full")
        self.assertEqual(data["declared"], {"bandwidth": 5_000_000,
                                            "average_bandwidth": 2_000_000})
        self.assertEqual([t["parts"] for t in data["tracks"]], [30, 30])
        self.assertEqual(data["samples"]["v"], [[0, 1000], [29, 1100], [14, 900]])
        self.assertEqual(data["shown"], [[1, 2.5, 123_456, hls_size.SAMPLED]])
        self.assertEqual(list(self.folder().glob(".tmp-*")), [])

    def test_shown_totals_are_saved_at_most_every_few_seconds(self):
        clock = FakeClock()
        rec = size_record.open_for(8, clock=clock)
        rec.plan(TRACKS, bandwidth=None, average_bandwidth=None, mode="full")
        rec.save()
        path = self.folder() / "8.json"
        rec.shown(10, hls_size.SAMPLED)
        clock.now += 0.5
        rec.shown(11, hls_size.SAMPLED)
        self.assertEqual(json.loads(path.read_text())["shown"], [[1, 0.0, 10, 2]])
        clock.now += size_record.SAVE_EVERY
        rec.shown(12, hls_size.MEASURED)
        self.assertEqual(len(json.loads(path.read_text())["shown"]), 3)

    def test_a_second_run_appends_to_the_kept_record(self):
        clock = FakeClock()
        rec = size_record.open_for(9, clock=clock)
        rec.plan(TRACKS, bandwidth=None, average_bandwidth=None, mode="full")
        rec.shown(10, hls_size.SAMPLED)
        rec.save()
        again = size_record.open_for(9, clock=clock)
        again.plan(TRACKS, bandwidth=None, average_bandwidth=None, mode="full")
        again.shown(20, hls_size.MEASURED)
        again.finish(parts_total=25, file_size=22)
        data = json.loads((self.folder() / "9.json").read_text())
        self.assertEqual(data["runs"], 2)
        self.assertEqual([row[0] for row in data["shown"]], [1, 2])
        self.assertEqual((data["parts_total"], data["file_size"]), (25, 22))

    def test_an_unreadable_record_starts_over(self):
        self.folder().mkdir(mode=0o700, parents=True, exist_ok=True)
        (self.folder() / "4.json").write_text("{not json")
        rec = size_record.open_for(4)
        rec.save()
        self.assertEqual(json.loads((self.folder() / "4.json").read_text())["runs"], 1)

    def test_only_the_newest_records_are_kept(self):
        self.folder().mkdir(mode=0o700, parents=True, exist_ok=True)
        now = time.time()
        for n in range(size_record.KEEP + 5):
            p = self.folder() / f"{1000 + n}.json"
            p.write_text("{}")
            os.utime(p, (now - 10_000 + n, now - 10_000 + n))
        size_record.open_for(5).save()
        names = sorted(p.name for p in self.folder().glob("*.json"))
        self.assertEqual(len(names), size_record.KEEP)
        self.assertIn("5.json", names)
        for n in range(6):      # the six oldest went
            self.assertNotIn(f"{1000 + n}.json", names)

    def test_a_failing_save_never_raises(self):
        self.folder().parent.mkdir(parents=True, exist_ok=True)
        self.folder().write_text("a file where the folder should be")
        rec = size_record.open_for(3)
        self.assertFalse(rec.save())
        rec.shown(1, 1)
        rec.finish(parts_total=1, file_size=1)


class ReportTest(unittest.TestCase):
    def test_the_report_summarises_the_last_records_without_names(self):
        sandbox_paths(self)
        clock = FakeClock()
        for job_id, totals in ((1, [100_000, 90_000, 89_000]), (2, [50_000])):
            rec = size_record.open_for(job_id, clock=clock)
            rec.plan(TRACKS, bandwidth=5_000_000, average_bandwidth=None, mode="full")
            rec.samples(sample_tracks())
            for t in totals:
                clock.now += 1
                rec.shown(t, hls_size.SAMPLED)
            rec.finish(parts_total=totals[-1], file_size=totals[-1] - 1000)
        text = size_record.report(size_record.load_recent(20))
        self.assertIn("2 of 2", text)
        self.assertIn("hls ts full", text)
        self.assertIn("video 30 parts", text)
        self.assertIn("drops over 5 %: 1", text)     # 100k -> 90k is -10 %
        self.assertIn("first shown off by +12.4 %", text)
        self.assertNotIn("json", text)

    def test_no_records_says_so(self):
        sandbox_paths(self)
        self.assertEqual(size_record.report(size_record.load_recent(20)),
                         "No size records yet: download a video first.")

    def test_the_command_prints_the_report(self):
        with sandboxed_xdg():
            state = os.environ["XDG_STATE_HOME"]
            out = subprocess.run(
                [sys.executable, "-m", "app.main", "--size-report"], cwd=ROOT,
                capture_output=True, text=True, timeout=60,
                env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("No size records yet", out.stdout)
        made = [str(p) for p in Path(state).rglob("sizes")]
        self.assertEqual(made, [], "the report must write nothing")


class HardeningTest(unittest.TestCase):
    """A record must never fail or slow a download, and a
    record must describe one stream."""

    def setUp(self):
        self.paths = sandbox_paths(self)
        self.folder = Path(self.paths["state"]) / "logs" / "sizes"
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)

    def test_an_incomplete_or_odd_record_never_raises(self):
        bad = ['{"version": 1}',
               '{"version": 1, "runs": "x", "shown": "y", "samples": 3, "tracks": 5}',
               '{"version": 1, "shown": [["x"]], "declared": []}']
        for n, text in enumerate(bad, 1):
            with self.subTest(text=text):
                (self.folder / f"{n}.json").write_text(text)
                rec = size_record.open_for(n)
                rec.plan(TRACKS, bandwidth=1, average_bandwidth=None, mode="full")
                rec.samples(sample_tracks())
                rec.shown(10, 2)
                rec.finish(parts_total=10, file_size=9)
                self.assertTrue(rec.save())
                data = json.loads((self.folder / f"{n}.json").read_text())
                self.assertIsInstance(data["runs"], int)
                self.assertEqual(data["shown"][-1][2:], [10, 2])
        # and the report reads them all without raising
        self.assertIn("3 of 3", size_record.report(size_record.load_recent(20)))

    def test_the_engine_glue_never_raises(self):
        from types import SimpleNamespace

        class Broken:
            def __getattr__(self, name):
                raise RuntimeError("broken record")

        job = SimpleNamespace(id=1, size_record=Broken(), size_sample=None,
                              size_progress={"v": "bad"}, size_estimate=5,
                              size_quality=2, mode="full")
        size_record.note_samples(job)
        size_record.note_shown(job, 10, 2)
        size_record.note_end(job)
        size_record.note_finish(job, 10)
        size_record.begin(job, [("v", None)], {}, [], [], None)   # bad plan

    def test_a_different_stream_starts_the_record_again(self):
        rec = size_record.open_for(6)
        rec.plan(TRACKS, bandwidth=1, average_bandwidth=None, mode="full")
        rec.samples(sample_tracks())
        rec.shown(10, 2)
        rec.finish(parts_total=10, file_size=9)
        other = [dict(TRACKS[0], parts=12)]
        again = size_record.open_for(6)
        again.plan(other, bandwidth=1, average_bandwidth=None, mode="full")
        data = again.data
        self.assertEqual(data["tracks"], other)
        self.assertEqual((data["samples"], data["shown"]), ({}, []))
        self.assertEqual((data["parts_total"], data["file_size"]), (None, None))
        self.assertEqual(data["restarts"], 1)
        same = size_record.open_for(6)
        same.plan(other, bandwidth=1, average_bandwidth=None, mode="full")
        self.assertEqual(same.data["restarts"], 1, "the same stream continues")

    def test_a_record_keeps_the_folder_it_was_opened_in(self):
        rec = size_record.open_for(10)
        rec.save()
        other = sandbox_paths(self)           # the paths change under it
        rec.shown(5, 2)
        rec.save()
        self.assertTrue((self.folder / "10.json").is_file())
        self.assertEqual(json.loads((self.folder / "10.json").read_text())["shown"][-1][2], 5)
        self.assertFalse((Path(other["state"]) / "logs" / "sizes").exists())

    def test_an_unchanged_total_is_not_repeated(self):
        rec = size_record.open_for(7, clock=FakeClock())
        for total in (10, 10, 11, 11, 10):
            rec.shown(total, 2)
        rec.shown(10, 3)
        self.assertEqual([r[2:] for r in rec.data["shown"]],
                         [[10, 2], [11, 2], [10, 2], [10, 3]])

    def test_a_long_download_is_thinned_not_cut(self):
        clock = FakeClock()
        rec = size_record.open_for(8, clock=clock)
        for n in range(size_record.MAX_SHOWN * 3):
            clock.now += 1
            rec.shown(1000 + n, 2)
        rows = rec.data["shown"]
        self.assertLessEqual(len(rows), size_record.MAX_SHOWN)
        self.assertEqual(rows[0][2], 1000)
        self.assertEqual(rows[-1][2], 1000 + size_record.MAX_SHOWN * 3 - 1)

    def test_parallel_workers_save_once_per_period(self):
        import threading
        from unittest import mock

        clock = FakeClock()
        rec = size_record.open_for(9, clock=clock)
        rec.shown(1, 2)                       # the first total: saved at once
        clock.now += size_record.SAVE_EVERY + 1
        barrier = threading.Barrier(8)
        saves = []
        real = size_record.write_atomic

        def slow_write(*a, **k):
            saves.append(1)
            time.sleep(0.05)
            return real(*a, **k)

        def worker(n):
            barrier.wait()
            rec.shown(100 + n, 2)

        with mock.patch.object(size_record, "write_atomic", slow_write):
            threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(len(saves), 1)


class PlaylistFlagsTest(unittest.TestCase):
    def test_ext_x_bitrate_is_noticed(self):
        text = ("#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXT-X-BITRATE:900\n"
                "#EXTINF:4,\na.ts\n#EXT-X-ENDLIST\n")
        self.assertTrue(playlist.parse_playlist(text, "http://h.invalid/p.m3u8").has_bitrate)
        plain = text.replace("#EXT-X-BITRATE:900\n", "")
        self.assertFalse(playlist.parse_playlist(plain, "http://h.invalid/p.m3u8").has_bitrate)

    def test_track_rows_from_the_playlists(self):
        text = ("#EXTM3U\n#EXT-X-TARGETDURATION:4\n#EXT-X-MAP:URI=\"i.mp4\"\n"
                "#EXTINF:4,\n#EXT-X-BYTERANGE:100@0\nall.mp4\n"
                "#EXTINF:3,\n#EXT-X-BYTERANGE:100\nall.mp4\n#EXT-X-ENDLIST\n")
        pl = playlist.parse_playlist(text, "http://h.invalid/p.m3u8")
        rows = size_record.track_rows([("v", pl)], {"v": [4.0, 3.0]}, {"v": 2})
        self.assertEqual(rows, [{"name": "v", "container": "fmp4", "parts": 2,
                                 "seconds": 7.0, "byte_ranges": True,
                                 "bitrate_tag": False}])

    def test_sample_positions_are_kept(self):
        # the window's measured parts (positions, bytes)
        record = size_record.open_for(3)
        record.samples({"v": hls_size.TrackSizes(12, [130, 106], 0, [3, 6], [])}, None)
        self.assertEqual(record.data["samples"], {"v": [[3, 130], [6, 106]]})


def capture_for(site) -> Capture:
    h = site.capture_headers()
    return Capture(headers=dict(h), user_agent=h["User-Agent"], origin_host="127.0.0.1")


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg is needed for the pipeline")
class EngineRecordTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.work = tempfile.mkdtemp(prefix="sg-record-")
        cls.content = build_content(cls.work, seconds=40, seg=2)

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
        kw.setdefault("variable_sizes", True)
        site = SignedHlsSite(self.content, **kw).start()
        self.addCleanup(site.stop)
        return site

    def job(self, site):
        return App.__new__(App).create_job(
            stream_url=site.master_url, capture=capture_for(site),
            mode="full", start=None, end=None, exact=False, quality="",
            title=TITLE, filename_base=NAME, out_dir=self.settings.output_dir,
            page_url=site.page_url, is_master=True,
            tab_playlists=[(site.playlist_origin + "/hop/a/en", 9)])

    def record(self, job):
        path = Path(paths.state_dir()) / "logs" / "sizes" / f"{job.id}.json"
        self.assertTrue(path.is_file(), "no size record")
        return path, json.loads(path.read_text())

    def assert_no_names(self, path, site):
        text = path.read_text()
        for word in ("http", "127.0.0.1", "localhost", "example", "/watch",
                     "/hop", "master.m3u8", ".ts", TITLE, NAME, "Cookie",
                     self.run_dir):
            self.assertNotIn(word, text)

    def test_a_download_leaves_a_record_without_names(self):
        site = self.site()
        job = self.engine.submit(self.job(site))
        self.assertTrue(wait_for(lambda: job.state in ("done", "failed"), 120))
        self.assertEqual(job.state, states.DONE, job.error)
        path, data = self.record(job)
        self.assert_no_names(path, site)
        assert_mode(self, path, 0o600)
        # the fixture serves fMP4 parts with an init section per track
        self.assertEqual((data["kind"], data["container"], data["mode"]),
                         ("hls", "fmp4", "full"))
        self.assertEqual([t["name"] for t in data["tracks"]], ["v", "a"])
        self.assertEqual(data["tracks"][0]["parts"], len(site.tracks["v"]))
        self.assertAlmostEqual(data["tracks"][0]["seconds"],
                               sum(d for d, _n in site.tracks["v"]), places=2)
        self.assertTrue(data["declared"]["bandwidth"])
        # no window measurement here, so no samples; every
        # downloaded part's size is kept (numbers only)
        self.assertEqual(len(data["parts"]["v"]), len(site.tracks["v"]))
        self.assertTrue(all(isinstance(n, int) and n > 0 for n in data["parts"]["v"]))
        self.assertTrue(data["shown"], "no shown total recorded")
        self.assertTrue(all(len(row) == 4 for row in data["shown"]))
        self.assertEqual(data["parts_total"], site.raw_bytes())
        self.assertEqual(data["file_size"], os.path.getsize(job.path))

    # the size lines, numbers and fixed words only
    def size_lines(self, logs):
        got = {}
        for r in logs.records:
            msg = r.getMessage()
            for kind in ("size plan", "size end"):
                if f": {kind} " in msg:
                    got.setdefault(kind, []).append(msg)
        for line in sum(got.values(), []):
            from app.support.report import scrub_report
            for word in ("http", "127.0.0.1", "localhost", "example", TITLE, NAME):
                self.assertNotIn(word, line)
            self.assertEqual(scrub_report(line, home="/home" + "/fakeuser", user="fakeuser",
                                          computer="fakebox"), line)
        return got

    def test_the_size_lines_say_the_plan_and_the_end(self):
        site = self.site()
        with self.assertLogs("app.diag", "INFO") as logs:
            job = self.engine.submit(self.job(site))
            self.assertTrue(wait_for(lambda: job.state in ("done", "failed"), 120))
        self.assertEqual(job.state, states.DONE, job.error)
        lines = self.size_lines(logs)
        v, a = len(site.tracks["v"]), len(site.tracks["a"])
        self.assertEqual(lines.get("size plan"), [
            f"diag job {job.id}: size plan parts v={v} a={a} known=0 (window=0 kept=0) "
            "encrypted=no start_total=none start_quality=none run=first first_total=none "
            "why=no-parts"])
        (end,) = lines["size end"]

        def mib(n):
            return re.escape(f"{n / 1048576:.1f}MiB")
        self.assertRegex(end, rf"^diag job {job.id}: size end done shown first=[0-9.]+MiB "
                              r"at=\d+% last=[0-9.]+MiB moves=\d+ "
                              rf"parts={mib(site.raw_bytes())} file={mib(os.path.getsize(job.path))} "
                              r"file/parts=[01]\.\d{3} start_said=none$")

    def test_a_stopped_download_says_where_its_size_stood(self):
        site = self.site(segment_delay=0.25)
        with self.assertLogs("app.diag", "INFO") as logs:
            job = self.engine.submit(self.job(site))
            self.assertTrue(wait_for(lambda: job.segments_total and
                                     job.segments_done >= 0.3 * job.segments_total, 60))
            lifecycle.shutdown(self.engine, deadline=3.0)
        (end,) = self.size_lines(logs)["size end"]
        self.assertRegex(end, rf"^diag job {job.id}: size end stopped shown first=[0-9.]+MiB "
                              r"at=\d+% last=[0-9.]+MiB moves=\d+ parts=[0-9.]+MiB "
                              r"file=none file/parts=none start_said=none$")

    def test_a_total_shown_at_the_plan_is_the_first_shown(self):
        # review: the window's total, shown before any part, is the run's first
        site = self.site()
        job = self.job(site)
        job.size_estimate, job.size_quality = 5 * 1048576, hls_size.SAMPLED
        with self.assertLogs("app.diag", "INFO") as logs:
            self.engine.submit(job)
            self.assertTrue(wait_for(lambda: job.state in ("done", "failed"), 120))
        self.assertEqual(job.state, states.DONE, job.error)
        lines = self.size_lines(logs)
        self.assertIn("start_total=5.0MiB start_quality=sampled run=first first_total=5.0MiB "
                      "why=none", lines["size plan"][0])
        self.assertRegex(lines["size end"][0], r" shown first=5\.0MiB at=0% .* start_said=5\.0MiB$")

    def test_a_range_that_falls_back_ends_its_first_run(self):
        # review: the range run gets its end line before the full run starts
        import requests
        from unittest import mock
        from app.core import engine_fetch
        from app.hls import segments
        site = self.site()
        job = App.__new__(App).create_job(
            stream_url=site.master_url, capture=capture_for(site),
            mode="range", start=0.0, end=10.0, exact=False, quality="",
            title=TITLE, filename_base=NAME, out_dir=self.settings.output_dir,
            page_url=site.page_url, is_master=True,
            tab_playlists=[(site.playlist_origin + "/hop/a/en", 9)])
        real = segments.download_segment

        def flaky(*a, **k):
            if job.mode == "range":
                raise requests.ConnectionError("cut")
            return real(*a, **k)
        with mock.patch.object(engine_fetch, "MAX_ATTEMPTS", 1), \
                mock.patch.object(segments, "download_segment", flaky), \
                self.assertLogs("app.diag", "INFO") as logs:
            self.engine.submit(job)
            self.assertTrue(wait_for(lambda: job.state in ("done", "failed"), 120))
        self.assertEqual(job.state, states.DONE, job.error)
        lines = self.size_lines(logs)
        self.assertEqual([" run=first " in x for x in lines["size plan"]], [True, False])
        self.assertIn(" run=again ", lines["size plan"][1])
        self.assertEqual([x.split(" shown ")[0].rsplit(" ", 1)[1] for x in lines["size end"]],
                         ["stopped", "done"])

    def test_the_record_survives_a_restart(self):
        from app.core.engine import JobEngine
        from app.store.history import History

        site = self.site(segment_delay=0.25)
        job = self.engine.submit(self.job(site))
        self.assertTrue(wait_for(lambda: job.segments_total and
                                 job.segments_done >= 0.3 * job.segments_total, 60))
        lifecycle.shutdown(self.engine, deadline=3.0)
        _path, first = self.record(job)
        self.assertEqual(first["runs"], 1)
        self.assertTrue(first["shown"])
        history = History(paths.db_path())
        self.addCleanup(history.close)
        engine2 = JobEngine(self.settings, history, lambda j: None)
        engine2.recover_interrupted()
        self.addCleanup(engine2.shutdown)
        job2 = engine2.adopt_history(engine2.history.recent(5)[0])
        self.assertTrue(engine2.continue_job(job2.id))
        self.assertTrue(wait_for(lambda: job2.state in ("done", "failed"), 120))
        self.assertEqual(job2.state, states.DONE, job2.error)
        path, data = self.record(job2)
        self.assert_no_names(path, site)
        self.assertEqual(data["runs"], 2)
        self.assertEqual(data["shown"][:len(first["shown"])], first["shown"])
        self.assertIn(2, [row[0] for row in data["shown"]])
        self.assertEqual(data["file_size"], os.path.getsize(job2.path))


if __name__ == "__main__":
    unittest.main()
