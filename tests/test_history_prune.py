"""prune_success removes only old DONE rows;
cancelled, failed and in-flight rows are never pruned. The
old `keep` flag no longer protects a done row (it was set on any failure and
never reset, so a job that failed once was kept forever)."""

import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.store.history import History


class PruneSuccessTest(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-prune-")
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))
        self.hist = History(os.path.join(self.work, "h.db"))

    def _add(self, jid, state, updated, keep=0):
        self.hist.insert(jid, dict(title=f"r{jid}", state=state, mode="full"))
        self.hist._db.execute("UPDATE jobs SET updated=?, keep=? WHERE id=?",
                              (updated, keep, jid))
        self.hist._db.commit()

    def _ids(self):
        return sorted(r["id"] for r in self.hist.recent(100))

    def test_only_old_done_rows_are_pruned(self):
        self._add(1, "done", 100)
        self._add(2, "done", 200)
        self._add(3, "done", 300)
        self._add(4, "cancelled", 50)
        self._add(5, "failed", 40, keep=0)
        self._add(6, "downloading", 30)
        self._add(7, "waiting", 20)
        self._add(8, "paused", 10)
        self.hist.prune_success(keep=1)
        self.assertEqual(self._ids(), [3, 4, 5, 6, 7, 8])

    def test_failed_once_done_rows_are_pruned_too(self):
        self._add(1, "done", 100, keep=1)
        self._add(2, "done", 200)
        self.hist.prune_success(keep=0)
        self.assertEqual(self._ids(), [])


if __name__ == "__main__":
    unittest.main()
