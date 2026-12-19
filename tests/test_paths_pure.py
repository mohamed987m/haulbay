"""The path functions only compute paths. Asking for the
socket or the database path, and `native_host.py --print-socket` and
`--doctor` in a fresh home, create no folder at all."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from tests.platform_skips import assert_mode, linux_only  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app.platform import paths as app_paths  # noqa: E402


def _tree(root) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in Path(root).rglob("*"))


class PurePathsTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="sg-pure-")
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        self.home = Path(self.root, "home")
        self.home.mkdir()
        self.env = {"HOME": str(self.home),
                    "XDG_CONFIG_HOME": str(self.home / ".config"),
                    "XDG_STATE_HOME": str(self.home / ".local" / "state"),
                    "XDG_CACHE_HOME": str(self.home / ".cache"),
                    "PATH": os.environ.get("PATH", ""),
                    "QT_QPA_PLATFORM": "offscreen",
                    # Windows: the same fresh home through its own variables;
                    # Python itself does not start there without SYSTEMROOT
                    "USERPROFILE": str(self.home),
                    "APPDATA": str(self.home / "AppData" / "Roaming"),
                    "LOCALAPPDATA": str(self.home / "AppData" / "Local")}
        if "SYSTEMROOT" in os.environ:
            self.env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]

    def test_path_functions_create_nothing(self):
        env = dict(self.env)
        with mock.patch.dict(os.environ, env, clear=False):
            os.environ.pop("XDG_RUNTIME_DIR", None)
            os.environ.pop("HAULBAY_STATE_DIR", None)
            sock = app_paths.socket_path()
            db = app_paths.db_path()
            app_paths.current_paths()
        self.assertTrue(str(sock).startswith(str(self.home)))
        self.assertTrue(str(db).startswith(str(self.home)))
        self.assertEqual(_tree(self.home), [])

    @linux_only("the XDG spec's empty or relative values")
    def test_an_empty_or_relative_xdg_value_means_the_default(self):
        # "XDG_CONFIG_HOME=" put the settings and the
        # history in the folder Haulbay was started from; the native host
        # read another settings file (it now uses settings_path too)
        env = dict(self.env, XDG_CONFIG_HOME="", XDG_STATE_HOME="rel/state",
                   XDG_CACHE_HOME="")
        with mock.patch.dict(os.environ, env, clear=False):
            os.environ.pop("HAULBAY_STATE_DIR", None)
            self.assertEqual(app_paths.settings_path(),
                             self.home / ".config" / "haulbay" / "settings.json")
            self.assertTrue(str(app_paths.db_path()).startswith(str(self.home / ".local" / "state")))
            self.assertTrue(str(app_paths.cache_dir()).startswith(str(self.home / ".cache")))

    def test_ensure_socket_dir_creates_a_private_folder(self):
        with mock.patch.dict(os.environ, self.env, clear=False):
            os.environ.pop("XDG_RUNTIME_DIR", None)
            os.environ.pop("HAULBAY_STATE_DIR", None)
            folder = app_paths.ensure_socket_dir()
        self.assertTrue(folder.is_dir())
        assert_mode(self, folder, 0o700)

    def _run(self, *args):
        return subprocess.run([sys.executable, *args], capture_output=True,
                              text=True, timeout=60, cwd=ROOT, env=self.env)

    def test_print_socket_in_a_fresh_home_creates_nothing(self):
        p = self._run(os.path.join(ROOT, "app", "native_host.py"), "--print-socket")
        self.assertEqual(p.returncode, 0, p.stderr[-500:])
        self.assertTrue(p.stdout.strip().endswith(".sock"))
        self.assertEqual(_tree(self.home), [])

    def test_doctor_in_a_fresh_home_creates_nothing(self):
        p = self._run("-m", "app.main", "--doctor")
        self.assertIn("Haulbay self-check", p.stdout)
        self.assertEqual(_tree(self.home), [])


if __name__ == "__main__":
    unittest.main()
