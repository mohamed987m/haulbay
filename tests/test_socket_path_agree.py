"""The native host and the installer's generated
wrapper fall back to the same socket path as paths.socket_path()
(haulbay.sock, XDG_STATE_HOME aware) - never a hard-coded "app.sock"."""

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import SOCKET_NAME, STATE_DIR_NAME
from app.platform import channel
from tests.platform_skips import linux_only


def listen(path: Path) -> socket.socket:
    path.parent.mkdir(parents=True, exist_ok=True)
    srv = channel.listen(path)
    accepted = []

    def accept():
        try:
            conn, _ = srv.accept()
            accepted.append(conn)
        except OSError:
            pass
    threading.Thread(target=accept, daemon=True).start()
    return srv, accepted


@linux_only("the XDG socket path and the bash wrapper; the pipe name: tests/test_win_channel.py")
class SocketPathAgreementTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="sg-sockpath-"))
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        self.env = dict(os.environ)
        for key in ("HAULBAY_SOCK", "XDG_RUNTIME_DIR", "HAULBAY_STATE_DIR"):
            self.env.pop(key, None)
        self.env["HOME"] = str(self.root / "home")
        self.env["XDG_STATE_HOME"] = str(self.root / "state")
        self.env["XDG_CONFIG_HOME"] = str(self.root / "cfg")
        self.env["HAULBAY_NO_AUTOSTART"] = "1"
        self.env["PYTHONPATH"] = str(ROOT)
        self.expected = self.root / "state" / STATE_DIR_NAME / f"{SOCKET_NAME}.sock"

    def _config_path(self) -> str:
        p = subprocess.run(
            [sys.executable, "-c",
             "from app.platform import paths; print(paths.socket_path())"],
            capture_output=True, text=True, env=self.env, cwd=str(ROOT), timeout=60)
        return p.stdout.strip()

    def test_config_fallback_is_xdg_state_home_aware(self):
        self.assertEqual(self._config_path(), str(self.expected))

    def test_native_host_falls_back_to_the_config_path(self):
        p = subprocess.run(
            [sys.executable, str(ROOT / "app" / "native_host.py"), "--print-socket"],
            capture_output=True, text=True, env=self.env, cwd=str(ROOT), timeout=60)
        self.assertEqual(p.stdout.strip(), str(self.expected), p.stderr[-800:])

    def test_native_host_connects_to_the_fallback_socket(self):
        srv, accepted = listen(self.expected)
        self.addCleanup(srv.close)
        p = subprocess.run([sys.executable, str(ROOT / "app" / "native_host.py")],
                           input=b"", capture_output=True, env=self.env,
                           cwd=str(ROOT), timeout=60)
        self.assertNotIn(b"app-not-running", p.stdout, p.stderr[-800:])
        self.assertTrue(accepted, "the native host never connected")

    def test_generated_wrapper_uses_the_same_socket(self):
        if not shutil.which("bash"):
            self.skipTest("bash not available")
        wrapper = self.root / "run-haulbay.sh"
        env = dict(self.env)
        r = subprocess.run(["bash", str(ROOT / "install.sh"), "--no-pip",
                            "--no-desktop", "--host-js", str(wrapper)],
                           capture_output=True, text=True, env=env,
                           cwd=str(ROOT), timeout=300)
        self.assertEqual(r.returncode, 0, r.stderr[-1500:])
        text = wrapper.read_text()
        self.assertNotIn("app.sock", text)
        srv, accepted = listen(self.expected)
        self.addCleanup(srv.close)
        p = subprocess.run([str(wrapper)], input=b"", capture_output=True,
                           env=self.env, cwd=str(ROOT), timeout=60)
        self.assertNotIn(b"app-not-running", p.stdout, p.stderr[-800:])
        self.assertTrue(accepted, "the wrapper never connected")

    def test_no_hard_coded_app_sock_anywhere(self):
        for rel in ("app", "install.sh", "tools"):
            target = ROOT / rel
            files = [target] if target.is_file() else [
                f for f in target.rglob("*") if f.suffix in (".py", ".sh", "")
                and f.is_file()]
            for f in files:
                self.assertNotIn("app.sock", f.read_text(errors="replace"), str(f))


if __name__ == "__main__":
    unittest.main()
