"""A SIGTERM that lands at a bad moment of the
`--no-ui` main thread must still stop the app.

A Python signal handler runs on the main thread between two bytecodes, so it
can interrupt a log write (the stress run caught exactly this: the handler's
own log call raised "reentrant call inside BufferedWriter", the exception
left the handler before the stop was requested, and the app waited forever
holding the single-instance lock) or a wait that holds the stop flag's lock.
Both children inject the bad moment deterministically.
"""

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import APP_MAIN, communicate_or_explain  # noqa: E402
from tests.platform_skips import linux_only  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent

PREAMBLE = """
import faulthandler, os, signal, sys, threading, time
faulthandler.register(signal.SIGUSR1, all_threads=True)
sys.path.insert(0, {root!r})
"""

# the stderr stream behaves like io.BufferedWriter: a write re-entered by a
# signal handler raises "reentrant call"; the signal lands in the middle of
# the "listening" line, right after the socket is bound
LOG_RACE = PREAMBLE + """
class Stderr:
    def __init__(self, real):
        self.real, self.busy, self.armed = real, False, True
    def write(self, s):
        if self.busy:
            raise RuntimeError("reentrant call inside the test stderr")
        self.busy = True
        try:
            if self.armed and "channel listening" in s:
                self.armed = False
                os.kill(os.getpid(), signal.SIGTERM)
                time.sleep(0.3)
            return self.real.write(s)
        finally:
            self.busy = False
    def flush(self):
        self.real.flush()
    def __getattr__(self, name):
        return getattr(self.real, name)
sys.stderr = Stderr(sys.stderr)
sys.argv = ["app.main", "--no-ui"]
import app.main
sys.exit(app.main.main())
"""

# the signal lands on the second line of a threading function that main.py
# calls once the socket exists (for threading.Event.wait: inside
# `with self._cond`, the lock Event.set needs too)
LOCK_RACE = PREAMBLE + """
SOCK = os.path.join(os.environ["XDG_RUNTIME_DIR"], "haulbay.sock")
MAIN = os.path.join("app", "main.py")
fired = []
def local(frame, event, arg):
    if event == "line" and not fired:
        lines = local.counts.get(id(frame), 0) + 1
        local.counts[id(frame)] = lines
        if lines == 2:
            fired.append(1)
            os.kill(os.getpid(), signal.SIGTERM)
    return local
local.counts = {{}}
def tracer(frame, event, arg):
    if (not fired and event == "call"
            and frame.f_code.co_filename == threading.__file__
            and frame.f_back is not None
            and frame.f_back.f_code.co_filename.endswith(MAIN)
            and os.path.exists(SOCK)):
        return local
    return None
sys.settrace(tracer)
sys.argv = ["app.main", "--no-ui"]
import app.main
sys.exit(app.main.main())
"""


@linux_only("POSIX signals arriving in the middle of a lock or a log write")
class SignalRaceTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="sg-race-")
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        self.env = dict(os.environ)
        for name, sub in (("HOME", "home"), ("XDG_CONFIG_HOME", "cfg"),
                          ("XDG_STATE_HOME", "state"), ("XDG_CACHE_HOME", "cache"),
                          ("XDG_DATA_HOME", "data"), ("XDG_RUNTIME_DIR", "runtime")):
            path = os.path.join(self.root, sub)
            os.makedirs(path, mode=0o700, exist_ok=True)
            self.env[name] = path
        self.env["QT_QPA_PLATFORM"] = "offscreen"
        self.env.pop("HAULBAY_SOCK", None)
        self.sock = os.path.join(self.env["XDG_RUNTIME_DIR"], "haulbay.sock")
        self.mark = os.path.join(self.env["XDG_RUNTIME_DIR"], "haulbay.quitting")

    def _run(self, script, outside_signal):
        proc = subprocess.Popen(
            [sys.executable, "-c", script.format(root=str(ROOT))],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env=self.env, cwd=str(ROOT))
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        if outside_signal:
            # when the injected moment never comes, an ordinary SIGTERM
            # still has to stop the app
            deadline = time.monotonic() + 60
            while (time.monotonic() < deadline and proc.poll() is None
                   and not os.path.exists(self.sock)):
                time.sleep(0.01)
            time.sleep(1.0)
            if proc.poll() is None:
                proc.send_signal(signal.SIGTERM)
        out, err = communicate_or_explain(self, proc, 15, "app.main --no-ui")
        self.assertEqual(proc.returncode, 0, err[-2000:])
        self.assertFalse(os.path.exists(self.mark), "the mark is removed on exit")
        self.assertFalse(os.path.exists(self.sock), "the socket is removed on exit")
        return err

    def test_a_signal_in_the_middle_of_a_log_write_still_stops_the_app(self):
        err = self._run(LOG_RACE, outside_signal=False)
        self.assertIn("signal SIGTERM received", err)

    def test_a_signal_while_the_stop_wait_holds_a_lock_still_stops_the_app(self):
        self._run(LOCK_RACE, outside_signal=True)

    def test_sigterm_quits_the_window_app_through_the_gui_thread(self):
        # the windowed run: the flag is seen by the wake timer, which runs
        # the same Quit as the tray
        proc = subprocess.Popen(APP_MAIN, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True,
                                env=self.env, cwd=str(ROOT))
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        deadline = time.monotonic() + 60
        while (time.monotonic() < deadline and proc.poll() is None
               and not os.path.exists(self.sock)):
            time.sleep(0.01)
        self.assertTrue(os.path.exists(self.sock), "the app never came up")
        time.sleep(1.0)
        proc.send_signal(signal.SIGTERM)
        out, err = communicate_or_explain(self, proc, 20, "app.main (window)")
        self.assertEqual(proc.returncode, 0, err[-2000:])
        self.assertIn("signal SIGTERM received", err)
        self.assertFalse(os.path.exists(self.mark), "the mark is removed on exit")


STUCK = PREAMBLE + """
def stuck_on_purpose():
    print("stderr before the hang", file=sys.stderr, flush=True)
    threading.Event().wait()
stuck_on_purpose()
"""


@linux_only("a hang explained by the SIGUSR1 stack dump")
class ExplainTest(unittest.TestCase):
    def test_a_child_that_does_not_exit_fails_with_its_stderr_and_stacks(self):
        # the quit-timing tests use this helper: a future flake must name
        # where the child was stuck
        proc = subprocess.Popen(
            [sys.executable, "-c", STUCK.format(root=str(ROOT))],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        time.sleep(0.5)
        with self.assertRaises(AssertionError) as ctx:
            communicate_or_explain(self, proc, 1, "the stuck child")
        msg = str(ctx.exception)
        self.assertIn("the stuck child did not exit within 1 s", msg)
        self.assertIn("stderr before the hang", msg)
        self.assertIn("in stuck_on_purpose", msg)
        self.assertIsNotNone(proc.poll(), "the child was not killed")


if __name__ == "__main__":
    unittest.main()
