"""Two instances started at the same moment (for
example two on-demand launches) must never both run. An exclusive lock is
taken BEFORE the socket is bound; the second instance exits quietly
(exit 0, one log line). Runs two real processes in a sandboxed HOME/XDG."""

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from tests.platform_skips import linux_only  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import APP_MAIN, communicate_or_explain  # noqa: E402


@linux_only("the fcntl lock file; Windows: the mutex, tests/test_win_lock.py")
class InstanceLockTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="sg-lock-")
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        self.env = dict(os.environ)
        for name, sub in (("HOME", "home"), ("XDG_CONFIG_HOME", "cfg"),
                          ("XDG_STATE_HOME", "state"), ("XDG_CACHE_HOME", "cache"),
                          ("XDG_RUNTIME_DIR", "runtime")):
            path = os.path.join(self.root, sub)
            os.makedirs(path, mode=0o700, exist_ok=True)
            self.env[name] = path
        self.env["QT_QPA_PLATFORM"] = "offscreen"
        self.env.pop("HAULBAY_SOCK", None)

    def _start(self):
        # APP_MAIN dumps the thread stacks on SIGUSR1
        proc = subprocess.Popen(APP_MAIN + ["--no-ui"],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, env=self.env, cwd=str(ROOT))

        def stop():
            # a SIGTERM that does not end the app is a failure with its
            # stderr and stacks, not a silent kill
            if proc.poll() is None:
                proc.send_signal(signal.SIGTERM)
                communicate_or_explain(self, proc, 20, "app.main --no-ui after SIGTERM")
        self.addCleanup(stop)
        return proc

    def test_two_simultaneous_launches_leave_one_instance(self):
        first, second = self._start(), self._start()
        deadline = time.time() + 30
        while time.time() < deadline:
            if first.poll() is not None or second.poll() is not None:
                break
            time.sleep(0.1)
        time.sleep(2.0)  # give a slow loser time to finish too
        alive = [p for p in (first, second) if p.poll() is None]
        exited = [p for p in (first, second) if p.poll() is not None]
        self.assertEqual(len(alive), 1, "both instances kept running")
        self.assertEqual(len(exited), 1)
        out, err = exited[0].communicate(timeout=10)
        self.assertEqual(exited[0].returncode, 0, err[-1500:])
        self.assertNotIn("Traceback", out + err)

    def test_a_held_lock_makes_a_launch_exit_quietly_before_binding(self):
        # Linux/POSIX: the same flock the app takes on its lock file
        import fcntl

        # the info line is kept only with detailed logs on
        settings = Path(self.env["XDG_CONFIG_HOME"], "haulbay", "settings.json")
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text('{"diagnostic_logging": true}')
        lock = Path(self.env["XDG_RUNTIME_DIR"], "haulbay.lock")
        fd = os.open(str(lock), os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        proc = self._start()
        out, err = communicate_or_explain(
            self, proc, 60, "a launch while the lock was held")
        self.assertEqual(proc.returncode, 0, err[-1500:])
        self.assertNotIn("Traceback", out + err)
        self.assertFalse(Path(self.env["XDG_RUNTIME_DIR"], "haulbay.sock").exists(),
                         "the socket was bound before the lock was checked")
        log = Path(self.env["XDG_STATE_HOME"], "haulbay", "logs", "haulbay.log")
        text = log.read_text() if log.exists() else ""
        self.assertEqual(text.count("another instance is starting"), 1, text[-2000:])


if __name__ == "__main__":
    unittest.main()
