"""App.find_same_video looks at live jobs first, then
history rows, newest first, and says whether the match is active,
resumable or done. Cuts never match full downloads, in either direction."""

import os
import shutil
import sys
import tempfile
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
from app import identity
from app.context import App
from test_pipeline import fresh_capture

PAGE = "https://video.example.invalid/watch?v=abc123"
OTHER = "https://video.example.invalid/watch?v=zzz999"
STREAM = "http://127.0.0.1:9/hls/master.m3u8"
# the measured fingerprint every match needs on both sides
FP = "120:30=1000,60=2000"


class FindSameVideoTest(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-same-")
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))
        sandbox_paths(self, cache=self.work, db=Path(self.work, "h.db"), settings=Path(self.work, "s.json"))
        self.app = App()
        self.next_id = 100

    def _live(self, state, page=PAGE, mode="full", start=None, end=None):
        job = self.app.create_job(
            stream_url=STREAM, capture=fresh_capture(), mode=mode, start=start,
            end=end, exact=False, quality="", title="T", filename_base="T",
            out_dir=self.work, page_url=page, is_master=False, duration=600.0,
            identity_content=FP)
        self.next_id += 1
        job.id = self.next_id
        job.state = state
        self.app.engine.register(job)
        return job

    def _row(self, state, page=PAGE, ident=True, mode="full"):
        self.next_id += 1
        ident_of = identity.identity_of(page, STREAM, 600.0, variant=None)
        data = dict(title="R", mode=mode, state=state)
        if ident:
            data.update(identity_page=ident_of.page_hash,
                        identity_stream=ident_of.stream_hash,
                        identity_duration=600.0,
                        # rows of this version record the quality too
                        identity_quality=ident_of.quality,
                        identity_audio=ident_of.audio,
                        identity_content=FP)
        self.app.history.insert(self.next_id, data)
        return self.next_id

    def _find(self, page=PAGE, duration=601.0):
        return self.app.find_same_video(identity.identity_of(page, "", duration, variant=None,
                                                             content=FP))

    def test_active_live_job(self):
        for state in ("queued", "preparing", "downloading", "merging"):
            with self.subTest(state=state):
                for old in self.app.engine.jobs():
                    self.app.engine.unregister(old.id)
                job = self._live(state)
                match = self._find()
                self.assertEqual((match.kind, match.job), ("active", job))

    def test_resumable_live_job(self):
        for state in ("paused", "failed", "cancelled", "needs_link"):
            with self.subTest(state=state):
                for old in self.app.engine.jobs():
                    self.app.engine.unregister(old.id)
                job = self._live(state)
                match = self._find()
                self.assertEqual((match.kind, match.job), ("resumable", job))

    def test_done_live_job(self):
        job = self._live("done")
        self.assertEqual((self._find().kind, self._find().job), ("done", job))

    def test_history_rows_newest_first(self):
        old = self._row("done")
        new = self._row("failed")
        match = self._find()
        self.assertEqual(match.kind, "resumable")
        self.assertEqual(match.row["id"], new)
        self.assertNotEqual(match.row["id"], old)

    def test_live_job_wins_over_history(self):
        self._row("done")
        job = self._live("downloading")
        self.assertEqual(self._find().job, job)

    def test_rows_without_identity_never_match(self):
        self._row("done", ident=False)
        self.assertIsNone(self._find())

    def test_two_videos_on_the_same_site_do_not_match(self):
        self._live("done", page=PAGE)
        self._row("done", page=PAGE)
        self.assertIsNone(self._find(page=OTHER))

    def test_cut_after_full_does_not_match(self):
        self._live("done")
        cut = self.app.create_job(
            stream_url=STREAM, capture=fresh_capture(), mode="range",
            start=10.0, end=20.0, exact=False, quality="", title="C",
            filename_base="C", out_dir=self.work, page_url=PAGE,
            is_master=False, duration=600.0)
        self.assertIsNone(cut.identity)
        self.assertIsNone(self.app.find_same_video(cut.identity))

    def test_full_after_cut_does_not_match(self):
        self._live("done", mode="range", start=10.0, end=20.0)
        self._row("done", ident=False, mode="range")
        self.assertIsNone(self._find())


if __name__ == "__main__":
    unittest.main()
