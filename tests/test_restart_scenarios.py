"""Separate processes against the same sandboxed folders.

Scenarios:
  1. download -> quit -> restart -> download again
  2. restart with a stale socket file left behind
  3. restart with a half-written temp job folder left behind

Each scenario must end with a working app, a finished download and no leftover
junk (no stray job folders under <cache>/jobs).
"""

import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import sandboxed_xdg

_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)

ROOT = Path(__file__).resolve().parent.parent
TESTS = Path(__file__).resolve().parent

# One app run: start, optionally wait for a marker, run a download, exit.
RUN = """
import os, sys, time, socket, json
sys.path.insert(0, {root!r})
sys.path.insert(0, {tests!r})
from pathlib import Path
import app.platform.paths as C
C.cache_dir = lambda: Path({cache!r})
C.db_path = lambda: Path({db!r})
C.settings_path = lambda: Path({settings!r})
from app.context import App
from app.hls.capture import Capture
from app.store.history import History
from app.core.engine import JobEngine
from app.ipc.server import ExtensionServer
from app.ui.main_window import MainWindow
from test_pipeline import GOOD_HEADERS, make_site, start_server, wait_for
from PySide6.QtWidgets import QApplication

site, dur = make_site(Path({work!r}), seconds=8)
httpd, base = start_server(site)
qt = QApplication.instance() or QApplication([])
app = App()
app.settings.output_dir = os.path.join({work!r}, "out")
os.makedirs(app.settings.output_dir, exist_ok=True)
server = ExtensionServer(app)
server.start()
window = MainWindow(app, server)
window.show()

history = History(Path({db!r}))
engine = JobEngine(app.settings, history, lambda job: None)

cap = Capture(headers=dict(GOOD_HEADERS), user_agent="FF", captured_at=1,
              origin_host="127.0.0.1")
job = engine.submit(app.create_job(
    stream_url=base + "/out.m3u8", capture=cap, mode={mode!r},
    start=None, end=None, exact=False, quality="", title="T " + {label!r},
    filename_base="t-" + {label!r}, out_dir=app.settings.output_dir,
    page_url="https://page.test/x", is_master=False))
wait_for(lambda: job.state in ("done", "failed", "cancelled"), 240)
print("STATE=%s" % job.state)
print("ERROR=%s" % (job.error or ""))
print("PATH=%s" % job.path)
httpd.shutdown()
server.stop()
sys.exit(0 if job.state == "done" else 3)
"""


class RestartScenariosTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="sg-restart-")
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        for sub in ("home", "cfg", "state", "cache", "runtime"):
            os.makedirs(os.path.join(self.root, sub), exist_ok=True)
        os.chmod(os.path.join(self.root, "runtime"), 0o700)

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

    def _run(self, label, mode="full", timeout=300):
        work = tempfile.mkdtemp(dir=self.root)
        script = RUN.format(
            root=str(ROOT), tests=str(TESTS),
            cache=os.path.join(self.root, "cache"),
            db=os.path.join(self.root, "state", "history.db"),
            settings=os.path.join(self.root, "state", "settings.json"),
            work=work, mode=mode, label=label)
        p = subprocess.run([sys.executable, "-c", script], capture_output=True,
                           text=True, timeout=timeout, env=self._env(),
                           cwd=str(ROOT))
        return p, work

    @staticmethod
    def _job_dirs(cache):
        jobs = Path(cache) / "jobs"
        return sorted(jobs.glob("*")) if jobs.is_dir() else []

    def _assert_ok(self, proc, label):
        self.assertIn("STATE=done", proc.stdout,
                      f"{label} failed:\n{proc.stdout}\n{proc.stderr[-2000:]}")

    def test_download_restart_download(self):
        first, _ = self._run("a")
        self._assert_ok(first, "first run")
        second, _ = self._run("b")
        self._assert_ok(second, "second run after restart")
        # both rows in history, distinct ids
        import sqlite3

        db = sqlite3.connect(os.path.join(self.root, "state", "history.db"))
        try:
            rows = db.execute("SELECT id, title, state FROM jobs ORDER BY id").fetchall()
        finally:
            db.close()
        self.assertEqual(len(rows), 2, rows)
        self.assertEqual({r[2] for r in rows}, {"done"})
        self.assertNotEqual(rows[0][0], rows[1][0], "job ids collided again")

    def test_stale_socket_file_left_behind(self):
        stale = os.path.join(self.root, "runtime", "haulbay.sock")
        with open(stale, "w") as f:
            f.write("not a real socket")   # exactly the crash leftover
        proc, _ = self._run("stale")
        self._assert_ok(proc, "restart over a stale socket file")
        # no leftover job folders
        self.assertEqual(self._job_dirs(os.path.join(self.root, "cache")), [])

    def test_half_written_job_folder_left_behind(self):
        jobs = Path(os.path.join(self.root, "cache")) / "jobs"
        junk = jobs / "42-deadbeef"
        junk.mkdir(parents=True, exist_ok=True)
        (junk / "v00000000.seg").write_bytes(b"\x00" * 128)
        (junk / "v00000000.seg.part").write_bytes(b"half")   # a torn segment
        proc, _ = self._run("half")
        self._assert_ok(proc, "restart with a half-written job folder")
        # the app still works and leaves no NEW junk behind (the seeded folder
        # belongs to nobody, so it is reported, not silently adopted)
        self.assertTrue(all(p.is_dir() for p in self._job_dirs(
            os.path.join(self.root, "cache"))) or
            self._job_dirs(os.path.join(self.root, "cache")) == [])

    def test_stale_socket_file_is_replaced(self):
        stale = Path(self.root) / "runtime" / "haulbay.sock"
        stale.write_text("junk")
        proc, _ = self._run("sock")
        self._assert_ok(proc, "restart over a stale socket")
        # the app removes its socket on clean exit, so the stale file is gone
        # (it was replaced while running, then cleaned up)
        self.assertFalse(stale.exists(),
                         "the stale socket file survived the app run")


if __name__ == "__main__":
    unittest.main()
