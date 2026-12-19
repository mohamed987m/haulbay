"""An old history.db must open with the current code - no crash,
old rows kept, new jobs continue the id sequence (no UNIQUE collision)."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

from app.store.history import History  # noqa: E402
from helpers import sandbox_paths, stop_runners  # noqa: E402


# The jobs table and insert of the first history module, built here so
# the test needs no git tag (the public copy has no history).
OLD_SCHEMA = """
    CREATE TABLE IF NOT EXISTS jobs(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT, page_url TEXT, stream_url TEXT, quality TEXT,
        mode TEXT, start REAL, end REAL, exact INTEGER,
        state TEXT, path TEXT, size INTEGER, tmp_dir TEXT,
        segments_total INTEGER DEFAULT 0, segments_done INTEGER DEFAULT 0,
        error TEXT, keep INTEGER DEFAULT 0,
        created REAL, updated REAL)
"""


class _OldHistory:
    """What the first History wrote: no last_attempt, no identity."""

    def __init__(self, path):
        import sqlite3

        self._db = sqlite3.connect(str(path))
        self._db.execute(OLD_SCHEMA)
        self._db.commit()

    def insert(self, job_id, data):
        import time

        now = time.time()
        self._db.execute(
            """INSERT INTO jobs(id,title,page_url,stream_url,quality,mode,start,end,
                                  exact,state,path,size,tmp_dir,segments_total,
                                  segments_done,error,keep,created,updated)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (job_id, data.get("title"), data.get("page_url"),
             data.get("stream_url"), data.get("quality"), data.get("mode"),
             data.get("start"), data.get("end"), int(bool(data.get("exact"))),
             data.get("state", "queued"), data.get("path"), data.get("size"),
             data.get("tmp_dir"), data.get("segments_total", 0),
             data.get("segments_done", 0), data.get("error"),
             int(bool(data.get("keep", 0))), now, now))
        self._db.commit()


def load_old_history(tmpdir):
    """The first history schema, as a tiny stand-in module."""
    return type("old_history", (), {"History": _OldHistory})


def seed_old_db(old, db_path):
    h = old.History(db_path)
    h.insert(41, dict(title="Old done", page_url="https://page.test/old",
                      stream_url="https://cdn.test/old.m3u8", quality="720p",
                      mode="full", start=None, end=None, exact=False,
                      state="done", path="/tmp/old.mp4", size=7, tmp_dir="",
                      segments_total=4, segments_done=4, error=None, keep=0))
    h.insert(42, dict(title="Old interrupted", page_url="https://page.test/x",
                      stream_url="https://cdn.test/x.m3u8", quality="360p",
                      mode="range", start=1.0, end=2.0, exact=False,
                      state="downloading", path="", size=0, tmp_dir="/tmp/stale",
                      segments_total=9, segments_done=3, error=None, keep=0))
    return h


class OldDatabaseCompatTest(unittest.TestCase):
    def test_old_rows_survive_and_ids_continue(self):
        work = tempfile.mkdtemp(prefix="sg-compat-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        sandbox_paths(self)   # the submitted job writes links and records
        old = load_old_history(work)
        db = os.path.join(work, "history.db")
        seed_old_db(old, db)

        # open with the CURRENT code: must not crash, rows kept
        history = History(db)
        rows = {r["id"]: r for r in history.recent(10)}
        self.assertIn(41, rows)
        self.assertIn(42, rows)
        self.assertEqual(rows[41]["title"], "Old done")
        self.assertEqual(rows[42]["state"], "downloading")
        self.assertEqual(history.max_id(), 42)
        self.assertEqual([r["id"] for r in history.unfinished()], [42])

        # a new engine on the old db continues the id sequence
        from app.store import settings as cfg
        from app.core.engine import JobEngine

        engine = JobEngine(cfg.Settings(output_dir=work), history,
                           lambda job: None)
        self.addCleanup(stop_runners, engine)   # before the paths are restored
        self.assertEqual(engine.next_id, 43)
        from app.context import App
        from app.hls.capture import Capture

        job = App.__new__(App).create_job(
            stream_url="https://cdn.test/new.m3u8",
            capture=Capture(headers={}, user_agent="FF"),
            mode="full", start=None, end=None, exact=False, quality="",
            title="New", filename_base="New", out_dir=work,
            page_url="https://page.test/new", is_master=False)
        engine.submit(job)
        self.assertEqual(job.id, 43)
        self.assertTrue(any(r["id"] == 43 for r in history.recent(10)))
        engine.dismiss(job.id)


class CompatFixtureTest(unittest.TestCase):
    """The public export is a squashed repo without the
    old tag, so the old-schema fixture must not need git at all."""

    def test_old_schema_fixture_needs_no_git(self):
        from unittest import mock

        work = tempfile.mkdtemp(prefix="sg-compat-nogit-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        real_run = subprocess.run

        def no_git(cmd, *a, **k):
            if cmd and cmd[0] == "git":
                raise FileNotFoundError("git is not available in this test")
            return real_run(cmd, *a, **k)

        with mock.patch("subprocess.run", side_effect=no_git):
            old = load_old_history(work)
            db = os.path.join(work, "history.db")
            seed_old_db(old, db)
        rows = {r["id"]: r for r in History(db).recent(10)}
        self.assertEqual(sorted(rows), [41, 42])


if __name__ == "__main__":
    unittest.main()
