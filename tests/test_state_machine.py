"""One state machine. `JobEngine.transition` is the only writer
of a job's state; it checks the state table, logs one INFO
line per change (never a URL or title) and refuses an illegal move. The
history database moves to schema version 2 (`waiting` -> `needs_link`, a
`reason` column) with a `history.db.bak-1` backup."""

import ast
import http.server
import logging
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests.platform_skips import assert_mode  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.core import states  # noqa: E402
from app.core.job import Job, StreamInfo  # noqa: E402
from app.hls.capture import Capture  # noqa: E402
from app.store.history import History  # noqa: E402
from helpers import make_engine, sandboxed_xdg  # noqa: E402
from test_pipeline import (HAVE_FFMPEG, SiteHandler, fresh_capture,  # noqa: E402
                           make_site, wait_for)

ROOT = Path(__file__).resolve().parent.parent
TITLE = "Secret Holiday Title"
URL = "https://cdn.example.invalid/v/index.m3u8?sig=abc"
LINE = re.compile(r"^job (\d+): ([a-z_]+) -> ([a-z_]+) \(([a-z_]+)\)$")

# with the additions listed below
EXPECTED = {
    "queued": {"preparing", "paused", "cancelling", "failed", "needs_link"},
    "preparing": {"downloading", "needs_link", "failed", "paused",
                  "cancelling", "queued"},
    "downloading": {"merging", "paused", "failed", "needs_link",
                    "cancelling", "queued"},
    "paused": {"queued", "preparing", "downloading", "cancelling", "failed",
               "needs_link"},
    "merging": {"done", "failed", "cancelling"},
    "needs_link": {"queued", "cancelled", "failed"},
    "cancelling": {"cancelled"},
    "cancelled": {"queued", "needs_link"},
    "failed": {"queued", "needs_link"},
    "done": set(),
}

_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


class LogCapture(logging.Handler):
    def __init__(self):
        super().__init__()
        self.records = []

    def emit(self, record):
        self.records.append(record)

    def lines(self, level=logging.INFO):
        return [r.getMessage() for r in self.records if r.levelno == level]


def job_in(state: str, jid: int = 1) -> Job:
    return Job(stream=StreamInfo(playlist_url=URL, is_master=False,
                                 page_url="https://page.example.invalid/w",
                                 page_title=TITLE),
               capture=Capture(), title=TITLE, filename_base=TITLE,
               out_dir="/data/out", id=jid, state=state)


class EngineCase(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-states-")
        self.addCleanup(shutil.rmtree, self.work, True)
        self.events = []
        self.engine, _ = make_engine(self, self.work, on_event=self.events.append)
        self.log = LogCapture()
        logger = logging.getLogger("haulbay")
        logger.addHandler(self.log)
        self.addCleanup(logger.removeHandler, self.log)
        self.addCleanup(logger.setLevel, logger.level)
        logger.setLevel(logging.INFO)


class TransitionTableTest(EngineCase):
    def test_the_table_is_the_documented_one(self):
        self.assertEqual(set(states.TRANSITIONS), set(states.ALL))
        self.assertEqual({k: set(v) for k, v in states.TRANSITIONS.items()}, EXPECTED)

    def test_every_pair_is_allowed_or_refused_by_the_engine(self):
        jid = 0
        for old in states.ALL:
            for new in states.ALL:
                jid += 1
                with self.subTest(old=old, new=new):
                    job = self.engine.register(job_in(old, jid))
                    self.events.clear()
                    self.log.records.clear()
                    ok = self.engine.transition(job, new, "test")
                    want = new in EXPECTED[old]
                    self.assertEqual(ok, want)
                    self.assertEqual(job.state, new if want else old)
                    self.assertEqual(len(self.events), 1 if want else 0)
                    errors = self.log.lines(logging.ERROR)
                    if want:
                        self.assertEqual(errors, [])
                    else:
                        self.assertEqual(errors, [f"job {jid}: refused {old} -> {new} (test)"])

    def test_every_transition_logs_one_line_without_url_or_title(self):
        job = self.engine.register(job_in("queued", 7))
        path = [("preparing", "start"), ("downloading", "planned"),
                ("paused", "user_pause"), ("downloading", "user_resume"),
                ("needs_link", "link_expired"), ("queued", "fresh_link"),
                ("cancelling", "user_cancel"), ("cancelled", "user_cancel"),
                ("queued", "retry"), ("preparing", "start"),
                ("downloading", "planned"), ("merging", "downloaded"),
                ("done", "finished")]
        old = "queued"
        for new, reason in path:
            self.log.records.clear()
            self.assertTrue(self.engine.transition(job, new, reason, error=None))
            info = self.log.lines()
            self.assertEqual(info, [f"job 7: {old} -> {new} ({reason})"])
            for line in info:
                self.assertRegex(line, LINE)
                self.assertNotIn("example.invalid", line)
                self.assertNotIn(TITLE, line)
            self.assertEqual(job.reason, reason)
            old = new

    def test_the_store_row_follows_with_state_and_reason(self):
        job = job_in("queued")
        self.engine.history.insert(job.id, self.engine.history_row(job))
        self.engine.register(job)
        self.engine.transition(job, "failed", "error", error="It broke.")
        row = self.engine.history.recent()[0]
        self.assertEqual((row["state"], row["reason"], row["error"]),
                         ("failed", "error", "It broke."))
        self.assertEqual(job.error, "It broke.")


class AdoptKeepsStateTest(EngineCase):
    def test_adopt_keeps_paused_cancelled_and_needs_link(self):
        for jid, stored, want in ((31, "cancelled", "cancelled"),
                                  (32, "paused", "paused"),
                                  (33, "waiting", "needs_link"),
                                  (34, "failed", "failed"),
                                  (35, "downloading", "failed")):
            with self.subTest(stored=stored):
                job = self.engine.adopt_history({
                    "id": jid, "state": stored, "title": TITLE, "mode": "full",
                    "stream_url": URL, "page_url": "https://page.example.invalid/w"})
                self.assertEqual(job.state, want)

    def test_cancel_of_a_paused_row_without_runner_ends_cancelled(self):
        job = self.engine.adopt_history({"id": 40, "state": "paused", "title": TITLE,
                                         "mode": "full", "stream_url": URL})
        self.engine.cancel(40)
        self.assertEqual(job.state, "cancelled")


def _is_style_option(path: Path, target) -> bool:
    """The check box's empty copy of a Qt style
    option in app/ui/theme.py (`empty.state`) is a widget state, not a job's."""
    return (path.as_posix().endswith("app/ui/theme.py")
            and isinstance(target.value, ast.Name) and target.value.id == "empty")


class NoDirectStateWritesTest(unittest.TestCase):
    """Static: no module assigns `<x>.state` except JobEngine.transition."""

    @staticmethod
    def writers(app_dir: Path) -> list[str]:
        found = []
        for path in sorted(app_dir.rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            owner = {}
            for node in ast.walk(tree):
                for child in ast.iter_child_nodes(node):
                    owner[child] = node
            for node in ast.walk(tree):
                targets = []
                if isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
                    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                hit = any(isinstance(t, ast.Attribute) and t.attr == "state"
                          and not _is_style_option(path, t)
                          for t in targets)
                if (isinstance(node, ast.Call) and getattr(node.func, "id", "") == "setattr"
                        and len(node.args) > 1
                        and getattr(node.args[1], "value", None) == "state"):
                    hit = True
                if not hit:
                    continue
                func = owner.get(node)
                while func is not None and not isinstance(func, ast.FunctionDef):
                    func = owner.get(func)
                where = f"{path.relative_to(app_dir.parent).as_posix()}:{node.lineno}"
                if func is None or func.name != "transition":
                    found.append(where)
        return found

    def test_only_transition_writes_job_state(self):
        self.assertEqual(self.writers(ROOT / "app"), [])

    def test_the_check_finds_a_direct_write(self):
        tmp = Path(tempfile.mkdtemp(prefix="sg-ast-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "app").mkdir()
        (tmp / "app" / "bad.py").write_text(
            "def f(job):\n    job.state = 'done'\n"
            "def g(job):\n    setattr(job, 'state', 'x')\n"
            "def transition(job):\n    job.state = 'ok'\n")
        self.assertEqual(self.writers(tmp / "app"), ["app/bad.py:2", "app/bad.py:4"])


def build_db(path: Path, version: int, rows) -> None:
    """An old-schema database built here (never a binary fixture)."""
    db = sqlite3.connect(str(path))
    db.execute("""CREATE TABLE jobs(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT, page_url TEXT, stream_url TEXT, quality TEXT,
        mode TEXT, start REAL, end REAL, exact INTEGER,
        state TEXT, path TEXT, size INTEGER, tmp_dir TEXT,
        segments_total INTEGER DEFAULT 0, segments_done INTEGER DEFAULT 0,
        error TEXT, keep INTEGER DEFAULT 0,
        created REAL, updated REAL)""")
    if version >= 1:
        for col, kind in (("last_attempt", "REAL"), ("identity_page", "TEXT"),
                          ("identity_stream", "TEXT"), ("identity_duration", "REAL"),
                          ("name", "TEXT"), ("name_is_default", "INTEGER")):
            db.execute(f"ALTER TABLE jobs ADD COLUMN {col} {kind}")
    for jid, state in rows:
        db.execute("INSERT INTO jobs(id,title,state,mode,created,updated) "
                   "VALUES(?,?,?,?,?,?)", (jid, f"row {jid}", state, "full", 1.0, 1.0))
    db.execute(f"PRAGMA user_version={version}")
    db.commit()
    db.close()


def states_of(path: Path) -> dict:
    db = sqlite3.connect(str(path))
    try:
        return dict(db.execute("SELECT id, state FROM jobs").fetchall())
    finally:
        db.close()


def version_of(path: Path) -> int:
    db = sqlite3.connect(str(path))
    try:
        return db.execute("PRAGMA user_version").fetchone()[0]
    finally:
        db.close()


class HistoryV2Test(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="sg-hv2-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.db = self.dir / "history.db"

    def test_v1_to_v2_maps_waiting_and_adds_reason_with_a_backup(self):
        build_db(self.db, 1, [(1, "waiting"), (2, "failed"), (3, "done")])
        h = History(self.db)
        self.addCleanup(h.close)
        self.assertEqual(h.schema_version, 8)   # each version adds columns on top of the last
        self.assertEqual({r["id"]: r["state"] for r in h.recent()},
                         {1: "needs_link", 2: "failed", 3: "done"})
        self.assertIn("reason", h.recent()[0])
        bak = self.dir / "history.db.bak-1"
        self.assertTrue(bak.is_file())
        self.assertEqual(states_of(bak)[1], "waiting")
        self.assertEqual(version_of(bak), 1)
        assert_mode(self, bak, 0o600)
        self.assertFalse((self.dir / "history.db.bak-0").exists())

    def test_v0_passes_v1_and_v2_in_one_start_with_both_backups(self):
        build_db(self.db, 0, [(1, "waiting"), (2, "cancelled")])
        h = History(self.db)
        self.addCleanup(h.close)
        self.assertEqual(h.schema_version, 8)   # each version adds columns on top of the last
        bak0 = self.dir / "history.db.bak-0"
        bak1 = self.dir / "history.db.bak-1"
        self.assertEqual((version_of(bak0), version_of(bak1)), (0, 1))
        self.assertLessEqual(bak0.stat().st_mtime_ns, bak1.stat().st_mtime_ns)
        self.assertEqual(states_of(bak0)[1], "waiting")
        self.assertEqual(states_of(bak1)[1], "waiting")
        self.assertEqual(states_of(self.db)[1], "needs_link")

    def test_an_existing_bak_1_is_never_overwritten(self):
        build_db(self.db, 1, [(1, "waiting")])
        bak = self.dir / "history.db.bak-1"
        bak.write_bytes(b"older backup")
        History(self.db).close()
        self.assertEqual(bak.read_bytes(), b"older backup")

    def test_needs_link_rows_count_as_unfinished(self):
        build_db(self.db, 1, [(1, "waiting")])
        h = History(self.db)
        self.addCleanup(h.close)
        self.assertEqual([r["id"] for r in h.unfinished()], [1])


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class PauseIsAStateTest(unittest.TestCase):
    """A pause during preparing is never overwritten by the runner."""

    @classmethod
    def setUpClass(cls):
        cls.site_root = tempfile.mkdtemp(prefix="sg-pause-")
        cls.site = make_site(cls.site_root, seconds=6)[0]
        handler = type("H", (SiteHandler,), {"site_dir": cls.site})
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        shutil.rmtree(cls.site_root, ignore_errors=True)

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-pause-run-")
        self.addCleanup(shutil.rmtree, self.work, True)
        os.environ["SG_TEST_DELAY"] = "0.8"
        self.addCleanup(os.environ.pop, "SG_TEST_DELAY", None)
        self.engine, self.settings = make_engine(self, self.work)

    def _job(self):
        from app.context import App

        return App.__new__(App).create_job(
            stream_url=self.base + "/out.m3u8", capture=fresh_capture(),
            mode="full", start=None, end=None, exact=False, quality="",
            title="Pause", filename_base="Pause", out_dir=self.settings.output_dir,
            page_url="https://page.test/watch/1", is_master=False)

    def test_pause_during_preparing_survives_and_resume_finishes(self):
        job = self.engine.submit(self._job())
        self.assertTrue(wait_for(lambda: job.state == "preparing", 10))
        self.engine.pause(job.id)
        self.assertEqual(job.state, "paused")
        time.sleep(2.0)      # the playlist arrived; the runner must wait
        self.assertEqual(job.state, "paused")
        self.assertEqual(self.engine.history.recent()[0]["state"], "paused")
        self.engine.resume(job.id)
        self.assertTrue(wait_for(lambda: job.state == "done", 60), job.error)

    def test_pause_right_after_submit_survives(self):
        job = self.engine.submit(self._job())
        self.engine.pause(job.id)
        time.sleep(2.5)      # planning is over; the runner waits
        self.assertEqual(job.state, "paused")
        self.engine.cancel(job.id)
        self.assertTrue(wait_for(lambda: job.state == "cancelled", 10), job.state)

if __name__ == "__main__":
    unittest.main()
