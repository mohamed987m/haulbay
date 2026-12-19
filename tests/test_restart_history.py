"""Two SEPARATE PROCESSES sharing one history database.

The first process downloads, quits; the second process starts (JobEngine ids
restart at 1) and must be able to insert its own row into the same database.
Both rows must be in history afterwards.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import sandbox_paths, sandboxed_xdg

_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)

ROOT = Path(__file__).resolve().parent.parent

# script template: sandboxed XDG dirs + one full download
WORKER = """
import os, sys, time
sys.path.insert(0, {root})
sys.path.insert(0, {tests})

# paths come from the XDG_* environment the parent sets;
# the history file is passed explicitly below
from app.context import App, DetectionRequest  # noqa: F401
from app.core.engine import JobEngine
from app.hls.capture import Capture
from app.store.history import History
from test_pipeline import GOOD_HEADERS, make_site, start_server

work = {work}
app = App.__new__(App)          # build the job by hand: no Qt needed
site, dur = make_site(work, seconds=8)
httpd, base = start_server(site)
out = os.path.join(work, "out")
os.makedirs(out, exist_ok=True)

history = History({db})
from app.store.settings import Settings
engine = JobEngine(Settings(), history, lambda job: None)

cap = Capture(headers=dict(GOOD_HEADERS), user_agent="FF", captured_at=1,
              origin_host="127.0.0.1")
job = engine.submit(app.create_job(
    stream_url=base + "/out.m3u8", capture=cap, mode="full",
    start=None, end=None, exact=False, quality="", title="Job " + {label},
    filename_base="job-" + {label}, out_dir=out,
    page_url="https://page.test/x", is_master=False))
deadline = time.time() + 240
while time.time() < deadline:
    if job.state in ("done", "failed", "cancelled"):
        break
    time.sleep(0.05)
print("STATE=%s" % job.state)
print("ERROR=%s" % (job.error or ""))
sys.exit(0 if job.state == "done" else 3)
"""


class TwoProcessHistoryTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="sg-2proc-")
        self.db = os.path.join(self.root, "history.db")

    def _script(self, label):
        return (WORKER
                .replace("{root}", repr(str(ROOT)))
                .replace("{tests}", repr(str(Path(__file__).resolve().parent)))
                .replace("{cache}", repr(os.path.join(self.root, "cache")))
                .replace("{db}", repr(self.db))
                .replace("{settings}", repr(os.path.join(self.root, "settings.json")))
                .replace("{work}", repr(tempfile.mkdtemp(dir=self.root)))
                .replace("{label}", repr(label)))

    def _worker_env(self, work, label):
        env = dict(os.environ)
        env["HOME"] = os.path.join(self.root, "home")   # keep the real home out
        env["XDG_CONFIG_HOME"] = os.path.join(self.root, "cfg")
        env["XDG_STATE_HOME"] = os.path.join(self.root, "state")
        env["XDG_CACHE_HOME"] = os.path.join(self.root, "cache")
        env.pop("HAULBAY_SOCK", None)
        env["HAULBAY_STATE_DIR"] = os.path.join(self.root, "state", "haulbay")
        return env

    def test_second_process_can_insert_into_the_same_history(self):
        first = subprocess.run([sys.executable, "-c", self._script("a")],
                               capture_output=True, text=True, timeout=300,
                               env=self._worker_env(None, "a"), cwd=str(ROOT))
        self.assertIn("STATE=done", first.stdout,
                      f"first process failed:\n{first.stdout}\n{first.stderr[-2000:]}")

        # a SECOND process against the same db
        second = subprocess.run([sys.executable, "-c", self._script("b")],
                                capture_output=True, text=True, timeout=300,
                                env=self._worker_env(None, "b"), cwd=str(ROOT))
        self.assertIn("STATE=done", second.stdout,
                     f"second process failed:\n{second.stdout}\n{second.stderr[-2000:]}")

        rows = self._read_history()
        titles = [r["title"] for r in rows]
        self.assertIn("Job a", titles)
        self.assertIn("Job b", titles)
        self.assertEqual(sorted(r["state"] for r in rows), ["done", "done"])

    def _read_history(self):
        import sqlite3

        db = sqlite3.connect(self.db)
        try:
            cur = db.execute("SELECT id, title, state FROM jobs ORDER BY id")
            cols = [c[0] for c in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]
        finally:
            db.close()


class HistoryViewAfterRestartTest(unittest.TestCase):
    """Through the real MainWindow, the History view must list
    jobs finished in an EARLIER process."""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="sg-hist-")
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        self.db = os.path.join(self.root, "history.db")
        for sub in ("home", "cfg", "state", "cache"):
            os.makedirs(os.path.join(self.root, sub), exist_ok=True)

    def _rows_for(self, titles):
        """Run a tiny child process that seeds the shared db with real rows."""
        script = WORKER_SEED.replace("{db}", repr(self.db))
        script = script.replace("{root}", repr(str(ROOT)))
        script = script.replace("{tests}", repr(str(Path(__file__).resolve().parent)))
        script = script.replace("{titles}", repr(list(titles)))
        env = dict(os.environ)
        env["HOME"] = os.path.join(self.root, "home")
        env["XDG_CONFIG_HOME"] = os.path.join(self.root, "cfg")
        env["XDG_STATE_HOME"] = os.path.join(self.root, "state")
        env["XDG_CACHE_HOME"] = os.path.join(self.root, "cache")
        p = subprocess.run([sys.executable, "-c", script], capture_output=True,
                           text=True, timeout=200, env=env, cwd=str(ROOT))
        self.assertIn("SEEDED", p.stdout,
                     f"seeding failed:\n{p.stdout}\n{p.stderr[-1500:]}")

    def test_history_view_lists_rows_from_an_earlier_process(self):
        from PySide6.QtWidgets import QApplication

        from app.store import settings as cfg
        from app.context import App
        from app.store.history import History
        from app.ipc.server import ExtensionServer
        from app.ui.main_window import MainWindow

        QApplication.instance() or QApplication([])
        work = tempfile.mkdtemp(dir=self.root, prefix="win-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        self._rows_for(["Earlier A", "Earlier B"])

        sandbox_paths(self, cache=work, db=self.db,
                      settings=Path(work) / "settings.json")
        app = App()
        sock = os.path.join(self.root, "win.sock")
        server = ExtensionServer(app, path=Path(sock))
        server.start()
        window = MainWindow(app, server)
        window.show()
        self.addCleanup(window.hide)
        self.addCleanup(server.stop)

        window.refresh()
        # the earlier rows are in the one list, visible
        model = window.table.model()
        titles = [model.index(i, 0).data() for i in range(model.rowCount())]
        self.assertIn("Earlier A", titles)
        self.assertIn("Earlier B", titles)
        QApplication.instance().processEvents()
        self.assertTrue(window.table.isVisible())


WORKER_SEED = """
import os, sys
sys.path.insert(0, {root})
sys.path.insert(0, {tests})
from app.store.history import History
from app.hls.capture import host_of
h = History({db})
for i, title in enumerate({titles}):
    jid = 90000 + i
    h.insert(jid, dict(
        title=title, page_url="https://page.test/x",
        stream_url="https://cdn.test/a.m3u8", quality="720p",
        mode="full", start=None, end=None, exact=False,
        state="done", path="", size=1024, tmp_dir="",
        segments_total=4, segments_done=4, error=None, keep=0))
    h.update(jid, "done")
print("SEEDED")
"""


if __name__ == "__main__":
    unittest.main()
