"""`kill -USR1 <pid>` writes the Python stack of every
thread into a private file (mode 0600) in the app's state folder - evidence
for a hang without stopping the app. A real `python3 -m app.main --no-ui`
in a throw-away HOME and XDG folders."""

import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from tests.platform_skips import linux_only  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


@linux_only("the SIGUSR1 stack dump")
@unittest.skipUnless(hasattr(signal, "SIGUSR1"), "no SIGUSR1 on this platform")
class StackDumpTest(unittest.TestCase):
    def test_sigusr1_writes_every_thread_into_a_private_file(self):
        root = tempfile.mkdtemp(prefix="sg-stacks-")
        self.addCleanup(shutil.rmtree, root, True)
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen", HAULBAY_NO_AUTOSTART="1",
                   PYTHONUNBUFFERED="1")
        for name, sub in (("HOME", "home"), ("XDG_CONFIG_HOME", "config"),
                          ("XDG_STATE_HOME", "state"), ("XDG_CACHE_HOME", "cache"),
                          ("XDG_DATA_HOME", "data"), ("XDG_RUNTIME_DIR", "runtime")):
            env[name] = os.path.join(root, sub)
            os.makedirs(env[name], mode=0o700)
        state = Path(root, "state", "haulbay")
        env["HAULBAY_STATE_DIR"] = str(state)
        env.pop("HAULBAY_SOCK", None)
        child = subprocess.Popen([sys.executable, "-m", "app.main", "--no-ui"],
                                 cwd=str(ROOT), env=env, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: child.poll() is None and child.kill())
        line = child.stdout.readline()
        self.assertIn("listening", line, child.stderr.read() if not line else line)
        dump = state / "haulbay-stacks.txt"
        child.send_signal(signal.SIGUSR1)
        end = time.monotonic() + 10
        resend = time.monotonic() + 1
        text = ""
        # faulthandler writes one thread after another: wait for the whole dump.
        # A signal while the app still starts its threads can stop the dump at
        # a thread not yet running (CPython cannot lock the thread list inside
        # a signal handler; seen on busy CI machines): a later one is whole
        while time.monotonic() < end and "Current thread 0x" not in text:
            time.sleep(0.05)
            text = dump.read_text() if dump.exists() else ""
            if time.monotonic() > resend:
                child.send_signal(signal.SIGUSR1)
                resend += 1
        self.assertTrue(dump.exists(), "no stack file")
        self.assertIn("Current thread 0x", text)
        self.assertIn("Thread 0x", text, "every thread, not only the main one")
        self.assertEqual(stat.S_IMODE(dump.stat().st_mode), 0o600)
        self.assertIsNone(child.poll(), "the app keeps running after the dump")
        child.send_signal(signal.SIGTERM)
        child.wait(30)
        self.assertEqual(child.returncode, 0, child.stderr.read()[-2000:])


if __name__ == "__main__":
    unittest.main()
