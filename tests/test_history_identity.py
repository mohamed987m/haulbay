"""History keeps a video identity (hashes and the
probed duration only, never a URL) for FULL downloads; cuts leave it NULL.
An old database without the columns is migrated in place."""

import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app import identity
from app.context import App
from app.store.history import History
from test_pipeline import fresh_capture
from helpers import make_engine

PAGE = "https://video.example.invalid/watch?v=abc123&utm_source=x"
STREAM = "http://127.0.0.1:9/hls/sig/SECRETSIG/master.m3u8?token=SECRETTOK"


def old_schema_db(path: str) -> None:
    """The jobs table as it was in older versions (before identity and last_attempt)."""
    db = sqlite3.connect(path)
    db.execute("""CREATE TABLE jobs(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT, page_url TEXT, stream_url TEXT, quality TEXT,
        mode TEXT, start REAL, end REAL, exact INTEGER,
        state TEXT, path TEXT, size INTEGER, tmp_dir TEXT,
        segments_total INTEGER DEFAULT 0, segments_done INTEGER DEFAULT 0,
        error TEXT, keep INTEGER DEFAULT 0, created REAL, updated REAL)""")
    db.execute("INSERT INTO jobs(id,title,mode,state,created,updated) "
               "VALUES(1,'old one','full','done',100,100)")
    db.execute("INSERT INTO jobs(id,title,mode,state,created,updated) "
               "VALUES(2,'old two','range','failed',200,200)")
    db.commit()
    db.close()


class HistoryIdentityTest(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-hist-ident-")
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))

    def test_old_schema_is_migrated_and_rows_still_list(self):
        path = os.path.join(self.work, "old.db")
        old_schema_db(path)
        hist = History(path)
        cols = {row[1] for row in hist._db.execute("PRAGMA table_info(jobs)")}
        for col in ("identity_page", "identity_stream", "identity_duration"):
            self.assertIn(col, cols)
        rows = hist.recent(10)
        self.assertEqual(sorted(r["title"] for r in rows), ["old one", "old two"])
        self.assertTrue(all(r["identity_page"] is None for r in rows))
        History(path)  # a second open must not fail on existing columns

    def _job(self, mode, start=None, end=None, duration=600.0):
        return App.__new__(App).create_job(
            stream_url=STREAM, capture=fresh_capture(), mode=mode,
            start=start, end=end, exact=False, quality="", title="Ident",
            filename_base="Ident", out_dir=self.work, page_url=PAGE,
            is_master=False, duration=duration,
            identity_content="120:30=1000,60=2000")

    def _row(self, engine, job):
        return next(r for r in engine.history.recent(20) if r["id"] == job.id)

    def test_full_download_stores_hashes_and_duration_only(self):
        engine, _s = make_engine(self, self.work)
        job = self._job("full")
        engine.submit(job)
        row = self._row(engine, job)
        want = identity.identity_of(PAGE, STREAM, 600.0, variant=None)
        self.assertEqual(row["identity_page"], want.page_hash)
        self.assertEqual(row["identity_stream"], want.stream_hash)
        self.assertEqual(row["identity_duration"], 600.0)
        stored = " ".join(str(row[k]) for k in
                          ("identity_page", "identity_stream", "identity_duration"))
        for fragment in ("example", "abc123", "SECRETSIG", "SECRETTOK", "127.0.0.1"):
            self.assertNotIn(fragment, stored)

    def test_cut_leaves_identity_null(self):
        engine, _s = make_engine(self, self.work)
        job = self._job("range", start=10.0, end=20.0)
        engine.submit(job)
        row = self._row(engine, job)
        self.assertIsNone(job.identity)
        for k in ("identity_page", "identity_stream", "identity_duration"):
            self.assertIsNone(row[k])

    def test_adopted_history_row_keeps_identity(self):
        engine, _s = make_engine(self, self.work)
        job = self._job("full")
        engine.submit(job)
        engine.cancel(job.id)
        row = self._row(engine, job)
        restarted, _s2 = make_engine(self, self.work)
        revived = restarted.adopt_history(row)
        self.assertTrue(identity.same_video(
            revived.identity, identity.identity_of(PAGE, "", 600.5, variant=None,
                                                   content="120:30=1000,60=2000")))



class FingerprintHistoryTest(unittest.TestCase):
    """The content fingerprint is kept with the row (no
    address text) and comes back after a restart; an older database gets
    the column and keeps its rows."""

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-hist-fp-")
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))

    def test_the_fingerprint_is_stored_and_comes_back_after_a_restart(self):
        engine, _s = make_engine(self, self.work)
        job = App.__new__(App).create_job(
            stream_url=STREAM, capture=fresh_capture(), mode="full", start=None, end=None,
            exact=False, quality="", title="Fp", filename_base="Fp", out_dir=self.work,
            page_url=PAGE, is_master=False, duration=600.0,
            identity_content="150:37=1000,75=2000")
        engine.submit(job)
        engine.cancel(job.id)
        row = next(r for r in engine.history.recent(20) if r["id"] == job.id)
        self.assertEqual(row["identity_content"], "150:37=1000,75=2000")
        restarted, _s2 = make_engine(self, self.work)
        revived = restarted.adopt_history(row)
        self.assertEqual(revived.identity.content, "150:37=1000,75=2000")

    def test_an_older_database_gets_the_column_and_keeps_its_rows(self):
        path = os.path.join(self.work, "old.db")
        old_schema_db(path)
        hist = History(path)
        db = sqlite3.connect(path)
        cols = {row[1] for row in db.execute("PRAGMA table_info(jobs)")}
        db.close()
        self.assertIn("identity_content", cols)
        self.assertEqual(sorted(r["title"] for r in hist.recent(10)), ["old one", "old two"])
        self.assertTrue(all(r["identity_content"] is None for r in hist.recent(10)))


if __name__ == "__main__":
    unittest.main()
