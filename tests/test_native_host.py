"""The native host must not stall the popup.

A missing socket means the app is not running: reply at once. A socket file
that exists but refuses connections gets a bounded retry (at most 1 s).
"""

import json
import os
import shlex
import socket
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from tests.platform_skips import linux_only  # noqa: E402

# a fake app: it marks its start, then listens on the app's channel
# (the named pipe on Windows) for 2 s
FAKE_APP = (
    "import sys, time\n"
    f"sys.path.insert(0, {ROOT!r})\n"
    "from app.platform import channel\n"
    "open(sys.argv[2], 'a').write(repr(time.time()) + '\\n')\n"
    "s = channel.listen(sys.argv[1])\n"
    "time.sleep(2)\n")


def launcher(*args) -> str:
    """HAULBAY_LAUNCHER for `args` (the host splits it with shlex: quoted, so
    a Windows path keeps its backslashes)."""
    return shlex.join([sys.executable, *map(str, args)])


def _run_host(sock_path: str, extra_env: dict | None = None,
              input_bytes: bytes = b"",
              require_frame: bool = True, args: tuple = ()) -> tuple[float, int, dict]:
    env = dict(os.environ)
    env["HAULBAY_SOCK"] = sock_path
    env["PYTHONPATH"] = ROOT
    env["XDG_CONFIG_HOME"] = str(Path(sock_path).parent / "cfg")
    # never the real app: a launch the test did not ask for starts nothing
    env["HAULBAY_LAUNCHER"] = launcher("-c", "pass")
    if extra_env:
        env.update(extra_env)
    env["APPDATA"] = env["XDG_CONFIG_HOME"]   # Windows reads the settings from %APPDATA%
    env["LOCALAPPDATA"] = str(Path(sock_path).parent / "state")
    start = time.monotonic()
    proc = subprocess.run(
        [sys.executable, "-m", "app.native_host", *args],
        cwd=ROOT, env=env, input=input_bytes, capture_output=True, timeout=10)
    elapsed = time.monotonic() - start
    raw = proc.stdout
    if args:
        return elapsed, proc.returncode, {}     # --print-socket answers in plain text
    if len(raw) < 4:
        if not require_frame:
            return elapsed, proc.returncode, {}
        raise AssertionError(f"no framed reply (rc={proc.returncode}, stderr={proc.stderr[-500:]!r})")
    (size,) = struct.unpack("<I", raw[:4])
    payload = json.loads(raw[4:4 + size].decode("utf-8"))
    return elapsed, proc.returncode, payload


def _reply_wait(sock_path: str, extra_env: dict | None = None) -> tuple[float, float, int, dict]:
    """(the host's own wait, the run's whole time, exit code, reply) of a run
    that ends with the framed reply. The wait leaves out Python's start: the
    same host with `--print-socket` (the same imports, then it exits) is
    timed alongside. The faster of two runs each, against a busy machine; a
    real wait (the 1 s retry) is in every run. Taken in turns, so a busy
    moment slows both. A wait before `--print-socket` returns (the imports,
    the socket path) is left out with the start."""
    starts, runs = [], []
    for _ in range(2):
        start, start_rc, _ = _run_host(sock_path, extra_env, args=("--print-socket",))
        assert start_rc == 0, "the start-up measure itself failed"
        starts.append(start)
        runs.append(_run_host(sock_path, extra_env))
    elapsed = min(r[0] for r in runs)
    _, rc, payload = runs[-1]
    return elapsed - min(starts), elapsed, rc, payload


def slow_python_start(root: str, seconds: float) -> dict:
    """The environment for a Python that starts `seconds` later (Windows
    starts the host more slowly than Linux: 0.33-0.52 s seen)."""
    folder = Path(root) / "slow_start"
    folder.mkdir()
    (folder / "sitecustomize.py").write_text(f"import time\ntime.sleep({seconds})\n")
    return {"PYTHONPATH": os.pathsep.join([str(folder), ROOT])}


class NativeHostReplyTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="sg-host-")
        self.addCleanup(lambda: __import__("shutil").rmtree(self.root, ignore_errors=True))
        self.cfg = Path(self.root) / "cfg" / "haulbay"
        self.cfg.mkdir(parents=True)
        (self.cfg / "settings.json").write_text('{"autostart_on_demand": false}')

    def test_missing_socket_replies_immediately(self):
        wait, _, rc, payload = _reply_wait(os.path.join(self.root, "missing.sock"))
        self.assertFalse(payload.get("ok"))
        self.assertEqual(payload.get("error"), "app-not-running")
        self.assertEqual(rc, 1)
        self.assertLess(wait, 0.3, f"missing socket waited {wait:.3f}s; must reply at once")

    def test_a_slow_python_start_is_not_the_hosts_wait(self):
        wait, elapsed, rc, payload = _reply_wait(os.path.join(self.root, "missing.sock"),
                                                 slow_python_start(self.root, 0.5))
        self.assertGreater(elapsed, 0.5, "the slow start was not in effect")
        self.assertEqual(payload.get("error"), "app-not-running")
        self.assertLess(wait, 0.3, f"a 0.5 s Python start counted as {wait:.3f}s of waiting")

    def test_missing_socket_with_autostart_on_calls_launcher_once(self):
        marker = Path(self.root) / "launched"
        fake = Path(self.root) / "fake_app.py"
        sock = Path(self.root) / "missing.sock"
        fake.write_text(FAKE_APP, encoding="utf-8")
        (self.cfg / "settings.json").write_text('{"autostart_on_demand": true}')
        elapsed, rc, payload = _run_host(
            os.path.join(self.root, "missing.sock"),
            {"XDG_CONFIG_HOME": str(Path(self.root) / "cfg"),
             "HAULBAY_LAUNCHER": launcher(fake, sock, marker)}, require_frame=False)
        self.assertEqual(len(marker.read_text().split()), 1, "launcher must run exactly once")
        self.assertEqual(rc, 0)
        self.assertLess(elapsed, 2.0)

    def test_missing_socket_with_autostart_off_never_launches(self):
        marker = Path(self.root) / "launched"
        wait, _, rc, payload = _reply_wait(
            os.path.join(self.root, "missing.sock"),
            {"XDG_CONFIG_HOME": str(Path(self.root) / "cfg"),
             "HAULBAY_LAUNCHER": launcher("-c", f"open({str(marker)!r}, 'w').close()")})
        self.assertFalse(marker.exists())
        self.assertEqual(payload.get("error"), "app-not-running")
        self.assertLess(wait, 0.3)


@linux_only("a socket file nobody listens on: a named pipe has no leftover file")
class StaleSocketFileTest(unittest.TestCase):
    setUp = NativeHostReplyTest.setUp

    def test_existing_but_refusing_socket_is_bounded(self):
        path = os.path.join(self.root, "refusing.sock")
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.bind(path)
        s.close()  # file exists, nobody listens: connect() is refused
        wait, elapsed, rc, payload = _reply_wait(path)
        self.assertFalse(payload.get("ok"))
        self.assertEqual(payload.get("error"), "app-not-running")
        self.assertEqual(rc, 1)
        self.assertLess(elapsed, 1.5,
                        f"refusing socket took {elapsed:.3f}s; retry budget is 1s")
        # the measure the 0.3 s checks use still sees a real wait
        self.assertGreater(wait, 0.5, f"the 1 s retry measured as {wait:.3f}s")

    def _stale_socket(self) -> str:
        path = os.path.join(self.root, "stale.sock")
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.bind(path)
        s.close()  # the app died: the file is left behind, nobody listens
        return path

    def test_stale_socket_file_launches_app(self):
        """A leftover socket file must not block launch-on-demand."""
        path = self._stale_socket()
        marker = Path(self.root) / "launched"
        (self.cfg / "settings.json").write_text('{"autostart_on_demand": true}')
        elapsed, rc, payload = _run_host(
            path, {"HAULBAY_LAUNCHER": f"touch {marker}"})
        self.assertTrue(marker.exists(), "the launcher was never run")
        self.assertEqual(payload.get("error"), "app-not-running")
        self.assertEqual(rc, 1)

    def test_stale_socket_file_no_autostart_env(self):
        path = self._stale_socket()
        marker = Path(self.root) / "launched"
        (self.cfg / "settings.json").write_text('{"autostart_on_demand": true}')
        elapsed, rc, payload = _run_host(
            path, {"HAULBAY_LAUNCHER": f"touch {marker}",
                   "HAULBAY_NO_AUTOSTART": "1"})
        self.assertFalse(marker.exists())
        self.assertEqual(payload.get("error"), "app-not-running")
        self.assertLess(elapsed, 1.5)


class ScriptStartImportsTest(unittest.TestCase):
    """Firefox starts app/native_host.py as a script, so its
    own folder (app/) is first on sys.path. The app's `platform` package must
    not hide the standard library's `platform` module there."""

    def test_stdlib_platform_is_not_shadowed(self):
        app_dir = os.path.join(ROOT, "app")
        code = (
            "import runpy, sys\n"
            f"sys.path.insert(0, {app_dir!r})\n"     # what a script start does
            f"runpy.run_path({os.path.join(app_dir, 'native_host.py')!r},"
            " run_name='native_host_import_only')\n"
            "import platform\n"
            "print(platform.__file__)\n"
            "print(platform.system())\n")
        p = subprocess.run([sys.executable, "-c", code], capture_output=True,
                           text=True, timeout=60, cwd=ROOT)
        self.assertEqual(p.returncode, 0, p.stderr[-800:])
        first = p.stdout.splitlines()[0]
        self.assertNotIn(os.path.join("app", "platform"), first,
                         "the app's platform package hid the stdlib module")


class SettingsFileToleranceTest(unittest.TestCase):
    """The host reads one setting (launch on demand) and must
    not crash on a settings file that is not a JSON object."""

    def test_non_object_settings_mean_the_default(self):
        from unittest import mock

        sys.path.insert(0, ROOT)
        from app import native_host

        work = tempfile.mkdtemp(prefix="sg-nh-set-")
        self.addCleanup(lambda: __import__("shutil").rmtree(work, ignore_errors=True))
        folder = Path(work, "haulbay")
        folder.mkdir()
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": work, "APPDATA": work}):
            os.environ.pop("HAULBAY_NO_AUTOSTART", None)
            for text, want in (("[1, 2]", True), ('"x"', True),
                               ('{"autostart_on_demand": "no"}', True),
                               ('{"autostart_on_demand": false}', False)):
                with self.subTest(text=text):
                    (folder / "settings.json").write_text(text)
                    self.assertIs(native_host.autostart_enabled(), want)


if __name__ == "__main__":
    unittest.main()


class QuitMarkTest(unittest.TestCase):
    """While the app quits it
    keeps a "shutting down" mark next to the socket; the host never starts a
    second app while that mark is fresh."""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="sg-mark-")
        self.addCleanup(lambda: __import__("shutil").rmtree(self.root, ignore_errors=True))
        cfg = Path(self.root) / "cfg" / "haulbay"
        cfg.mkdir(parents=True)
        (cfg / "settings.json").write_text('{"autostart_on_demand": true}')
        self.sock = Path(self.root) / "haulbay.sock"
        self.mark = Path(self.root) / "haulbay.quitting"
        self.launched = Path(self.root) / "launched"
        fake = Path(self.root) / "fake_app.py"
        fake.write_text(FAKE_APP, encoding="utf-8")
        self.env = {"XDG_CONFIG_HOME": str(Path(self.root) / "cfg"),
                    "HAULBAY_LAUNCHER": launcher(fake, self.sock, self.launched)}

    def _launches(self):
        if not self.launched.exists():
            return []
        return [float(x) for x in self.launched.read_text().split()]

    def test_a_slow_shutdown_is_waited_out_then_one_app_starts(self):
        self.mark.write_text("1\n")
        removed = []

        def finish_quit():
            time.sleep(1.0)          # the old app is still closing
            removed.append(time.time())
            self.mark.unlink()

        import threading
        threading.Thread(target=finish_quit, daemon=True).start()
        _run_host(str(self.sock), self.env, require_frame=False)
        launches = self._launches()
        self.assertEqual(len(launches), 1, "exactly one app is started")
        self.assertGreaterEqual(launches[0], removed[0],
                                "no app may start while the mark exists")

    def test_a_mark_that_stays_means_no_second_app(self):
        self.mark.write_text("1\n")
        elapsed, rc, payload = _run_host(str(self.sock), self.env)
        self.assertEqual(self._launches(), [])
        self.assertEqual(payload.get("error"), "app-not-running")
        self.assertIn("closing", payload.get("message", ""))
        self.assertEqual(rc, 1)
        self.assertGreater(elapsed, 4.5)
        self.assertLess(elapsed, 7.5)

    def test_a_stale_mark_is_ignored(self):
        self.mark.write_text("1\n")
        old = time.time() - 60
        os.utime(self.mark, (old, old))
        start = time.time()
        _run_host(str(self.sock), self.env, require_frame=False)
        launches = self._launches()
        self.assertEqual(len(launches), 1)
        self.assertLess(launches[0] - start, 2.0, "a stale mark must not delay the launch")


@linux_only("a Unix socket stands in for the app's channel")
class AppQuitEndsTheHostCleanlyTest(unittest.TestCase):
    """A 0.8.0 test: quitting the app made Ubuntu report that
    haulbay-host "closed unexpectedly" (SIGABRT). The host's stdin thread is
    still blocked reading from Firefox, and Python's shutdown aborts on the
    stdin lock that thread holds; the host must end cleanly instead."""

    def test_the_app_closing_its_end_lets_the_host_exit_with_0(self):
        work = tempfile.mkdtemp(prefix="sg-host-quit-")
        path = os.path.join(work, "s.sock")
        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        server.bind(path)
        server.listen(1)
        self.addCleanup(server.close)
        env = dict(os.environ, HAULBAY_SOCK=path, PYTHONPATH=ROOT,
                   XDG_CONFIG_HOME=os.path.join(work, "cfg"),
                   HAULBAY_LAUNCHER=launcher("-c", "pass"))
        proc = subprocess.Popen([sys.executable, "-m", "app.native_host"], cwd=ROOT, env=env,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE)
        self.addCleanup(proc.stdin.close)       # Firefox keeps it open until then
        server.settimeout(5)
        conn, _ = server.accept()
        time.sleep(0.3)                        # the host's threads are reading now
        conn.close()                           # the app quits
        try:
            rc = proc.wait(timeout=5)
        finally:
            if proc.poll() is None:
                proc.kill()
        err = proc.stderr.read().decode("utf-8", "replace")
        self.assertEqual(rc, 0, err)
        self.assertNotIn("Fatal Python error", err)
