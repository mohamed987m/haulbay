"""A log file with token scrubbing.

Every URL that reaches the log must go through the existing query-stripping:
a URL with ?token=SECRET must never put SECRET into the file. The file lives
in <state_dir>/app.log and rotates at about 1 MB.
"""

import logging
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import logging_setup

SECRET_URL = "https://cdn.example.test/video/index.m3u8?token=SECRETTOKEN&exp=99"


class LoggingSetupTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="sg-log-")
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        self.state = os.path.join(self.root, "state")
        os.makedirs(self.state)
        self.log_path = os.path.join(self.state, "haulbay.log")

    def _log(self, *args, **kwargs):
        logging_setup.reset_file_logging()
        path = logging_setup.setup_file_logging(self.state, *args, **kwargs)
        self.addCleanup(logging_setup.reset_file_logging)
        return path

    def test_log_file_is_created_in_the_state_dir(self):
        self._log()
        self.assertTrue(os.path.isfile(self.log_path))

    def test_secret_never_reaches_the_file(self):
        self._log()
        log = logging.getLogger("haulbay")
        log.error("failed to open %s", SECRET_URL)
        logging.shutdown()
        with open(self.log_path) as f:
            text = f.read()
        self.assertNotIn("SECRETTOKEN", text)
        self.assertIn("cdn.example.test", text, "the readable part is gone")

    def test_traceback_is_written(self):
        self._log()
        log = logging.getLogger("haulbay")
        try:
            raise RuntimeError("boom-detail")
        except RuntimeError:
            log.exception("something failed")
        logging.shutdown()
        with open(self.log_path) as f:
            text = f.read()
        self.assertIn("Traceback", text)
        self.assertIn("boom-detail", text)

    def test_rotation_at_about_1mb(self):
        # scaled down: 20 KB per file, so the rotation itself is what the
        # test measures (not the production 1 MB default)
        self._log(max_bytes=20 * 1024)
        log = logging.getLogger("haulbay")
        log.setLevel(logging.INFO)
        for i in range(120):
            log.error("filler line %04d " + "x" * 400, i)
        for handler in logging.getLogger().handlers:
            handler.flush()
        rotated = sorted(Path(self.state).glob("haulbay.log*"))
        names = [p.name for p in rotated]
        self.assertTrue(any(n.startswith("haulbay.log.") for n in names),
                        f"nothing was rotated: {names}")
        for p in rotated:
            self.assertLessEqual(p.stat().st_size, 30 * 1024,
                                 f"{p.name} is {p.stat().st_size} bytes")

    def test_tail_log_returns_the_last_lines(self):
        self._log()
        log = logging.getLogger("haulbay")
        for i in range(60):
            log.info("doctor line %02d", i)
        for handler in logging.getLogger().handlers:
            handler.flush()
        text = logging_setup.tail_log(20, Path(self.log_path))
        lines = [l for l in text.splitlines() if l.strip()]
        self.assertEqual(len(lines), 20)
        self.assertIn("doctor line 59", text)
        self.assertIn("doctor line 40", text)

    def test_doctor_cli_prints_the_log_tail(self):
        self._log()
        log = logging.getLogger("haulbay")
        for i in range(5):
            log.info("doctor cli line %02d", i)
        for handler in logging.getLogger().handlers:
            handler.flush()
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        env = dict(os.environ)
        env["HAULBAY_STATE_DIR"] = self.state
        probe = subprocess.run(
            [sys.executable, "-c",
             "import sys; sys.path.insert(0, %r);"
             "from app.logging_setup import tail_log;"
             "print(tail_log(20))" % root],
            capture_output=True, text=True, timeout=120, env=env)
        self.assertEqual(probe.returncode, 0, probe.stderr[-1500:])
        self.assertIn("doctor cli line 04", probe.stdout)


if __name__ == "__main__":
    unittest.main()
