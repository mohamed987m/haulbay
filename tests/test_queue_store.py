"""History step v5 (queues, each row's queue and place),
the queue rows, and the new settings key."""

import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.store.history import History  # noqa: E402
from app.store import settings as cfg  # noqa: E402
from test_store_history import STATES, build_v0, raw_rows  # noqa: E402


class StepV5Test(unittest.TestCase):
    def setUp(self):
        self.work = Path(tempfile.mkdtemp(prefix="hb-qstore-"))
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))
        self.db = self.work / "history.db"

    def test_every_row_is_kept_and_unfinished_rows_join_the_main_queue(self):
        build_v0(self.db)
        History(self.db).recent(1)          # every step, then undo step 5: a true v4 file
        db = sqlite3.connect(str(self.db))
        db.execute("ALTER TABLE jobs DROP COLUMN queue_id")
        db.execute("ALTER TABLE jobs DROP COLUMN queue_pos")
        db.execute("DROP TABLE queues")
        db.execute("PRAGMA user_version=4")
        db.commit()
        db.close()
        for bak in self.work.glob("*.bak-*"):
            bak.unlink()
        before = raw_rows(self.db)
        hist = History(self.db)
        self.assertEqual(hist.schema_version, 8)
        after = raw_rows(self.db)
        self.assertEqual(set(after), set(before))
        for jid, old in before.items():
            for col, value in old.items():
                if col in ("queue_id", "queue_pos"):
                    continue
                self.assertEqual(after[jid][col], value, f"row {jid} column {col}")
        for jid, row in after.items():
            if row["state"] == "done":
                self.assertIsNone(row["queue_id"], jid)
            else:
                self.assertEqual((row["queue_id"], row["queue_pos"]), (1, float(jid)), jid)
        self.assertEqual([q["name"] for q in hist.queue_rows()], ["Main queue"])
        self.assertTrue((self.work / "history.db.bak-4").is_file())

    def test_a_fresh_database_has_the_main_queue_and_no_backup(self):
        hist = History(self.db)
        self.assertEqual(hist.schema_version, 8)
        self.assertEqual([(q["id"], q["name"]) for q in hist.queue_rows()], [(1, "Main queue")])
        self.assertEqual(list(self.work.glob("*.bak-*")), [])
        self.assertEqual(hist.max_queue_pos(1), 0.0)

    def test_members_are_unfinished_rows_in_place_order(self):
        build_v0(self.db)
        hist = History(self.db)
        hist.update(2, queue_pos=99.0)
        ids = [r["id"] for r in hist.queue_members(1)]
        self.assertNotIn(len(STATES), ids)              # the done row
        self.assertEqual(ids[-1], 2)
        self.assertEqual(len(ids), len(STATES) - 1)

    def test_a_secondary_queue_is_saved_and_deleting_it_keeps_its_rows(self):
        hist = History(self.db)
        qid = hist.save_queue(dict(name="Night", max_running=1, connections=None,
                                   enabled=True, repeat=False, remember=True,
                                   start_at="2026-11-10T01:00", after="quit"))
        hist.insert(1, dict(title="t", state="cancelled", queue_id=qid, queue_pos=1.0))
        row = [q for q in hist.queue_rows() if q["id"] == qid][0]
        self.assertEqual((row["name"], row["max_running"], row["enabled"], row["after"]),
                         ("Night", 1, 1, "quit"))
        hist.save_queue(dict(row, name="Late"))
        self.assertIn("Late", [q["name"] for q in hist.queue_rows()])
        hist.delete_queue(qid)
        self.assertEqual([q["id"] for q in hist.queue_rows()], [1])
        self.assertEqual(hist.recent(5)[0]["queue_id"], 1)
        hist.delete_queue(1)                            # the main queue stays
        self.assertEqual([q["id"] for q in hist.queue_rows()], [1])


class QueueOptionsTest(unittest.TestCase):
    """0.6.5 v6: a queue's own retries, speed limits and Convert to
    MP4; empty means the main setting."""

    def setUp(self):
        self.work = Path(tempfile.mkdtemp(prefix="hb-qopt-"))
        self.addCleanup(shutil.rmtree, self.work, True)
        self.db = self.work / "history.db"

    def test_an_older_database_gains_the_columns_empty(self):
        build_v0(self.db)
        hist = History(self.db)
        self.assertEqual(hist.schema_version, 8)
        row = hist.queue_rows()[0]
        self.assertEqual([row[k] for k in ("retries", "limit_all", "limit_each",
                                           "convert_mp4")], [None] * 4)

    def test_the_queues_own_values_are_saved(self):
        hist = History(self.db)
        qid = hist.save_queue(dict(name="Night", retries=0, limit_all=512,
                                   limit_each=None, convert_mp4=True))
        row = [q for q in hist.queue_rows() if q["id"] == qid][0]
        self.assertEqual((row["retries"], row["limit_all"], row["limit_each"],
                          row["convert_mp4"]), (0, 512, None, 1))


class SettingsKeysTest(unittest.TestCase):
    def test_defaults_and_bad_values(self):
        s = cfg.Settings()
        self.assertEqual((s.max_running, s.retries), (2, 3))   # the user's defaults
        self.assertEqual(cfg.Settings(max_running=0).max_running, 2)
        self.assertEqual(cfg.Settings(max_running=11).max_running, 2)
        self.assertEqual(cfg.Settings(retries=-1).retries, 3)
        self.assertEqual(cfg.Settings(retries=0).retries, 0)


if __name__ == "__main__":
    unittest.main()
