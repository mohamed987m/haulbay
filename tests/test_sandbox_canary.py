"""Prove a representative UI test never writes outside its
sandbox, even when it is started with an unset XDG environment and a HOME
that already contains a fake job and history."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def snapshot(home: str) -> dict:
    out = {}
    for root, dirs, files in os.walk(home):
        for name in dirs + files:
            path = Path(root, name)
            rel = str(path.relative_to(home))
            if path.is_file():
                out[rel] = ("file", path.read_bytes(), path.stat().st_mtime_ns)
            else:
                out[rel] = ("dir",)
    return out


class SandboxCanaryTest(unittest.TestCase):
    def test_every_app_building_test_file_uses_the_sandbox(self):
        tests_dir = ROOT / "tests"
        offenders = []
        for path in sorted(tests_dir.glob("test_*.py")):
            text = path.read_text(encoding="utf-8")
            if "App(" in text and "sandboxed_xdg" not in text:
                offenders.append(path.name)
        self.assertEqual(offenders, [],
                         "these tests build App() outside the XDG sandbox: "
                         + ", ".join(offenders))

    def test_ui_test_leaves_an_unsandboxed_home_untouched(self):
        home = tempfile.mkdtemp(prefix="sg-canary-")
        self.addCleanup(lambda: shutil.rmtree(home, ignore_errors=True))
        planted = {
            ".local/state/haulbay/jobs/keep-me/job.json":
                '{"title": "CANARY-JOB", "state": "paused"}\n',
            ".local/state/haulbay/history.db": "CANARY-HISTORY\n",
            ".config/haulbay/settings.json":
                '{"output_dir": "%s/Videos"}\n' % home,
            ".cache/haulbay/canary.txt": "CANARY-CACHE\n",
            "sentinel.txt": "do not touch\n",
        }
        for rel, text in planted.items():
            path = Path(home, rel)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

        env = dict(os.environ)
        env["HOME"] = home
        env["QT_QPA_PLATFORM"] = "offscreen"
        for key in ("XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME",
                    "XDG_RUNTIME_DIR", "HAULBAY_STATE_DIR", "HAULBAY_SOCK"):
            env.pop(key, None)

        before = snapshot(home)
        p = subprocess.run(
            [sys.executable, "-m", "unittest",
             "tests.test_ui_smoke.MainWindowSmokeTest."
             "test_main_window_constructs"],
            capture_output=True, text=True, env=env, timeout=300,
            cwd=str(ROOT))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(snapshot(home), before,
                         "the UI test wrote into HOME outside its sandbox")


if __name__ == "__main__":
    unittest.main()
