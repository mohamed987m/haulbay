"""Startup recovery. Rows the last session left running come
back `cancelled` with reason `recovered` (parts kept), a paused row too
(it once came back dead), no row is ever recovered to `failed`, and every changed row is
logged once without URL or title. No orphan sweep in a start
whose history database was unreadable and moved aside."""

import logging
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.core import recovery, states  # noqa: E402
from app.store import workdir  # noqa: E402
from app.store.history import History  # noqa: E402
from helpers import make_engine, sandbox_paths, sandboxed_xdg  # noqa: E402

TITLE = "Private Trip Title"

_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


class Lines(logging.Handler):
    def __init__(self):
        super().__init__()
        self.lines = []

    def emit(self, record):
        self.lines.append((record.levelno, record.getMessage()))


class RecoveryCase(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-recover-")
        self.addCleanup(shutil.rmtree, self.work, True)
        self.log = Lines()
        logger = logging.getLogger("haulbay")
        logger.addHandler(self.log)
        self.addCleanup(logger.removeHandler, self.log)
        self.addCleanup(logger.setLevel, logger.level)
        logger.setLevel(logging.INFO)

    def _row(self, history, jid, state, folder=True):
        tmp = ""
        if folder:
            tmp = str(workdir.new_folder(jid))
            os.makedirs(tmp)
            Path(tmp, "seg-00001.ts").write_bytes(b"x" * 10)
        history.insert(jid, {"title": TITLE, "mode": "full", "state": state,
                             "page_url": "https://page.example.invalid/w",
                             "stream_url": "https://cdn.example.invalid/v.m3u8",
                             "tmp_dir": tmp})
        return tmp


class StartupRecoveryTest(RecoveryCase):
    def test_every_state_at_start(self):
        engine, _ = make_engine(self, self.work)
        h = engine.history
        expected = {"queued": "cancelled", "preparing": "cancelled",
                    "downloading": "cancelled", "merging": "cancelled",
                    "cancelling": "cancelled", "needs_link": "cancelled",
                    "paused": "cancelled", "cancelled": "cancelled",
                    "failed": "failed", "done": "done"}
        folders = {}
        for jid, state in enumerate(expected, 1):
            folders[state] = self._row(h, jid, state, folder=state != "done")
        self.log.lines.clear()
        n = engine.recover_interrupted()
        self.assertEqual(n, 7)       # paused is recovered too
        rows = {r["id"]: r for r in h.recent(50)}
        for jid, state in enumerate(expected, 1):
            with self.subTest(state=state):
                self.assertEqual(rows[jid]["state"], expected[state])
                if state in recovery.TO_CANCELLED:
                    self.assertEqual(rows[jid]["reason"], "recovered")
                    self.assertTrue(Path(rows[jid]["tmp_dir"]).is_dir(),
                                    "the parts are kept")
                    self.assertTrue(rows[jid]["error"])
        info = [m for lvl, m in self.log.lines
                if lvl == logging.INFO and " -> " in m]
        self.assertEqual(sorted(info), sorted(
            f"job {jid}: {state} -> cancelled (recovered)"
            for jid, state in enumerate(expected, 1)
            if state in recovery.TO_CANCELLED))
        for _lvl, line in self.log.lines:
            self.assertNotIn("example.invalid", line)
            self.assertNotIn(TITLE, line)

    def test_no_row_is_ever_recovered_to_failed(self):
        engine, _ = make_engine(self, self.work)
        for jid, state in enumerate(states.UNFINISHED, 1):
            self._row(engine.history, jid, state)
        engine.recover_interrupted()
        got = {r["state"] for r in engine.history.recent(50)}
        self.assertNotIn("failed", got)
        self.assertEqual(got, {"cancelled"})     # no dead "paused"

    def test_a_recovered_row_is_continuable_and_a_paused_one_too(self):
        engine, _ = make_engine(self, self.work)
        self._row(engine.history, 1, "downloading")
        self._row(engine.history, 2, "paused")
        engine.recover_interrupted()
        rows = {r["id"]: r for r in engine.history.recent(5)}
        self.assertEqual(engine.adopt_history(rows[1]).state, "cancelled")
        # a paused row comes back stopped, continued with Continue
        self.assertEqual(engine.adopt_history(rows[2]).state, "cancelled")
        self.assertIn("cancelled", states.RESUMABLE)

    def test_a_download_added_paused_says_it_never_started(self):
        # "Add to queue": a row added paused
        # never ran, so "the parts are kept" would be wrong; Start queue
        # continues it as any recovered row
        engine, _ = make_engine(self, self.work)
        self._row(engine.history, 1, "paused", folder=False)
        engine.history.update(1, "paused", reason="added_paused")
        engine.recover_interrupted()
        row = {r["id"]: r for r in engine.history.recent(5)}[1]
        self.assertEqual((row["state"], row["reason"]), ("cancelled", "recovered"))
        self.assertEqual(row["error"], recovery.MESSAGE_ADDED_PAUSED)
        self.assertNotIn("parts are kept", row["error"])

    def test_a_second_start_changes_nothing(self):
        engine, _ = make_engine(self, self.work)
        self._row(engine.history, 1, "merging")
        self.assertEqual(engine.recover_interrupted(), 1)
        self.assertEqual(engine.recover_interrupted(), 0)


class MovedAsideDatabaseTest(RecoveryCase):
    """The rows of kept folders are in the moved file; sweep nothing."""

    def _orphan(self):
        folder = workdir.new_folder(77)
        os.makedirs(folder)
        Path(folder, "seg-00001.ts").write_bytes(b"x")
        return folder

    def test_no_sweep_after_a_corrupt_database(self):
        sandbox_paths(self, cache=self.work, db=os.path.join(self.work, "h.db"))
        db = Path(self.work, "h.db")
        db.write_bytes(b"this is not a database" * 50)
        folder = self._orphan()
        from app.context import App

        self.log.lines.clear()
        app = App()
        self.addCleanup(app.history.close)
        self.assertIsNotNone(app.history.recovered_from)
        self.assertTrue(folder.is_dir(), "a kept folder must survive")
        skipped = [m for _l, m in self.log.lines if "sweep skipped" in m]
        self.assertEqual(len(skipped), 1)

    def test_a_normal_start_still_sweeps_orphans(self):
        sandbox_paths(self, cache=self.work, db=os.path.join(self.work, "h.db"))
        folder = self._orphan()
        from app.context import App

        app = App()
        self.addCleanup(app.history.close)
        self.assertIsNone(app.history.recovered_from)
        self.assertFalse(folder.exists(), "an orphan without a row is swept")

    def test_with_cleanup_off_nothing_else_deletes_kept_parts(self):
        engine, settings = make_engine(self, self.work)
        self.assertFalse(settings.auto_clean_partials)
        tmp = self._row(engine.history, 5, "cancelled")
        old = 1_000_000.0      # a very old row: age alone must not delete it
        engine.history.update(5, None, last_attempt=old)
        engine.recover_interrupted()
        self.assertTrue(Path(tmp).is_dir())


if __name__ == "__main__":
    unittest.main()
