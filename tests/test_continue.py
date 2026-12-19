"""Continue, needs-link and the resume decision, against the
realistic SignedHlsSite (every master fetch re-signs every URL; with
`rotating_token` it also rotates a parameter the app does not know as
volatile).

- Continue after Quit resumes from the kept parts: the parts already on
  disk are never requested again (request log);
- an expired saved link -> `needs_link` with a reason; Re-detect with the
  fresh link continues the same job from the kept parts;
- the "full video + trim" mode (`range-full`) continues too;
- one variant choice for a fresh start and for Continue;
- the typed name is the file name and the history name; the page title
  stays the page title;
- `rebind` never touches the folder while the old runner is alive.
"""

import os
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.context import App  # noqa: E402
from app.core import lifecycle  # noqa: E402
from app.core import resume as core_resume  # noqa: E402
from app.hls.capture import Capture  # noqa: E402
from app.hls.playlist import parse_playlist  # noqa: E402
from app.media import tools  # noqa: E402
from app.store import settings as cfg  # noqa: E402
from fixtures.signed_hls import SignedHlsSite, build_content  # noqa: E402
from helpers import make_engine, sandboxed_xdg  # noqa: E402
from test_pipeline import wait_for  # noqa: E402

HAVE_FFMPEG = tools.find_tool("ffmpeg") is not None
PAGE_TITLE = "Fixture page title"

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


class ChooseVariantTest(unittest.TestCase):
    """One variant choice for every caller."""
    MASTER = ("#EXTM3U\n"
              "#EXT-X-STREAM-INF:BANDWIDTH=500000,RESOLUTION=640x360\nlo.m3u8\n"
              "#EXT-X-STREAM-INF:BANDWIDTH=2500000,RESOLUTION=1280x720\nhi.m3u8\n"
              "#EXT-X-STREAM-INF:BANDWIDTH=900000,RESOLUTION=854x480\nmid.m3u8\n")

    def master(self):
        return parse_playlist(self.MASTER, "https://cdn.example.invalid/m.m3u8")

    def test_no_choice_is_the_highest(self):
        v, rule = core_resume.choose_variant(self.master())
        self.assertEqual((v.height, rule), (720, "highest"))

    def test_a_typed_quality_label(self):
        v, rule = core_resume.choose_variant(self.master(), quality="480p")
        self.assertEqual((v.height, rule), (480, "label"))

    def test_the_dialog_choice_is_found_again_by_attributes(self):
        attrs = {"bandwidth": 500000, "resolution": "640x360"}
        v, _rule = core_resume.choose_variant(self.master(), attrs=attrs, index=0)
        self.assertEqual(v.height, 360)

    def test_the_engine_uses_it_for_a_fresh_start_and_for_continue(self):
        import inspect

        from app.core import engine, engine_records, engine_run

        src = "".join(inspect.getsource(m) for m in (engine, engine_records, engine_run))
        self.assertEqual(src.count("core_resume.choose_variant("), 2,
                         "_plan and inspect_resume must both call it")
        self.assertNotIn("def _pick_variant", src)
        self.assertNotIn("key=lambda v: (v.height, v.bandwidth)", src)


class DecideTest(unittest.TestCase):
    def descriptor(self, **kw):
        base = {"version": 1, "segment_count": 4,
                "durations": {"v": [2.0, 2.0], "a": [2.0, 2.0]},
                "variant": ["https", "cdn", ["v", "hi"], [["tok", "t1"]]],
                "audio": None, "range": [None, None], "mode": "full",
                "identity": {"variant": {"resolution": "640x480", "height": 480,
                                         "bandwidth": 900000, "codecs": "avc1",
                                         "index": 0},
                             "audio": {"name": "English", "language": "en"}}}
        base.update(kw)
        return base

    def test_a_rotated_url_key_is_only_a_hint(self):
        d = core_resume.decide(self.descriptor(),
                               self.descriptor(variant=["https", "cdn", ["v", "hi"],
                                                        [["tok", "t2"]]]))
        self.assertTrue(d.matches, d.reasons)
        self.assertTrue(d.hints)

    def test_an_old_descriptor_without_identity_still_loads(self):
        old = self.descriptor()
        del old["identity"]
        new = self.descriptor(variant=["other"])
        self.assertTrue(core_resume.decide(old, new).matches)

    def test_changed_durations_count_variant_or_audio_give_reasons(self):
        cases = {
            "durations": self.descriptor(durations={"v": [2.0, 2.5], "a": [2.0, 2.0]}),
            "count": self.descriptor(segment_count=5),
            "variant": self.descriptor(identity={"variant": {"height": 720, "bandwidth": 1,
                                                             "index": 1},
                                                 "audio": {"name": "English",
                                                           "language": "en"}}),
            "audio": self.descriptor(identity={"variant": self.descriptor()["identity"]["variant"],
                                               "audio": {"name": "Deutsch",
                                                         "language": "de"}}),
            "mode": self.descriptor(mode="range-full"),
        }
        for name, fresh in cases.items():
            with self.subTest(name):
                d = core_resume.decide(self.descriptor(), fresh)
                self.assertFalse(d.matches)
                self.assertTrue(d.reasons)


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class ContinueTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.work = tempfile.mkdtemp(prefix="sg-continue-")
        cls.content = build_content(cls.work, seconds=24, seg=2)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.work, ignore_errors=True)

    def setUp(self):
        self.site = SignedHlsSite(self.content, rotating_token=True,
                                  segment_delay=0.25).start()
        self.addCleanup(self.site.stop)
        self.run_dir = tempfile.mkdtemp(dir=self.work, prefix="run-")
        self.addCleanup(shutil.rmtree, self.run_dir, True)

    def _engine(self, remember=True):
        self.settings = cfg.Settings(output_dir=os.path.join(self.run_dir, "out"),
                                     remember_cookies=remember, concurrency=2)
        engine, _ = make_engine(self, self.run_dir, settings=self.settings)
        return engine

    def _job(self, mode="full", start=None, end=None, name="Typed name"):
        return App.__new__(App).create_job(
            stream_url=self.site.master_url, capture=capture_for(self.site),
            mode=mode, start=start, end=end, exact=mode != "full", quality="",
            title=PAGE_TITLE, filename_base=name,
            out_dir=os.path.join(self.run_dir, "out"), page_url=self.site.page_url,
            is_master=True, tab_playlists=[(self.site.playlist_origin + "/hop/a/en", 9)])

    def _quit_midway(self, engine, job):
        self.assertTrue(wait_for(lambda: job.segments_done >= 4, 60),
                        f"{job.state} {job.error}")
        lifecycle.shutdown(engine, deadline=3.0)
        self.assertEqual(job.state, "cancelled")
        kept = sorted(p.name for p in Path(job.tmp_dir).glob("[va]*.seg")
                      if p.stat().st_size > 0 and p.name[1:9].isdigit())
        self.assertTrue(kept)
        return kept

    def _restart(self):
        """A new engine on the same folders (same sandboxed paths, same
        settings): recovery, then adopt the row."""
        from app.core.engine import JobEngine
        from app.platform import paths
        from app.store.history import History

        history = History(paths.db_path())
        self.addCleanup(history.close)
        engine = JobEngine(self.settings, history, lambda job: None)
        engine.recover_interrupted()
        row = engine.history.recent(5)[0]
        return engine, engine.adopt_history(row)

    def _segment_requests(self, since):
        return [r.path for r in self.site.requests[since:]
                if r.path.startswith("/seg/") and "init-" not in r.path and r.status == 200]

    def _names_of(self, kept):
        out = []
        for name in kept:     # v00000003.seg -> /seg/v/<segment file>
            track, idx = name[0], int(name[1:9])
            out.append(f"/seg/{track}/{self.site.tracks[track][idx][1]}")
        return out

    def test_continue_after_quit_resumes_from_the_kept_parts(self):
        engine = self._engine()
        job = engine.submit(self._job())
        kept = self._quit_midway(engine, job)
        engine2, job2 = self._restart()
        self.assertEqual(job2.state, "cancelled")
        mark = len(self.site.requests)
        engine2.continue_job(job2.id)
        self.assertTrue(wait_for(lambda: job2.state in ("done", "failed"), 120), job2.state)
        self.assertEqual(job2.state, "done", job2.error)
        again = set(self._segment_requests(mark)) & set(self._names_of(kept))
        self.assertEqual(again, set(), "kept parts were downloaded again")
        self.assertIn("Resumed", job2.note)

    def test_expired_link_needs_a_link_and_redetect_continues(self):
        engine = self._engine(remember=False)      # no cookie in the link file
        job = engine.submit(self._job())
        kept = self._quit_midway(engine, job)
        engine2, job2 = self._restart()
        asked = []
        engine2.waiting_callback = asked.append
        engine2.continue_job(job2.id)
        self.assertTrue(wait_for(lambda: job2.state == "needs_link", 30), job2.state)
        self.assertEqual(job2.reason, "link_expired")
        self.assertTrue(job2.error)
        self.assertEqual([j.id for j in asked], [job2.id], "the browser is asked")
        mark = len(self.site.requests)
        self.assertTrue(engine2.rebind(job2.id, capture_for(self.site),
                                       playlist_url=self.site.master_url))
        self.assertTrue(wait_for(lambda: job2.state in ("done", "failed"), 120), job2.state)
        self.assertEqual(job2.state, "done", job2.error)
        again = set(self._segment_requests(mark)) & set(self._names_of(kept))
        self.assertEqual(again, set(), "Re-detect started over")

    def test_full_plus_trim_kept_parts_continue(self):
        engine = self._engine()
        job = self._job(mode="range-full", start=4.0, end=20.0, name="Trimmed")
        job = engine.submit(job)
        kept = self._quit_midway(engine, job)
        engine2, job2 = self._restart()
        self.assertEqual(job2.mode, "range-full")
        mark = len(self.site.requests)
        engine2.continue_job(job2.id)
        self.assertTrue(wait_for(lambda: job2.state in ("done", "failed"), 120), job2.state)
        self.assertEqual(job2.state, "done", job2.error)
        again = set(self._segment_requests(mark)) & set(self._names_of(kept))
        self.assertEqual(again, set())

    def test_continue_and_a_fresh_start_pick_the_same_variant(self):
        engine = self._engine()
        job = engine.submit(self._job())
        self._quit_midway(engine, job)
        inspection = engine.inspect_resume(job, capture_for(self.site), self.site.master_url)
        self.assertTrue(inspection.matches, inspection.reasons)
        self.assertEqual(inspection.quality, job.quality)

    def test_the_typed_name_is_the_file_and_history_name(self):
        engine = self._engine()
        job = engine.submit(self._job(name="My typed name"))
        self.assertTrue(wait_for(lambda: job.state in ("done", "failed"), 120), job.state)
        self.assertEqual(job.state, "done", job.error)
        row = engine.history.recent(1)[0]
        self.assertEqual(Path(job.path).stem, "My typed name")
        self.assertEqual(row["name"], "My typed name")
        self.assertEqual(job.name, "My typed name")
        self.assertFalse(job.name_is_default)
        self.assertEqual(row["name_is_default"], 0)
        self.assertEqual(row["title"], PAGE_TITLE)
        self.assertEqual(job.page_title, PAGE_TITLE)

    def test_a_default_name_is_flagged_default(self):
        from app.core.naming import default_filename

        engine = self._engine()
        job = engine.submit(self._job(name=default_filename(PAGE_TITLE, None, None)))
        self.assertTrue(job.name_is_default)
        self.assertEqual(engine.history.recent(1)[0]["name_is_default"], 1)
        engine.cancel(job.id)


class RebindWaitsForTheRunnerTest(unittest.TestCase):
    """A rebind after a timed-out cancel leaves the folder
    alone until the old runner is dead."""

    def test_start_over_waits_for_the_old_runner(self):
        work = tempfile.mkdtemp(prefix="sg-rebind-")
        self.addCleanup(shutil.rmtree, work, True)
        engine, settings = make_engine(self, work)
        job = App.__new__(App).create_job(
            stream_url="http://127.0.0.1:9/v.m3u8",
            capture=Capture(headers={"Referer": "https://page.test/x"},
                            origin_host="127.0.0.1"),
            mode="full", start=None, end=None, exact=False, quality="",
            title="T", filename_base="T", out_dir=settings.output_dir,
            page_url="https://page.test/x", is_master=False)
        job.id = 501
        job.state = "cancelled"
        from app.store import workdir

        job.tmp_dir = str(workdir.new_folder(501))
        os.makedirs(job.tmp_dir)
        Path(job.tmp_dir, "v00000001.seg").write_bytes(b"part")
        release = threading.Event()
        runner = threading.Thread(target=release.wait, daemon=True)
        runner.start()
        self.addCleanup(release.set)
        engine.register(job, runner=runner)
        engine.history.insert(501, engine.history_row(job))
        self.assertFalse(engine.rebind(501, start_over=True, wait=0.3))
        self.assertTrue(Path(job.tmp_dir, "v00000001.seg").exists(),
                        "the folder was touched under a live runner")
        self.assertEqual(job.state, "cancelled")
        release.set()
        runner.join(2)
        engine.set_test_hooks(on_start=lambda j: None)
        self.assertTrue(engine.rebind(501, start_over=True, wait=0.3))
        self.assertFalse(Path(job.tmp_dir or "/nonexistent", "v00000001.seg").exists())
        engine.cancel(501)


if __name__ == "__main__":
    unittest.main()
