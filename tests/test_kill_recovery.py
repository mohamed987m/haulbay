"""Kill -9 mid-download, then start again.

The next start must reconcile the interruption: no leftover tmp folders, the
interrupted job listed as cancelled (reason recovered) with a plain message (never stuck
"downloading", never a traceback), and the next download must work.
"""

import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import sandbox_paths, sandboxed_xdg
from tests.platform_skips import KILLED

_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)

ROOT = Path(__file__).resolve().parent.parent
TESTS = Path(__file__).resolve().parent

# start a slow download and wait to be killed: prints STARTED once the job is
# really downloading, then blocks until the download ends (it never does here)
KILLRUN = """
import os, sys, time
sys.path.insert(0, {root!r})
sys.path.insert(0, {tests!r})
os.environ["SG_TEST_DELAY"] = "1.0"
from pathlib import Path
import app.platform.paths as C
C.cache_dir = lambda: Path({cache!r})
C.db_path = lambda: Path({db!r})
C.settings_path = lambda: Path({settings!r})
from app.context import App
from app.hls.capture import Capture
from test_pipeline import GOOD_HEADERS, make_site, start_server
from PySide6.QtWidgets import QApplication

site, dur = make_site(Path({work!r}), seconds=30)
httpd, base = start_server(site)
qt = QApplication.instance() or QApplication([])
app = App()
app.settings.output_dir = os.path.join({work!r}, "out")
os.makedirs(app.settings.output_dir, exist_ok=True)
cap = Capture(headers=dict(GOOD_HEADERS), user_agent="FF", captured_at=1,
              origin_host="127.0.0.1")
job = app.engine.submit(app.create_job(
    stream_url=base + "/out.m3u8", capture=cap, mode="full",
    start=None, end=None, exact=False, quality="", title="Doomed",
    filename_base="doomed", out_dir=app.settings.output_dir,
    page_url="https://page.test/x", is_master=False))
end = time.time() + 240
while time.time() < end:
    qt.processEvents()
    if job.state == "downloading" and job.segments_done >= 1:
        print("STARTED id=%s tmp=%s" % (job.id, job.tmp_dir), flush=True)
        break
    time.sleep(0.05)
# now wait to be killed
while True:
    qt.processEvents()
    time.sleep(0.2)
"""

# one normal download (the "next download works" half)
NEXT = """
import os, sys, time
sys.path.insert(0, {root!r})
sys.path.insert(0, {tests!r})
from pathlib import Path
import app.platform.paths as C
C.cache_dir = lambda: Path({cache!r})
C.db_path = lambda: Path({db!r})
C.settings_path = lambda: Path({settings!r})
from app.context import App
from app.hls.capture import Capture
from test_pipeline import GOOD_HEADERS, make_site, start_server, wait_for
from PySide6.QtWidgets import QApplication

site, dur = make_site(Path({work!r}), seconds=12)
httpd, base = start_server(site)
qt = QApplication.instance() or QApplication([])
app = App()
app.settings.output_dir = os.path.join({work!r}, "out")
os.makedirs(app.settings.output_dir, exist_ok=True)
cap = Capture(headers=dict(GOOD_HEADERS), user_agent="FF", captured_at=1,
              origin_host="127.0.0.1")
job = app.engine.submit(app.create_job(
    stream_url=base + "/out.m3u8", capture=cap, mode="full",
    start=None, end=None, exact=False, quality="", title="After",
    filename_base="after", out_dir=app.settings.output_dir,
    page_url="https://page.test/x", is_master=False))
wait_for(lambda: job.state in ("done", "failed", "cancelled"), 240)
print("STATE=%s" % job.state)
print("ERROR=%s" % (job.error or ""))
sys.exit(0 if job.state == "done" else 3)
"""


class KillRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="sg-kill-")
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        for sub in ("home", "cfg", "state", "cache", "runtime"):
            os.makedirs(os.path.join(self.root, sub), exist_ok=True)

    def _env(self):
        env = dict(os.environ)
        env["HOME"] = os.path.join(self.root, "home")
        env["XDG_CONFIG_HOME"] = os.path.join(self.root, "cfg")
        env["XDG_STATE_HOME"] = os.path.join(self.root, "state")
        env["XDG_CACHE_HOME"] = os.path.join(self.root, "cache")
        env["XDG_RUNTIME_DIR"] = os.path.join(self.root, "runtime")
        env["QT_QPA_PLATFORM"] = "offscreen"
        env.pop("HAULBAY_SOCK", None)
        return env

    def _paths(self):
        return {
            "cache": os.path.join(self.root, "cache"),
            "db": os.path.join(self.root, "state", "history.db"),
            "settings": os.path.join(self.root, "state", "settings.json"),
        }

    def _db_rows(self):
        db = sqlite3.connect(self._paths()["db"])
        try:
            return db.execute(
                "SELECT id, title, state, tmp_dir, error FROM jobs ORDER BY id"
            ).fetchall()
        finally:
            db.close()

    def _db_progress(self):
        db = sqlite3.connect(self._paths()["db"])
        try:
            row = db.execute(
                "SELECT segments_total, segments_done FROM jobs ORDER BY id LIMIT 1"
            ).fetchone()
        finally:
            db.close()
        return (row or (0, 0))

    def _job_dirs(self):
        jobs = Path(self._paths()["cache"]) / "haulbay" / "jobs"
        jobs2 = Path(self._paths()["cache"]) / "jobs"
        out = []
        for base in (jobs, jobs2):
            if base.is_dir():
                out.extend(sorted(base.glob("*")))
        return out

    def test_kill_minus_9_then_restart(self):
        p = self._paths()
        work = tempfile.mkdtemp(dir=self.root)
        child = subprocess.Popen(
            [sys.executable, "-c", KILLRUN.format(
                root=str(ROOT), tests=str(TESTS), work=work, **p)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, env=self._env(), cwd=str(ROOT))

        def stop():
            if child.poll() is None:
                child.kill()
            try:
                child.wait(timeout=30)
            except subprocess.TimeoutExpired:
                pass

        self.addCleanup(stop)
        started = ""
        end = time.time() + 240
        while time.time() < end:
            line = child.stdout.readline()
            if not line:
                break
            if "STARTED" in line:
                started = line.strip()
                break
        self.assertTrue(started, "the download never started")
        # kill while segments are still missing: poll the shared history db
        # (no wall-clock race - the child writes segments_done per segment)
        end = time.time() + 240
        killed = False
        while time.time() < end:
            rows = self._db_rows()
            if rows:
                _id, _t, state, _tmp, _e = rows[0]
                total, done = self._db_progress()
                if state == "downloading" and total >= 3 and 1 <= done < total - 1:
                    child.kill()          # SIGKILL; TerminateProcess on Windows
                    killed = True
                    break
            time.sleep(0.2)
        self.assertTrue(killed, "never saw a mid-download moment to kill")
        self.assertEqual(child.wait(timeout=60), KILLED)

        # the crash leftovers: a "downloading" row and a half-filled tmp dir
        rows = self._db_rows()
        self.assertEqual(len(rows), 1, rows)
        _id, _title, state, tmp_dir, _err = rows[0]
        self.assertEqual(state, "downloading")
        self.assertTrue(tmp_dir and os.path.isdir(tmp_dir),
                        "the killed download left no tmp dir behind")
        self.assertTrue([f for f in os.listdir(tmp_dir) if f.endswith(".seg")],
                        "the tmp dir has no segments in it")

        # restart: a fresh App on the same folders reconciles the crash
        from app.context import App as _App

        sandbox_paths(self, cache=p["cache"], db=p["db"], settings=p["settings"])
        _App()
        rows = self._db_rows()
        self.assertEqual(len(rows), 1, rows)
        _id, _title, state, tmp_dir, err = rows[0]
        # a crash leaves the row cancelled (reason recovered), never failed
        self.assertEqual(state, "cancelled", "the interrupted job must not stay 'downloading'")
        self.assertTrue(err, "the interrupted job needs a plain message")
        self.assertNotIn("Traceback", err)
        self.assertTrue(tmp_dir and os.path.isdir(tmp_dir),
                        "a crash folder is kept for Re-detect")
        self.assertEqual(len(self._job_dirs()), 1,
                         "the crash folder must survive the startup sweep")
        self.assertIn("re-detect", (err or "").lower())

        # ... and the next download works on the same folders
        work2 = tempfile.mkdtemp(dir=self.root)
        nxt = subprocess.run(
            [sys.executable, "-c", NEXT.format(
                root=str(ROOT), tests=str(TESTS), work=work2, **p)],
            capture_output=True, text=True, timeout=400,
            env=self._env(), cwd=str(ROOT))
        self.assertIn("STATE=done", nxt.stdout,
                      f"the next download failed:\n{nxt.stdout}\n{nxt.stderr[-2000:]}")


if __name__ == "__main__":
    unittest.main()
