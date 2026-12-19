"""A second launch must say so and exit cleanly.

Both instances run against a sandboxed XDG_RUNTIME_DIR (never the real home).
"""

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import APP_MAIN, communicate_or_explain, sandboxed_xdg
from tests.platform_skips import linux_only

_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)

ROOT = Path(__file__).resolve().parent.parent
TESTS = Path(__file__).resolve().parent

# the "first instance": a real app whose socket the second launch finds
FIRST = """
import os, sys, socket, tempfile, time
sys.path.insert(0, {root!r})
sys.path.insert(0, {tests!r})
from pathlib import Path
import app.platform.paths as C
work = {work!r}
C.cache_dir = lambda: Path(work)
C.db_path = lambda: Path(work) / "t.db"
C.settings_path = lambda: Path(work) / "s.json"
from app.context import App
from app.ipc.server import ExtensionServer
from app.ui.main_window import MainWindow
from PySide6.QtWidgets import QApplication
qt = QApplication.instance() or QApplication([])
app = App()
server = ExtensionServer(app)
server.start()
window = MainWindow(app, server)
window.show()
LOG = {log!r}
from PySide6.QtCore import QObject, Slot
class FocusSpy(QObject):
    # S14: the focus request reaches the GUI thread through the bridge
    @Slot()
    def hit(self):
        with open(LOG, "a") as f:
            f.write("focus\\n")
spy = FocusSpy()
app.signals.focus_requested.connect(spy.hit)
print("READY", flush=True)
deadline = time.time() + 900
while time.time() < deadline:
    qt.processEvents()
    time.sleep(0.05)
"""


@linux_only("a bash launcher and a Unix socket file; the Windows mutex: tests/test_win_lock.py")
@unittest.skipUnless(shutil.which("bash"), "bash not available")
class SecondInstanceTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="sg-second-")
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        self.runtime = os.path.join(self.root, "runtime")
        os.makedirs(self.runtime, mode=0o700)
        for sub in ("home", "cfg", "state", "cache"):
            os.makedirs(os.path.join(self.root, sub), exist_ok=True)

    def _env(self):
        env = dict(os.environ)
        env["HOME"] = os.path.join(self.root, "home")
        env["XDG_CONFIG_HOME"] = os.path.join(self.root, "cfg")
        env["XDG_STATE_HOME"] = os.path.join(self.root, "state")
        env["XDG_CACHE_HOME"] = os.path.join(self.root, "cache")
        env["XDG_RUNTIME_DIR"] = self.runtime
        env["QT_QPA_PLATFORM"] = "offscreen"
        env.pop("HAULBAY_SOCK", None)
        return env

    def _launch_first(self):
        work = tempfile.mkdtemp(dir=self.root)
        env = self._env()
        log = os.path.join(self.root, "focus.log")
        prog = subprocess.Popen(
            [sys.executable, "-c", FIRST.format(
                root=str(ROOT), tests=str(TESTS), work=work, log=log)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, cwd=str(ROOT))

        def stop():
            if prog.poll() is None:
                prog.send_signal(signal.SIGTERM)
            try:
                prog.wait(timeout=30)
            except subprocess.TimeoutExpired:
                prog.kill()

        self.addCleanup(stop)
        return prog

    def _wait_ready(self, prog):
        sock = os.path.join(self.runtime, "haulbay.sock")
        deadline = time.time() + 90
        while time.time() < deadline:
            if os.path.exists(sock) and prog.poll() is None:
                try:
                    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    s.settimeout(2)
                    s.connect(sock)
                    s.sendall(b'{"v":2,"type":"ping","id":"p"}\n')
                    ok = bool(s.recv(200))
                    s.close()
                    if ok:
                        return True
                except OSError:
                    pass
            time.sleep(0.1)
        return False

    def test_second_launch_says_so_and_exits_cleanly(self):
        # a stray focus.log in the project root is how an old tidy-up item
        # found this: nothing here may write into the repo
        repo_before = set(os.listdir(str(ROOT)))
        first = self._launch_first()
        self.assertTrue(self._wait_ready(first), "the first app never came up")

        second = subprocess.run([sys.executable, "-m", "app.main"],
                                capture_output=True, text=True, timeout=180,
                                env=self._env(), cwd=str(ROOT))
        self.assertEqual(second.returncode, 0, second.stderr[-1500:])
        out = (second.stdout + second.stderr).lower()
        self.assertIn("already running", out,
                      f"the second launch did not say so: {second.stdout!r} "
                      f"{second.stderr[-500:]!r}")
        # the running instance was asked to show its window. Its answer goes
        # out before the queued focus event runs on its GUI thread (batch
        # red in 3 gates under load), so wait for the effect, bounded
        log = os.path.join(self.root, "focus.log")
        deadline = time.time() + 10
        while not os.path.exists(log) and time.time() < deadline:
            time.sleep(0.05)
        self.assertTrue(os.path.exists(log), "the running app was never told")
        with open(log) as f:
            self.assertIn("focus", f.read())
        # and the first instance is still alive
        self.assertIsNone(first.poll(), "the first instance exited")
        # nothing leaked into the repository (focus.log lives in the temp dir)
        repo_after = set(os.listdir(str(ROOT)))
        self.assertEqual(repo_before, repo_after,
                         f"files appeared in the repo: {repo_after - repo_before}")


    def _silent_instance(self, answer_ping: bool):
        """A stuck old instance: it accepts connections, answers the ping
        only if asked to, and never shows a window."""
        sock_path = os.path.join(self.runtime, "haulbay.sock")
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(sock_path)
        srv.listen(8)
        self.addCleanup(srv.close)
        held = []

        def serve():
            while True:
                try:
                    conn, _ = srv.accept()
                except OSError:
                    return
                held.append(conn)
                try:
                    line = conn.recv(200)
                except OSError:
                    continue
                if answer_ping and b"ping" in line:
                    conn.sendall(b'{"ok":true}\n')

        threading.Thread(target=serve, daemon=True).start()

    def _second_launch(self):
        start = time.monotonic()
        second = subprocess.run([sys.executable, "-m", "app.main", "--no-ui"],
                                capture_output=True, text=True, timeout=60,
                                env=self._env(), cwd=str(ROOT))
        return second, time.monotonic() - start

    def test_a_silent_instance_is_reported_within_3_seconds(self):
        self._silent_instance(answer_ping=False)
        second, elapsed = self._second_launch()
        self.assertEqual(second.returncode, 1, second.stderr[-1500:])
        self.assertIn("did not answer within 3 seconds", second.stdout)
        self.assertNotIn("asking it to show its window", second.stdout)
        self.assertLess(elapsed, 8.0)

    def test_a_ping_answer_without_a_window_is_reported(self):
        self._silent_instance(answer_ping=True)
        second, elapsed = self._second_launch()
        self.assertEqual(second.returncode, 1, second.stderr[-1500:])
        self.assertIn("did not answer within 3 seconds", second.stdout)
        self.assertLess(elapsed, 11.0)

    def test_a_scheduled_launch_with_haulbay_running_shows_nothing_and_exits_0(self):
        # the system timer starts `--tray --scheduled`;
        # the running Haulbay's own tick starts the queue, so this launch
        # neither asks for the window nor prints anything
        self._silent_instance(answer_ping=True)
        second = subprocess.run([sys.executable, "-m", "app.main", "--tray", "--scheduled"],
                                capture_output=True, text=True, timeout=60,
                                env=self._env(), cwd=str(ROOT))
        self.assertEqual(second.returncode, 0, second.stderr[-1500:])
        self.assertEqual(second.stdout, "")

    def test_a_quitting_instance_is_waited_out(self):
        mark = os.path.join(self.runtime, "haulbay.quitting")
        with open(mark, "w") as f:
            f.write("1\n")
        threading.Timer(1.0, os.unlink, (mark,)).start()
        env = self._env()
        start = time.monotonic()
        # APP_MAIN = `python -m app.main` that dumps its thread stacks on
        # SIGUSR1, so a hang below explains itself
        proc = subprocess.Popen(APP_MAIN + ["--no-ui"],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, env=env, cwd=str(ROOT))
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        sock = os.path.join(self.runtime, "haulbay.sock")
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and not os.path.exists(sock):
            time.sleep(0.002)     # the stop signal comes the moment it is reachable
        up = time.monotonic() - start
        self.assertTrue(os.path.exists(sock), "the new app never started")
        self.assertGreaterEqual(up, 0.9, "it started while the old one was quitting")
        proc.send_signal(signal.SIGTERM)
        out, err = communicate_or_explain(
            self, proc, 30, "app.main --no-ui after a SIGTERM at socket time")
        self.assertEqual(proc.returncode, 0, err[-1500:])
        self.assertFalse(os.path.exists(mark), "the mark is removed on exit")


if __name__ == "__main__":
    unittest.main()
