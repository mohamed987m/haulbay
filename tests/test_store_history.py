"""app/store/history - versioned migrations with a one-time
backup, corrupt-file recovery, WAL, private permissions, batched progress
writes and prune rules. The old-schema (version 0) databases are built here
in the test, with rows in every state."""

import logging
import os
import shutil
import sqlite3
import stat
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests.platform_skips import assert_mode  # noqa: E402

from app.store.history import History  # noqa: E402
from tests.platform_skips import linux_only  # noqa: E402

STATES = ("queued", "preparing", "downloading", "paused", "merging", "waiting",
          "cancelling", "cancelled", "failed", "done")

# the jobs table as the oldest shipped history module wrote it (no
# last_attempt, no identity columns)
OLDEST_SCHEMA = """
    CREATE TABLE jobs(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT, page_url TEXT, stream_url TEXT, quality TEXT,
        mode TEXT, start REAL, end REAL, exact INTEGER,
        state TEXT, path TEXT, size INTEGER, tmp_dir TEXT,
        segments_total INTEGER DEFAULT 0, segments_done INTEGER DEFAULT 0,
        error TEXT, keep INTEGER DEFAULT 0,
        created REAL, updated REAL)
"""
LEGACY_IDENTITY = ("ALTER TABLE jobs ADD COLUMN last_attempt REAL",
                   "ALTER TABLE jobs ADD COLUMN identity_page TEXT",
                   "ALTER TABLE jobs ADD COLUMN identity_stream TEXT",
                   "ALTER TABLE jobs ADD COLUMN identity_duration REAL")


def build_v0(path, identity=True):
    """A version-0 database with one row per state; identity=True adds the
    older columns (the newest version-0 layout)."""
    db = sqlite3.connect(str(path))
    db.execute(OLDEST_SCHEMA)
    if identity:
        for sql in LEGACY_IDENTITY:
            db.execute(sql)
    for i, state in enumerate(STATES, start=1):
        path_value = f"/data/Videos/Clip {i}.mp4" if state == "done" else ""
        row = dict(id=i, title=f"Page {i}", page_url="https://page.example.invalid/w",
                   stream_url="https://cdn.example.invalid/v.m3u8", quality="720p",
                   mode="full", start=None, end=None, exact=0, state=state,
                   path=path_value, size=1000 + i, tmp_dir=f"/tmp/jobs/{i}-x",
                   segments_total=10, segments_done=i, error="e" if state == "failed" else None,
                   keep=1 if state in ("failed", "done") else 0,
                   created=100.0 + i, updated=200.0 + i)
        if identity:
            row.update(last_attempt=300.0 + i, identity_page=f"p{i}",
                       identity_stream=f"s{i}", identity_duration=60.0 + i)
        cols = ",".join(row)
        db.execute(f"INSERT INTO jobs({cols}) VALUES({','.join('?' * len(row))})",
                   tuple(row.values()))
    db.commit()
    db.close()


def raw_rows(path):
    db = sqlite3.connect(str(path))
    db.row_factory = sqlite3.Row
    try:
        return {r["id"]: dict(r) for r in db.execute("SELECT * FROM jobs")}
    finally:
        db.close()


def user_version(path):
    db = sqlite3.connect(str(path))
    try:
        return db.execute("PRAGMA user_version").fetchone()[0]
    finally:
        db.close()


class StoreTestCase(unittest.TestCase):
    def setUp(self):
        self.work = Path(tempfile.mkdtemp(prefix="sg-store-"))
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))
        self.db = self.work / "history.db"


class MigrationTest(StoreTestCase):
    def test_v0_with_identity_keeps_every_row_and_column(self):
        build_v0(self.db)
        before = raw_rows(self.db)
        hist = History(self.db)
        self.assertEqual(hist.schema_version, 8)   # kind; Queues
        after = raw_rows(self.db)
        self.assertEqual(set(after), set(before))
        for jid, old in before.items():
            for col, value in old.items():
                if col == "state" and value == "waiting":
                    value = "needs_link"       # renamed by schema version 2
                self.assertEqual(after[jid][col], value, f"row {jid} column {col}")
        self.assertEqual(after[10]["name"], "Clip 10")         # stem of the file
        self.assertIsNone(after[10]["name_is_default"])        # unknown for old files
        self.assertEqual(after[3]["name"], "Page 3")           # no file: the title
        self.assertEqual(after[3]["name_is_default"], 1)

    def test_oldest_v0_gains_the_legacy_columns_too(self):
        build_v0(self.db, identity=False)
        hist = History(self.db)
        rows = {r["id"]: r for r in hist.recent(100)}
        self.assertEqual(len(rows), len(STATES))
        self.assertEqual(rows[1]["last_attempt"], 201.0)       # COALESCE(updated)
        self.assertIsNone(rows[1]["identity_page"])
        self.assertEqual(rows[1]["name"], "Page 1")

    def test_new_rows_carry_name_and_default_flag(self):
        hist = History(self.db)
        hist.insert(1, dict(title="Page", name="My clip", name_is_default=False,
                            state="queued"))
        hist.insert(2, dict(title="Page", name="Page", name_is_default=True))
        rows = {r["id"]: r for r in hist.recent(10)}
        self.assertEqual((rows[1]["name"], rows[1]["name_is_default"]), ("My clip", 0))
        self.assertEqual(rows[2]["name_is_default"], 1)

    def test_reopening_a_migrated_database_changes_nothing(self):
        build_v0(self.db)
        History(self.db).recent(1)
        first = raw_rows(self.db)
        hist = History(self.db)
        self.assertEqual(hist.schema_version, 8)
        self.assertEqual(raw_rows(self.db), first)


class BackupTest(StoreTestCase):
    def test_backup_is_the_untouched_v0_file_made_once(self):
        build_v0(self.db)
        before = raw_rows(self.db)
        History(self.db)
        bak = self.work / "history.db.bak-0"
        self.assertTrue(bak.is_file())
        self.assertEqual(user_version(bak), 0)
        self.assertEqual(raw_rows(bak), before)
        assert_mode(self, bak, 0o600)
        stamp = (bak.stat().st_mtime_ns, bak.read_bytes())
        History(self.db)
        self.assertEqual((bak.stat().st_mtime_ns, bak.read_bytes()), stamp)
        self.assertEqual(sorted(p.name for p in self.work.glob("*.bak-*")),
                         ["history.db.bak-0", "history.db.bak-1",
                          "history.db.bak-2", "history.db.bak-3",
                          "history.db.bak-4", "history.db.bak-5", "history.db.bak-6",
                          "history.db.bak-7"])

    def test_existing_backup_is_never_overwritten(self):
        build_v0(self.db)
        bak = self.work / "history.db.bak-0"
        bak.write_bytes(b"an older backup")
        History(self.db)
        self.assertEqual(bak.read_bytes(), b"an older backup")

    def test_fresh_database_needs_no_backup(self):
        hist = History(self.db)
        self.assertEqual(hist.schema_version, 8)
        self.assertEqual(list(self.work.glob("*.bak-*")), [])


class CorruptFileTest(StoreTestCase):
    def test_garbage_file_is_moved_aside_and_a_new_one_starts(self):
        self.db.write_bytes(b"this is not a database " * 200)
        with self.assertLogs("haulbay", level="WARNING") as logs:
            hist = History(self.db)
        moved = self.work / "history.db.corrupt-1"
        self.assertEqual(hist.recovered_from, moved)
        self.assertTrue(moved.read_bytes().startswith(b"this is not a database"))
        self.assertEqual(len(logs.output), 1)
        self.assertNotIn("http", logs.output[0])
        hist.insert(1, dict(title="T"))
        self.assertEqual(len(hist.recent(5)), 1)

    def test_a_second_corrupt_file_gets_the_next_number(self):
        (self.work / "history.db.corrupt-1").write_bytes(b"old")
        self.db.write_bytes(b"\x00garbage" * 100)
        hist = History(self.db)
        self.assertEqual(hist.recovered_from, self.work / "history.db.corrupt-2")
        self.assertEqual((self.work / "history.db.corrupt-1").read_bytes(), b"old")

    def test_a_healthy_database_reports_no_recovery(self):
        self.assertIsNone(History(self.db).recovered_from)


@linux_only("POSIX file modes (0600 / 0700); on Windows the profile's ACL keeps the files private (app/platform/private.py)")
class FileModeTest(StoreTestCase):
    def test_wal_and_private_permissions(self):
        folder = self.work / "state" / "haulbay"
        hist = History(folder / "history.db")
        hist.insert(1, dict(title="T"))
        self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((folder / "history.db").stat().st_mode), 0o600)
        db = sqlite3.connect(str(folder / "history.db"))
        try:
            self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        finally:
            db.close()
        for side in folder.glob("history.db-*"):
            self.assertEqual(stat.S_IMODE(side.stat().st_mode), 0o600, side.name)


class ProgressBatchingTest(StoreTestCase):
    def setUp(self):
        super().setUp()
        self.now = [1000.0]
        self.hist = History(self.db, clock=lambda: self.now[0])
        self.hist.insert(7, dict(title="T", state="downloading", segments_total=20))

    def _done(self):
        return raw_rows(self.db)[7]["segments_done"]

    def test_ten_updates_in_one_second_are_one_write(self):
        start = self.hist.writes
        for i in range(1, 11):
            self.now[0] += 0.1
            self.hist.update(7, segments_done=i)
        self.assertEqual(self.hist.writes - start, 1)
        self.assertEqual(self._done(), 10)

    def test_a_state_change_writes_at_once_with_the_pending_progress(self):
        self.now[0] += 0.2
        self.hist.update(7, segments_done=3)
        self.assertEqual(self._done(), 0)
        self.hist.update(7, "paused")
        row = raw_rows(self.db)[7]
        self.assertEqual((row["state"], row["segments_done"]), ("paused", 3))

    def test_flush_and_reads_write_what_is_pending(self):
        self.now[0] += 0.2
        self.hist.update(7, segments_done=5, size=4096)
        self.assertEqual(self._done(), 0)
        self.hist.flush()
        row = raw_rows(self.db)[7]
        self.assertEqual((row["segments_done"], row["size"]), (5, 4096))
        self.now[0] += 0.1
        self.hist.update(7, segments_done=6)
        self.assertEqual(self.hist.recent(1)[0]["segments_done"], 6)

    def test_close_flushes(self):
        self.now[0] += 0.2
        self.hist.update(7, segments_done=9)
        self.hist.close()
        self.assertEqual(self._done(), 9)

    def test_progress_of_different_jobs_is_batched_per_job(self):
        self.hist.insert(8, dict(title="U"))
        start = self.hist.writes
        self.now[0] += 1.5
        self.hist.update(7, segments_done=1)
        self.hist.update(8, segments_done=1)
        self.assertEqual(self.hist.writes - start, 2)


class PruneAndUnfinishedTest(StoreTestCase):
    def test_failed_then_done_row_is_pruned_and_unfinished_never(self):
        build_v0(self.db)      # done row 10 has keep=1 (failed once, then done)
        hist = History(self.db)
        hist.prune_success(keep=0)
        ids = {r["id"] for r in hist.recent(100)}
        self.assertNotIn(10, ids, "a done row that once failed was kept forever")
        self.assertEqual(ids, set(range(1, 10)))

    def test_prune_keeps_the_newest_done_rows(self):
        hist = History(self.db)
        for jid in range(1, 5):
            hist.insert(jid, dict(title=f"r{jid}", state="done"))
        hist.prune_success(keep=2)
        self.assertEqual(len(hist.recent(10)), 2)

    def test_unfinished_includes_cancelling(self):
        build_v0(self.db)
        states = {r["state"] for r in History(self.db).unfinished()}
        self.assertEqual(states, {"queued", "preparing", "downloading", "paused",
                                  "merging", "needs_link", "cancelling"})

    def test_failed_state_no_longer_sets_keep(self):
        hist = History(self.db)
        hist.insert(1, dict(title="T"))
        hist.update(1, "failed", error="boom")
        self.assertEqual(raw_rows(self.db)[1]["keep"], 0)


class LogLineTest(StoreTestCase):
    def test_recovery_line_names_no_title(self):
        self.db.write_bytes(b"x" * 4096)
        with self.assertLogs("haulbay", level="WARNING") as logs:
            History(self.db)
        self.assertNotIn("Page", logs.output[0])
        self.assertIn("history.db.corrupt-1", logs.output[0])
        logging.getLogger("haulbay").debug("end")


if __name__ == "__main__":
    unittest.main()
