"""The total size of a
download. The site advertises a BANDWIDTH 2.5 times the real average rate
(as in the hand test: about 52 MB shown, 20.3 MiB on disk) and its parts
vary in size. The total must improve while parts arrive, be exact once
every part is in and survive a restart. The planning no
longer samples and never falls back to the advertised rate (the Download
window measures real parts; tests/test_size_measure.py).
The real SignedHlsSite and engine; only the size probe is replaced where a
site that never answers is needed."""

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

from app.context import App  # noqa: E402
from app.hls import fetch  # noqa: E402
from app.hls import size as hls_size  # noqa: E402
from app.hls.capture import Capture  # noqa: E402
from app.media import tools  # noqa: E402
from app.ui import view_model as vm  # noqa: E402
from fixtures.signed_hls import SignedHlsSite, build_content  # noqa: E402
from helpers import make_engine  # noqa: E402
from test_pipeline import wait_for  # noqa: E402

HAVE_FFMPEG = tools.find_tool("ffmpeg") is not None
MIB = 1024 * 1024
# the hand test's numbers: about 2.5 times too high
FACTOR = 2.5
# at planning, 5 sampled parts of a track whose parts differ by up to
# 60 KB: the mean is off by at most ~15 % here; today's 2.5x (+150 %) fails
PLAN_TOLERANCE = 0.15
# half way, the pooled mean of the parts on disk and the samples: within
# 10 % (closer than at planning); today's estimate never changes, so +150 %
HALF_TOLERANCE = 0.10


def relative_error(estimate, real):
    return abs(estimate - real) / real


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class SizeCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.work = tempfile.mkdtemp(prefix="sg-size-")
        # 60 s: 12 video parts (5 s, the keyframe interval) and 30 audio
        # parts - more than the 5 samples and than MEASURED_PARTS
        cls.content = build_content(cls.work, seconds=60, seg=2)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.work, ignore_errors=True)

    def site(self, **kw):
        kw.setdefault("bandwidth_factor", FACTOR)
        kw.setdefault("variable_sizes", True)
        site = SignedHlsSite(self.content, **kw).start()
        self.addCleanup(site.stop)
        return site

    def engine(self, events=None):
        self.run_dir = tempfile.mkdtemp(dir=self.work, prefix="run-")
        self.addCleanup(lambda: shutil.rmtree(self.run_dir, ignore_errors=True))
        on_event = None
        if events is not None:
            def on_event(job):
                events.append((job.state, job.segments_done, job.bytes_done,
                               job.size_estimate, job.size_quality))
        engine, _s = make_engine(self, self.run_dir, on_event=on_event)
        self.addCleanup(engine.shutdown)
        return engine

    def job(self, site):
        headers = site.capture_headers()
        return App.__new__(App).create_job(
            stream_url=site.master_url,
            capture=Capture(headers=dict(headers), user_agent=headers["User-Agent"],
                            origin_host="127.0.0.1"),
            mode="full", start=None, end=None, exact=False, quality="",
            title="Size video", filename_base="Size video",
            out_dir=os.path.join(self.run_dir, "out"), page_url=site.page_url,
            is_master=True, tab_playlists=[(site.playlist_origin + "/hop/a/en", 9)])

    def planned(self, job, timeout=30):
        """The estimate the planning left, before any part arrived."""
        self.assertTrue(wait_for(lambda: job.state == "downloading" or job.state in
                                 ("failed", "done"), timeout, step=0.01), job.state)
        return job.size_estimate, getattr(job, "size_quality", None), job.segments_done


class PlanningTest(SizeCase):
    """The engine asks nothing for a size at planning (no
    HEAD, no ranged probe) and never shows a declared rate: the total is
    the Download window's measured one, or the parts on disk, or none."""

    def test_without_a_measurement_the_plan_shows_no_total_not_the_advertised_rate(self):
        site = self.site(average_factor=1.1, segment_delay=1.0)
        engine = self.engine()
        job = engine.submit(self.job(site))
        estimate, _quality, done = self.planned(job)
        self.assertLessEqual(done, 2)
        self.assertIsNone(estimate)
        engine.cancel(job.id)

    def test_no_size_probe_is_sent_at_planning(self):
        site = self.site(head="refuse", segment_delay=1.0)
        engine = self.engine()
        job = engine.submit(self.job(site))
        self.planned(job)
        self.assertNotIn("bytes=0-0", {r.byte_range for r in site.requests})
        engine.cancel(job.id)

    def test_the_windows_measured_total_is_kept_until_parts_arrive(self):
        site = self.site(segment_delay=1.0)
        engine = self.engine()
        job = self.job(site)
        job.size_estimate, job.size_quality = 12_345_678, hls_size.SAMPLED
        engine.submit(job)
        estimate, quality, _done = self.planned(job)
        self.assertEqual((estimate, quality), (12_345_678, hls_size.SAMPLED))
        engine.cancel(job.id)

    def test_continue_replaces_the_windows_error_bar_with_the_parts_one(self):
        # review 16I: planning from the parts on disk states their own
        # range, never the Download window's old (2-part, 100 %) one
        site = self.site(segment_delay=0.2)
        engine = self.engine()
        job = engine.submit(self.job(site))
        self.assertTrue(wait_for(lambda: job.segments_done >= 8, 60))
        engine.cancel(job.id)
        self.assertTrue(wait_for(lambda: job.state == "cancelled", 30))
        job.size_error = 10 ** 9
        self.assertTrue(engine.continue_job(job.id))
        _estimate, _quality, done = self.planned(job)
        bar = job.size_error                 # right after planning, before new parts
        self.assertLess(bar, 10 ** 9, f"the window's bar kept ({done} parts on disk)")
        self.assertLess(bar, job.size_estimate)
        engine.cancel(job.id)

    def test_the_plan_adds_no_wait_before_the_start(self):
        site = self.site(segment_delay=1.0)
        engine = self.engine()
        started = time.monotonic()
        job = engine.submit(self.job(site))
        self.planned(job)
        self.assertLess(time.monotonic() - started, 1.5)
        engine.cancel(job.id)


class DownloadingTest(SizeCase):
    def test_the_estimate_improves_and_is_exact_when_every_part_is_in(self):
        site = self.site(segment_delay=0.2)
        real = site.raw_bytes()
        events = []
        engine = self.engine(events)
        job = engine.submit(self.job(site))
        self.assertTrue(wait_for(lambda: job.state in ("done", "failed"), 120))
        self.assertEqual(job.state, "done", job.error)
        running = [e for e in events if e[0] == "downloading" and e[3]]
        half = next(e for e in running if e[1] >= job.segments_total // 2)
        self.assertLessEqual(relative_error(half[3], real), HALF_TOLERANCE,
                             f"half way: {half[3]} vs {real}")
        # every part is in (the event of the last part may already say
        # "merging"): the total IS the raw size (no tolerance)
        last = next(e for e in events if e[0] == "merging")
        self.assertEqual(last[3], real)
        self.assertEqual(last[2], real, "downloaded and total in the same unit")
        self.assertEqual(last[4], hls_size.MEASURED)
        # done: the real file size, no estimate flag
        row = next(r for r in engine.history.recent(5) if r["id"] == job.id)
        self.assertEqual(row["size_estimated"], 0)
        self.assertEqual(row["size_bytes"], os.path.getsize(job.path))
        self.assertEqual(job.size_quality, hls_size.REAL)

    def test_the_improved_total_survives_a_restart(self):
        from app.core import lifecycle

        site = self.site(segment_delay=0.4)
        real = site.raw_bytes()
        engine = self.engine()
        job = engine.submit(self.job(site))
        self.assertTrue(wait_for(lambda: job.segments_done >= 12,
                                 120, step=0.02))
        lifecycle.shutdown(engine, deadline=2.0)
        row = next(r for r in engine.history.recent(5) if r["id"] == job.id)
        self.assertGreaterEqual(row["size_estimated"], hls_size.SAMPLED)
        self.assertLessEqual(relative_error(row["size_bytes"], real), HALF_TOLERANCE)
        restarted, _s = make_engine(self, self.run_dir)
        self.addCleanup(restarted.shutdown)
        revived = restarted.adopt_history(row)
        self.assertEqual(revived.size_estimate, row["size_bytes"])
        self.assertEqual(revived.size_quality, row["size_estimated"])


class RunningTotalTest(unittest.TestCase):
    def test_sample_points_are_spread(self):
        # up to 20 positions, first and last first, then the
        # bit-reversal fractions, so every prefix is spread
        order = hls_size.sample_order(468)
        self.assertEqual(order[:5], [0, 467, 234, 117, 350])
        self.assertEqual(len(set(order)), 20)
        self.assertEqual(sorted(hls_size.sample_order(3)), [0, 1, 2])
        self.assertEqual(hls_size.sample_order(0), [])

    def test_the_total_moves_from_the_sample_to_the_parts(self):
        sample = {"v": hls_size.TrackSizes(count=100, samples=[100] * 5, init=10,
                                           positions=[0, 99, 50, 25, 75])}
        start, q0 = hls_size.running_total({"v": (0, 0, 100, 0, {}, [])}, sample)
        self.assertEqual(start, 100 * 100 + 10)
        # the real parts are 200 bytes: the total moves towards 200 x 100
        on_disk = {i: 200 for i in range(50)}
        half, _q1 = hls_size.running_total({"v": (50, 50 * 200, 100, 10, on_disk, [])}, sample)
        self.assertLess(abs(half - 20_010), abs(start - 20_010))
        every = {i: 200 for i in range(100)}
        done, q2 = hls_size.running_total({"v": (100, 100 * 200, 100, 10, every, [])}, sample)
        self.assertEqual((done, q2), (20_010, hls_size.MEASURED))

    def test_a_track_with_no_parts_and_no_sample_is_unknown(self):
        self.assertEqual(hls_size.running_total({"v": (0, 0, 10, 0, {}, [])}, None)[0], None)


class SizeTextTest(unittest.TestCase):
    def facts(self, **kw):
        base = dict(job_id=1, state="downloading", live=True, has_link=True,
                    segments_total=10, size_quality=hls_size.SAMPLED)
        base.update(kw)
        return vm.RowFacts(**base)

    def test_an_estimated_total_has_a_tilde_and_a_real_size_none(self):
        self.assertEqual(vm.size_text(self.facts(bytes_done=int(13.4 * MIB),
                                                 size_estimate=21 * MIB)), "13.4 / ~21 MiB")
        self.assertEqual(vm.size_text(self.facts(bytes_done=None, size_estimate=21 * MIB,
                                                 state="cancelled")), "~21 MiB")
        self.assertEqual(vm.size_text(self.facts(state="done", size=int(20.3 * MIB),
                                                 size_estimate=None)), "20.3 MiB")

    def test_the_tooltip_says_how_the_total_was_estimated(self):
        tips = {q: vm.size_tooltip(self.facts(bytes_done=1, size_estimate=MIB, size_quality=q))
                for q in (hls_size.ROUGH, hls_size.SAMPLED, hls_size.MEASURED)}
        self.assertIn("parts kept on disk", tips[hls_size.ROUGH])     # never a declared rate
        self.assertIn("real parts of this quality", tips[hls_size.SAMPLED])
        self.assertIn("Within 2 %", tips[hls_size.MEASURED])


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class RawToFinalTest(unittest.TestCase):
    """The counter counts raw parts; the assembled file can
    be smaller. Measured here."""

    def test_mpeg_ts_parts_are_larger_than_the_assembled_file(self):
        work = tempfile.mkdtemp(prefix="sg-ratio-")
        self.addCleanup(shutil.rmtree, work, True)
        ffmpeg = tools.find_tool("ffmpeg")
        subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-f", "lavfi", "-i",
                        "testsrc2=size=640x360:rate=25:duration=20", "-f", "lavfi", "-i",
                        "sine=frequency=440:duration=20", "-c:v", "libx264",
                        "-preset", "ultrafast", "-c:a", "aac", "-f", "hls",
                        "-hls_time", "2", "-hls_list_size", "0",
                        "-hls_segment_filename", "p%03d.ts", "s.m3u8"],
                       cwd=work, check=True, timeout=120)
        parts = sorted(Path(work).glob("p*.ts"))
        raw = sum(p.stat().st_size for p in parts)
        Path(work, "list.txt").write_text("".join(f"file '{p.name}'\n" for p in parts))
        subprocess.run([ffmpeg, "-y", "-loglevel", "error", "-f", "concat", "-safe", "0",
                        "-i", "list.txt", "-c", "copy", "out.mp4"],
                       cwd=work, check=True, timeout=120)
        final = Path(work, "out.mp4").stat().st_size
        self.assertLess(final / raw, 0.97, f"ts raw {raw}, mp4 {final}")


if __name__ == "__main__":
    unittest.main()
