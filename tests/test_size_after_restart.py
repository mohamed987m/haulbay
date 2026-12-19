"""A stopped download keeps its total and its kept
bytes across a restart, and Continue counts on from there.

User report: a download stopped by closing the app showed "89.9 MiB / ?"
after the restart (the total lost) and behaved like a new task. Required:
- the total estimate is saved when it is known (history row and
  resume.json) and restored when the row is adopted; a legacy row without
  one is estimated from the kept fraction, else unknown (
  no longer recomputed from resume.json's declared bandwidth);
- the downloaded bytes after a restart are the kept part files on disk
  (counted off the GUI thread and cached), never 0 with kept parts;
- Continue starts at the kept bytes, never counts down, never requests a
  kept part again, keeps the total, and the finished row has the real size
  (`size_estimated` = 0) - one job id, one history row.
"""

import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.context import App  # noqa: E402
from app.core import lifecycle, size_restore  # noqa: E402
from app.core import states  # noqa: E402
from app.hls.capture import Capture  # noqa: E402
from app.media import tools  # noqa: E402
from app.store import settings as cfg  # noqa: E402
from app.store import workdir  # noqa: E402
from app.ui import view_model as vm  # noqa: E402
from app.ui.jobs_model import facts_from_job, facts_from_row  # noqa: E402
from fixtures.signed_hls import SignedHlsSite, build_content  # noqa: E402
from helpers import make_engine, sandboxed_xdg  # noqa: E402
from test_pipeline import wait_for  # noqa: E402

HAVE_FFMPEG = tools.find_tool("ffmpeg") is not None
MIB = 1024 * 1024
_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


def capture_for(site) -> Capture:
    h = site.capture_headers()
    return Capture(headers=dict(h), user_agent=h["User-Agent"], origin_host="127.0.0.1")


def kept_on_disk(tmp_dir) -> int:
    return sum(p.stat().st_size for p in Path(tmp_dir).glob("*.seg"))


class _EngineCase(unittest.TestCase):
    def setUp(self):
        self.run_dir = tempfile.mkdtemp(prefix="sg-size-")
        self.addCleanup(shutil.rmtree, self.run_dir, True)
        self.settings = cfg.Settings(output_dir=os.path.join(self.run_dir, "out"),
                                     remember_cookies=True, concurrency=2)
        self.engine, _ = make_engine(self, self.run_dir, settings=self.settings)
        self.addCleanup(self.engine.history.close)

    def restart(self):
        """A new engine on the same folders, as App() builds it."""
        from app.core.engine import JobEngine
        from app.platform import paths
        from app.store.history import History

        history = History(paths.db_path())
        self.addCleanup(history.close)
        engine = JobEngine(self.settings, history, lambda job: None)
        engine.recover_interrupted()
        return engine


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg is needed for the pipeline")
class RestartContinueTest(_EngineCase):
    def setUp(self):
        super().setUp()
        self.content = build_content(tempfile.mkdtemp(dir=self.run_dir), seconds=40, seg=2)
        self.site = SignedHlsSite(self.content, segment_delay=0.25).start()
        self.addCleanup(self.site.stop)

    def _job(self):
        return App.__new__(App).create_job(
            stream_url=self.site.master_url, capture=capture_for(self.site),
            mode="full", start=None, end=None, exact=False, quality="",
            title="Fixture page title", filename_base="Typed name",
            out_dir=self.settings.output_dir, page_url=self.site.page_url,
            is_master=True, tab_playlists=[(self.site.playlist_origin + "/hop/a/en", 9)])

    def test_the_dialog_estimate_survives_and_continue_counts_on(self):
        # the user's path: the download dialog's estimate (main_window sets
        # it before submit)
        self._run(dialog_estimate=306 * MIB)

    def test_without_a_dialog_estimate_the_plan_gives_one(self):
        self._run(dialog_estimate=None)

    def _run(self, dialog_estimate):
        job = self._job()
        job.size_estimate = dialog_estimate
        job = self.engine.submit(job)
        # the row's one move waits for half the parts on disk
        self.assertTrue(wait_for(lambda: job.segments_total and
                                 job.segments_done >= 0.6 * job.segments_total, 60),
                        f"{job.state} {job.error}")
        lifecycle.shutdown(self.engine, deadline=3.0)
        self.assertEqual(job.state, states.CANCELLED)
        estimate = job.size_estimate
        self.assertTrue(estimate, "no total estimate while it ran")
        if dialog_estimate:
            # the dialog's bit-rate guess is replaced by the total
            # from the parts; that better total is what the
            # restart must keep. 15 %: the sampled/measured total's tolerance
            self.assertNotEqual(estimate, dialog_estimate)
            raw = self.site.raw_bytes()
            self.assertLessEqual(abs(estimate - raw) / raw, 0.15, (estimate, raw))
        kept = kept_on_disk(job.tmp_dir)
        self.assertGreater(kept, 0)
        kept_names = {p.name for p in Path(job.tmp_dir).glob("[va]0*.seg")}

        engine2 = self.restart()
        rows = engine2.history.recent(10)
        self.assertEqual([r["id"] for r in rows], [job.id])
        job2 = engine2.adopt_history(rows[0])
        self.assertEqual(job2.id, job.id)
        self.assertEqual(job2.size_estimate, estimate)
        self.assertTrue(wait_for(lambda: job2.bytes_done == kept, 10),
                        f"{job2.bytes_done} != {kept}")
        text = vm.size_text(facts_from_job(job2, has_link=True, connected=False))
        self.assertNotIn("?", text)

        samples, stop = [], threading.Event()

        def sample():
            while not stop.is_set():
                samples.append((job2.bytes_done, job2.size_estimate))
                time.sleep(0.005)

        sampler = threading.Thread(target=sample, daemon=True)
        mark = len(self.site.requests)
        sampler.start()
        self.assertTrue(engine2.continue_job(job2.id))
        self.assertTrue(wait_for(lambda: job2.state in ("done", "failed"), 120), job2.state)
        stop.set()
        sampler.join(2)
        self.assertEqual(job2.state, states.DONE, job2.error)
        counts = [b for b, _ in samples]
        self.assertGreaterEqual(min(counts), kept, "the count started below the kept bytes")
        drops = [(a, b) for a, b in zip(counts, counts[1:]) if b < a]
        self.assertEqual(drops, [], "the downloaded count went down")
        totals = {t for _, t in samples}
        self.assertNotIn(None, totals, "the total was reset to unknown")
        again = [r.path for r in self.site.requests[mark:]
                 if r.path.startswith("/seg/") and r.status == 200
                 and any(r.path.endswith(self.site.tracks[n[0]][int(n[1:9])][1])
                         for n in kept_names)]
        self.assertEqual(again, [], "kept parts were requested again")
        rows = engine2.history.recent(10)
        self.assertEqual([r["id"] for r in rows], [job.id])
        self.assertEqual(rows[0]["size_bytes"], os.path.getsize(job2.path))
        self.assertEqual(rows[0]["size_estimated"], 0)
        self.assertEqual(vm.size_text(facts_from_job(job2, has_link=True, connected=False)),
                         vm.human_size(os.path.getsize(job2.path)))


class LegacyRowTest(_EngineCase):
    """Rows of an earlier version: no saved total."""

    def _row(self, job_id, *, folder=True, resume=None, parts=(), done=0, total=0,
             size_bytes=None, estimated=None):
        tmp = ""
        if folder:
            tmp = str(workdir.new_folder(job_id))
            os.makedirs(tmp)
            for name, n in parts:
                Path(tmp, name).write_bytes(b"x" * n)
            if resume is not None:
                Path(tmp, workdir.RESUME_FILE).write_text(json.dumps(resume))
        self.engine.history.insert(job_id, dict(
            title="t", page_url="https://page.test/x", stream_url="https://cdn.test/a.m3u8",
            quality="", mode="full", start=None, end=None, exact=False,
            state="cancelled", path="", size=0, tmp_dir=tmp, segments_total=total,
            segments_done=done, error=None, keep=0))
        if size_bytes is not None:
            self.engine.history.update(job_id, size_bytes=size_bytes,
                                       size_estimated=estimated)
        return next(r for r in self.engine.history.recent(50) if r["id"] == job_id)

    def _adopt(self, row):
        engine = self.restart()
        job = engine.adopt_history(row)
        counted = getattr(engine, "kept_info", None)   # absent in older versions
        if counted is not None:
            self.assertTrue(wait_for(lambda: counted(job.id) is not None, 10))
        return engine, job

    def test_a_declared_rate_in_resume_json_is_never_a_size(self):
        # the old rule (bandwidth x durations) is gone; the
        # kept fraction gives the total (1 of 10 parts kept)
        resume = {"version": 2, "durations": {"v": [4.0] * 10, "a": []},
                  "bandwidth": 800_000}
        row = self._row(901, resume=resume, parts=[("v00000000.seg", 5000)],
                        done=1, total=10)
        engine, job = self._adopt(row)
        self.assertEqual(job.size_estimate, 50_000)
        self.assertEqual(job.bytes_done, 5000)

    def test_estimated_from_the_kept_fraction(self):
        row = self._row(902, resume={"version": 2, "durations": {"v": [4.0] * 10}},
                        parts=[(f"v{i:08d}.seg", 1000) for i in range(3)],
                        done=3, total=10)
        engine, job = self._adopt(row)
        self.assertEqual(job.bytes_done, 3000)
        self.assertEqual(job.size_estimate, 10_000)

    def test_unknown_below_the_fraction_floor(self):
        row = self._row(903, parts=[("v00000000.seg", 1000)], done=1, total=40)
        engine, job = self._adopt(row)
        self.assertEqual(job.bytes_done, 1000)
        self.assertIsNone(job.size_estimate)
        text = vm.size_text(facts_from_job(job, has_link=True, connected=False))
        self.assertTrue(text.endswith("/ ?"), text)

    def test_saved_total_wins_and_no_kept_parts_shows_zero(self):
        row = self._row(904, folder=False, done=0, total=10,
                        size_bytes=306 * MIB, estimated=2)
        engine, job = self._adopt(row)
        self.assertEqual(job.size_estimate, 306 * MIB)
        self.assertEqual(job.bytes_done, 0)
        self.assertEqual(vm.size_text(facts_from_job(job, has_link=True, connected=False)),
                         "0 / ~306 MiB")       # "~" marks the estimate

    def test_history_row_without_a_live_job_shows_kept_and_total(self):
        row = self._row(905, parts=[(f"v{i:08d}.seg", 1000) for i in range(3)],
                        done=3, total=10, size_bytes=306 * MIB, estimated=2)
        engine = self.restart()
        done = threading.Event()
        engine.kept_callback = done.set
        engine.start_kept_scan()
        self.assertTrue(done.wait(10))
        kept, total = engine.kept_info(905)
        self.assertEqual((kept, total), (3000, 306 * MIB))
        facts = facts_from_row(row, has_link=True, connected=False,
                               bytes_done=kept, total=total)
        self.assertEqual(vm.size_text(facts), "2.9 KiB / ~306 MiB")
        self.assertEqual(vm.size_tooltip(facts), vm.SIZE_TOOLTIPS[2])   # saved as measured

    def test_a_rough_saved_total_of_an_older_version_is_not_restored(self):
        # older versions saved declared rate x duration as
        # ROUGH (1); the kept fraction (3 of 10) replaces it
        row = self._row(906, parts=[(f"v{i:08d}.seg", 1000) for i in range(3)],
                        done=3, total=10, size_bytes=306 * MIB, estimated=1)
        engine, job = self._adopt(row)
        self.assertEqual(job.size_estimate, 10_000)


class RestoreRuleTest(unittest.TestCase):
    def test_the_order_of_the_rules(self):
        saved = {"size_bytes": 99, "size_estimated": 2, "segments_done": 1,
                 "segments_total": 2}
        self.assertEqual(size_restore.restore_total(saved, None, 10), 99)
        rough = dict(saved, size_estimated=1)     # never restored
        self.assertEqual(size_restore.restore_total(rough, None, 10), 20)
        real = {"size_bytes": 99, "size_estimated": 0, "segments_done": 1,
                "segments_total": 2}
        self.assertEqual(size_restore.restore_total(real, None, 10), 20)
        resume = {"durations": {"v": [2.0, 2.0]}, "bandwidth": 8000}
        self.assertIsNone(size_restore.restore_total({}, resume, 10))
        self.assertIsNone(size_restore.restore_total(
            {"segments_done": 1, "segments_total": 100}, None, 10))
        self.assertIsNone(size_restore.restore_total({}, {"bandwidth": "x"}, 0))


if __name__ == "__main__":
    unittest.main()
