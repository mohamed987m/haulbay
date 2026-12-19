"""A job that was running or paused
when the app ended - a clean Quit, a crash or a kill - comes back after the
next start like any recovered row: Stopped, parts and work folder kept,
Continue and Re-detect available, never a dead Resume. Recovery also repairs
rows already stored in the broken "paused" state, and every state of the
state table has a decided restart outcome (a state added later cannot be
forgotten). Real code paths: the real engine, Quit, startup recovery and
window; a real SIGKILL on a child process."""

import gc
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

from helpers import make_engine, sandbox_paths, sandboxed_xdg  # noqa: E402
from tests.platform_skips import KILLED  # noqa: E402

from PySide6.QtCore import QEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.context import App  # noqa: E402
from app.core import lifecycle, recovery, states  # noqa: E402
from app.hls.capture import Capture  # noqa: E402
from app.ipc.server import ExtensionServer  # noqa: E402
from app.store import workdir  # noqa: E402
from app.ui.main_window import MainWindow  # noqa: E402
from test_pipeline import wait_for  # noqa: E402
from test_quit import start_stalled_site, submit_three  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
TESTS = Path(__file__).resolve().parent

_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


class RestartCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-restart-")
        self.addCleanup(shutil.rmtree, self.work, True)
        # ONE paths root for the whole test: the restart must see the same
        # state folder (the saved link files) as the first run
        self.paths = sandbox_paths(self, root=os.path.join(self.work, "root"),
                                   cache=self.work, db=Path(self.work) / "test.db",
                                   settings=Path(self.work) / "s.json")

    def engine(self):
        engine, s = make_engine(self, self.work)   # its own paths, kept until the end
        return engine, s

    def restart(self):
        """A fresh App on the same folders (the next start) and its window."""
        app = App()
        server = ExtensionServer(app, path=Path(self.work) / "s.sock")
        window = MainWindow(app, server)
        self.addCleanup(self.drop, window)
        self.addCleanup(app.engine.shutdown)
        window.refresh()
        return app, window

    def drop(self, window):
        """Destroy the window here, on the GUI thread: left to the garbage
        collector, a Qt object can be freed on a worker thread (a segfault
        of the suite)."""
        window.hide()
        window.deleteLater()
        self.qt.sendPostedEvents(None, QEvent.DeferredDelete)
        self.qt.processEvents()
        gc.collect()

    def assert_recovered(self, app, window, jid):
        row = next(r for r in app.history.recent(50) if r["id"] == jid)
        self.assertEqual(row["state"], states.CANCELLED, row)
        self.assertTrue(row["tmp_dir"] and Path(row["tmp_dir"]).is_dir(),
                        "the parts and the work folder are kept")
        verdict = {a: window.action_state(jid, a, history=True).enabled
                   for a in ("pause", "resume", "cancel", "continue", "redetect", "remove")}
        self.assertEqual(verdict, {"pause": False, "resume": False, "cancel": False,
                                   "continue": True, "redetect": True, "remove": True},
                         f"job {jid} after the restart")


class QuitThenRestartTest(RestartCase):
    def test_a_paused_job_then_quit_then_restart(self):
        # (a) a paused job, a clean Quit (tray Quit = lifecycle.shutdown)
        engine, s = self.engine()
        jobs = submit_three(engine, start_stalled_site(self), s.output_dir)
        self.assertTrue(wait_for(lambda: all(j.state == "downloading" for j in jobs), 30))
        engine.pause(jobs[0].id)
        lifecycle.shutdown(engine, deadline=1.0)
        app, window = self.restart()
        for job in jobs:
            self.assert_recovered(app, window, job.id)


class SyntheticDatabaseTest(RestartCase):
    def _row(self, engine, jid, state):
        history = engine.history
        # a row of this version: it has its private link file
        job = App.__new__(App).create_job(
            stream_url="https://cdn.example.invalid/v.m3u8",
            capture=Capture(headers={"Referer": "https://page.example.invalid/w"},
                            origin_host="cdn.example.invalid"),
            mode="full", start=None, end=None, exact=False, quality="",
            title=f"Row {jid}", filename_base=f"Row {jid}", out_dir=self.work,
            page_url="https://page.example.invalid/w", is_master=False)
        job.id = jid
        engine.links.save(job)
        tmp = workdir.new_folder(jid)
        os.makedirs(tmp)
        (tmp / "v00000001.seg").write_bytes(b"x" * 100)
        history.insert(jid, {"title": f"Row {jid}", "mode": "full", "state": state,
                             "page_url": "https://page.example.invalid/w",
                             "stream_url": "https://cdn.example.invalid/v.m3u8",
                             "tmp_dir": str(tmp), "segments_done": 96,
                             "segments_total": 468})

    def test_a_stored_paused_row_with_kept_parts_is_repaired(self):
        # (d) the broken rows of the hand test: "Paused - 96 of 468 parts kept."
        engine, _s = self.engine()
        self._row(engine, 5, states.PAUSED)
        engine.history.close()
        app, window = self.restart()
        self.assert_recovered(app, window, 5)
        row = next(r for r in app.history.recent(50) if r["id"] == 5)
        self.assertEqual(row["reason"], recovery.RECOVERED)

    def test_an_old_paused_row_keeps_its_parts_with_age_cleanup_on(self):
        # the sweep after recovery never deleted paused parts; a recovered
        # paused row's age starts at its recovery (folder and link file)
        import json

        engine, _s = self.engine()
        self._row(engine, 6, states.PAUSED)
        row = next(r for r in engine.history.recent(5) if r["id"] == 6)
        old = time.time() - 48 * 3600
        for path in (row["tmp_dir"], engine.links.path(6)):
            os.utime(path, (old, old))
        engine.history.close()
        from app.platform import paths as app_paths

        app_paths.settings_path().parent.mkdir(parents=True, exist_ok=True)
        app_paths.settings_path().write_text(json.dumps(
            {"auto_clean_partials": True, "partials_keep_hours": 24}))
        app, window = self.restart()
        self.assertTrue(app.settings.auto_clean_partials, "age cleanup is on")
        self.assert_recovered(app, window, 6)
        self.assertTrue(app.engine.links.exists(6), "the link file is kept too")

    def test_every_state_of_the_table_has_a_decided_restart(self):
        # a state added to core/states.py must get an entry in recovery.AT_START
        self.assertEqual(set(recovery.AT_START), set(states.ALL))
        engine, _s = self.engine()
        for n, state in enumerate(states.ALL, start=10):
            self._row(engine, n, state)
        engine.history.close()
        app, window = self.restart()
        for n, state in enumerate(states.ALL, start=10):
            with self.subTest(state=state):
                row = next(r for r in app.history.recent(50) if r["id"] == n)
                self.assertEqual(row["state"], recovery.AT_START[state])
                for name in ("pause", "resume"):
                    self.assertFalse(window.action_state(n, name, history=True).enabled,
                                     "no runner after a restart: no usable Pause/Resume")
                if row["state"] == states.CANCELLED:
                    self.assert_recovered(app, window, n)


# two jobs: one downloading, one paused; prints READY, then waits to be killed
KILLRUN = """
import os, sys, time
sys.path.insert(0, {root!r})
sys.path.insert(0, {tests!r})
os.environ["SG_TEST_DELAY"] = "2.0"
from pathlib import Path
import app.platform.paths as C
C.cache_dir = lambda: Path({cache!r})
C.db_path = lambda: Path({db!r})
C.settings_path = lambda: Path({settings!r})
from app.context import App
from app.hls.capture import Capture
from test_pipeline import GOOD_HEADERS, make_site, start_server
from PySide6.QtWidgets import QApplication
import http.server, threading
from test_pipeline import SiteHandler
site, dur = make_site(Path({work!r}), seconds=30)
httpd, base = start_server(site)
# "Running" gets its own server that stalls after two parts: it stays
# mid-download until the kill
fast = [2]
class Stalling(SiteHandler):
    site_dir = site
    def do_GET(self):
        if self.path.split("?")[0].endswith(".m4s"):
            fast[0] -= 1
            if fast[0] < 0:
                time.sleep(120)
        SiteHandler.do_GET(self)
slow = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Stalling)
slow.daemon_threads = True
threading.Thread(target=slow.serve_forever, daemon=True).start()
bases = {{"Running": "http://127.0.0.1:%d" % slow.server_address[1], "Paused": base}}
qt = QApplication.instance() or QApplication([])
app = App()
app.settings.output_dir = os.path.join({work!r}, "out")
os.makedirs(app.settings.output_dir, exist_ok=True)
def submit(name):
    cap = Capture(headers=dict(GOOD_HEADERS), user_agent="FF", captured_at=1,
                  origin_host="127.0.0.1")
    return app.engine.submit(app.create_job(
        stream_url=bases[name] + "/out.m3u8", capture=cap, mode="full",
        start=None, end=None, exact=False, quality="", title=name,
        filename_base=name, out_dir=app.settings.output_dir,
        page_url="https://page.test/x", is_master=False))
def wait(cond):
    end = time.time() + 240
    while time.time() < end and not cond():
        qt.processEvents()
        time.sleep(0.05)
# the download slots are shared: first "Paused" gets a part and is paused
# (a paused job holds no slot), then "Running" starts and stalls mid-way
paused = submit("Paused")
wait(lambda: paused.segments_done >= 1)
app.engine.pause(paused.id)
wait(lambda: paused.state == "paused")
running = submit("Running")
wait(lambda: running.state == "downloading" and running.segments_done >= 1)
if paused.state == "paused" and running.state == "downloading":
    print("READY", flush=True)
else:     # never leave the parent waiting for a line
    print("NOT-READY %s %s" % (paused.state, running.state), flush=True)
while True:
    qt.processEvents()
    time.sleep(0.2)
"""


class KillThenRestartTest(RestartCase):
    def test_running_and_paused_jobs_then_sigkill_then_restart(self):
        # (b) a running job and (c) a paused job, then a hard kill
        work = tempfile.mkdtemp(dir=self.work)
        # the child uses this test's folders (its links go to the same state dir)
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen",
                   HAULBAY_STATE_DIR=str(self.paths["state"]))
        env.pop("HAULBAY_SOCK", None)
        p = {k: str(self.paths[k]) for k in ("cache", "db", "settings")}
        child = subprocess.Popen(
            [sys.executable, "-c", KILLRUN.format(root=str(ROOT), tests=str(TESTS),
                                                  work=work, **p)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
            cwd=str(ROOT))

        def stop():
            if child.poll() is None:
                child.kill()
            child.wait(timeout=30)

        self.addCleanup(stop)
        ready = False
        end = time.time() + 240
        while time.time() < end:
            line = child.stdout.readline()
            if not line:
                break
            if "READY" in line:
                ready = line.strip() == "READY"
                break
        self.assertTrue(ready, "the child never had a running and a paused job")
        child.kill()              # SIGKILL; TerminateProcess on Windows
        self.assertEqual(child.wait(timeout=60), KILLED)
        db = sqlite3.connect(p["db"])
        try:
            before = dict(db.execute("SELECT title, state FROM jobs").fetchall())
            ids = dict(db.execute("SELECT title, id FROM jobs").fetchall())
        finally:
            db.close()
        self.assertEqual(before, {"Running": "downloading", "Paused": "paused"})
        app, window = self.restart()
        for title in ("Running", "Paused"):
            with self.subTest(title=title):
                self.assert_recovered(app, window, ids[title])


if __name__ == "__main__":
    unittest.main()
