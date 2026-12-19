"""app/store/workdir - the own-folder rule (never jobs/
itself), no deletion while the job's runner is alive, tolerant resume.json,
the startup sweep, and with automatic cleanup off (default)
nothing automatic deletes kept parts or unfinished rows."""

import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import make_engine, sandbox_paths  # noqa: E402

from app.context import App  # noqa: E402
from app.store import settings as store_settings  # noqa: E402
from app.store import workdir  # noqa: E402
from app.store.links import LinkStore  # noqa: E402
from test_pipeline import fresh_capture  # noqa: E402

# a resume.json as the engine wrote it before this round
OLD_DESCRIPTOR = {"version": 1, "segment_count": 6, "variant": "a/v.m3u8",
                  "audio": None, "range": [None, None], "mode": "full",
                  "durations": {"v": 24.0}}


class WorkDirTest(unittest.TestCase):
    def setUp(self):
        self.work = Path(tempfile.mkdtemp(prefix="sg-wd-"))
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))
        sandbox_paths(self, cache=self.work / "cache")
        self.jobs = self.work / "cache" / "jobs"
        self.jobs.mkdir(parents=True)

    def test_own_rule_refuses_jobs_itself_and_outside_paths(self):
        inside = self.jobs / "3-abc"
        self.assertTrue(workdir.is_own(inside))
        self.assertFalse(workdir.is_own(self.jobs), "jobs/ itself is not a work folder")
        self.assertFalse(workdir.is_own(self.work))
        self.assertFalse(workdir.is_own(self.jobs / ".." / ".." / "x"))
        self.assertFalse(workdir.is_own(""))

    def test_delete_refuses_while_the_runner_is_alive(self):
        folder = self.jobs / "4-abc"
        folder.mkdir()
        alive = [True]
        wd = workdir.WorkDir(folder, runner_alive=lambda: alive[0])
        with self.assertLogs("haulbay", level="WARNING"):
            self.assertFalse(wd.delete())
            self.assertFalse(wd.clear())
        self.assertTrue(folder.is_dir())
        alive[0] = False
        self.assertTrue(wd.delete())
        self.assertFalse(folder.exists())

    def test_delete_never_touches_a_foreign_folder(self):
        foreign = self.work / "mine"
        foreign.mkdir()
        self.assertFalse(workdir.WorkDir(foreign).delete())
        self.assertFalse(workdir.WorkDir(self.jobs).delete())
        self.assertTrue(foreign.is_dir() and self.jobs.is_dir())

    def test_ensure_replaces_a_stale_file(self):
        stale = self.jobs / "5-abc"
        stale.write_bytes(b"not a folder")
        workdir.WorkDir(stale).ensure()
        self.assertTrue(stale.is_dir())

    def test_resume_round_trip_and_an_old_descriptor(self):
        folder = self.jobs / "6-abc"
        folder.mkdir()
        (folder / workdir.RESUME_FILE).write_text(json.dumps(OLD_DESCRIPTOR))
        wd = workdir.WorkDir(folder)
        self.assertEqual(wd.read_resume(), OLD_DESCRIPTOR)
        self.assertTrue(wd.write_resume(dict(OLD_DESCRIPTOR, segment_count=7)))
        self.assertEqual(wd.read_resume()["segment_count"], 7)
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["resume.json"])

    def test_a_damaged_resume_file_is_none(self):
        folder = self.jobs / "7-abc"
        folder.mkdir()
        (folder / workdir.RESUME_FILE).write_text("{trunc")
        with self.assertLogs("haulbay", level="WARNING"):
            self.assertIsNone(workdir.WorkDir(folder).read_resume())

    def _folder(self, name, hours_old):
        folder = self.jobs / name
        folder.mkdir()
        old = time.time() - hours_old * 3600
        os.utime(folder, (old, old))
        return folder

    def test_sweep_with_cleanup_off_keeps_every_unfinished_folder(self):
        failed = self._folder("1-a", 100)
        cancelled = self._folder("2-a", 100)
        done = self._folder("3-a", 0)
        orphan = self._folder("4-a", 0)
        rows = [{"id": 1, "state": "failed", "tmp_dir": str(failed)},
                {"id": 2, "state": "cancelled", "tmp_dir": str(cancelled)},
                {"id": 3, "state": "done", "tmp_dir": str(done)}]
        self.assertEqual(workdir.sweep(rows, None), [3])
        self.assertTrue(failed.is_dir() and cancelled.is_dir())
        self.assertFalse(done.exists() or orphan.exists())

    def test_sweep_with_cleanup_on_drops_old_ones_but_never_live_or_paused(self):
        old = self._folder("1-a", 30)
        fresh = self._folder("2-a", 1)
        paused = self._folder("3-a", 30)
        live = self._folder("4-a", 30)
        rows = [{"id": 1, "state": "failed", "tmp_dir": str(old)},
                {"id": 2, "state": "failed", "tmp_dir": str(fresh)},
                {"id": 3, "state": "paused", "tmp_dir": str(paused)},
                {"id": 4, "state": "failed", "tmp_dir": str(live)}]
        cleared = workdir.sweep(rows, 24, runner_alive=lambda jid: jid == 4)
        self.assertEqual(cleared, [1])
        self.assertTrue(fresh.is_dir() and paused.is_dir() and live.is_dir())


def _job(work, jid=None):
    job = App.__new__(App).create_job(
        stream_url="http://127.0.0.1:9/v.m3u8", capture=fresh_capture(),
        mode="full", start=None, end=None, exact=False, quality="", title="T",
        filename_base="T", out_dir=work, page_url="https://page.test/x",
        is_master=False)
    if jid is not None:
        job.id = jid
    return job


class EngineCleanupTest(unittest.TestCase):
    """Amendment C1 through the real engine (recover_interrupted at start)."""

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-c1-")
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))

    def _engine(self, **settings):
        s = store_settings.Settings(output_dir=os.path.join(self.work, "out"), **settings)
        engine, _ = make_engine(self, self.work, s)
        engine.links = LinkStore(Path(self.work) / "links", capture_factory=type(fresh_capture()))
        return engine

    def _old_failed(self, engine, jid, hours_old=100):
        folder = Path(self.work, "jobs", f"{jid}-old")
        folder.mkdir(parents=True)
        (folder / "v00000000.seg").write_bytes(b"part")
        job = _job(self.work, jid)
        engine.links.save(job)
        engine.history.insert(jid, dict(title="T", state="failed", tmp_dir=str(folder)))
        old = time.time() - hours_old * 3600
        os.utime(folder, (old, old))
        os.utime(engine.links.path(jid), (old, old))
        db = sqlite3.connect(str(engine.history.path))    # age the row on disk
        db.execute("UPDATE jobs SET last_attempt=? WHERE id=?", (old, jid))
        db.commit()
        db.close()
        return folder

    def test_default_keeps_parts_links_and_rows_at_any_age(self):
        engine = self._engine()
        folder = self._old_failed(engine, 21)
        engine.recover_interrupted()
        self.assertTrue(folder.is_dir(), "a kept part was deleted with cleanup off")
        self.assertTrue(engine.links.exists(21))
        self.assertEqual([r["id"] for r in engine.history.recent(10)], [21])

    def test_switch_on_cleans_old_parts_links_and_unfinished_rows(self):
        engine = self._engine(auto_clean_partials=True, partials_keep_hours=24)
        folder = self._old_failed(engine, 22)
        fresh = self._old_failed(engine, 23, hours_old=1)
        engine.recover_interrupted()
        self.assertFalse(folder.exists())
        self.assertFalse(engine.links.exists(22))
        self.assertEqual([r["id"] for r in engine.history.recent(10)], [23])
        self.assertTrue(fresh.is_dir())

    def test_start_over_is_refused_while_the_runner_is_alive(self):
        engine = self._engine()
        folder = Path(self.work, "jobs", "31-live")
        folder.mkdir(parents=True)
        release = threading.Event()
        runner = threading.Thread(target=release.wait, daemon=True)
        runner.start()
        self.addCleanup(release.set)
        job = _job(self.work, 31)
        job.tmp_dir = str(folder)
        engine.register(job, runner=runner)
        # the real Start over path (rebind), not the
        # dead discard_partials; no 5 s wait for the runner here
        from unittest import mock
        with mock.patch.object(engine, "join_runner"):
            self.assertFalse(engine.start_over(31))
        self.assertTrue(folder.is_dir(), "parts were deleted under a live runner")
        self.assertEqual(job.tmp_dir, str(folder))


if __name__ == "__main__":
    unittest.main()
