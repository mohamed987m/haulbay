"""Asking logind whether Haulbay may
shut the computer down, and doing it, through `busctl`. A fake `busctl`
first on PATH answers yes / challenge / inhibited / refuses; the real one
is NEVER called by a test (the guard below: power.py finds busctl only
through PATH, so the fake always wins)."""

import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.platform import power  # noqa: E402
from tests.platform_skips import linux_only  # noqa: E402


@linux_only("logind through a fake busctl; Windows (shutdown.exe, refused in a sandbox): tests/test_win_power.py")
class PowerTest(unittest.TestCase):
    def fake(self, answer="yes", off_exit=0, off_err=""):
        folder = tempfile.mkdtemp(prefix="haulbay-fake-busctl-")
        self.log = Path(folder, "calls.log")
        script = Path(folder, "busctl")
        script.write_text(
            "#!/bin/sh\n"
            f'echo "$@" >> "{self.log}"\n'
            'case "$*" in\n'
            f'  *CanPowerOff*) echo \'s "{answer}"\' ;;\n'
            f'  *PowerOff*) echo "{off_err}" >&2; exit {off_exit} ;;\n'
            "esac\n")
        script.chmod(0o755)
        env = mock.patch.dict(os.environ, {"PATH": folder + os.pathsep + os.environ["PATH"]})
        env.start()
        self.addCleanup(env.stop)

    def test_yes_lets_haulbay_shut_down(self):
        self.fake("yes")
        self.assertEqual(power.can_power_off(),
                         (True, "This computer lets Haulbay shut it down."))

    def test_a_password_or_an_inhibitor_is_said_in_plain_words(self):
        self.fake("challenge")
        ok, text = power.can_power_off()
        self.assertFalse(ok)
        self.assertIn("password", text)
        self.fake("inhibitor-blocked")
        ok, text = power.can_power_off()
        self.assertFalse(ok)
        self.assertIn("another program is blocking it", text)
        self.fake("no")
        self.assertEqual(power.can_power_off(), (False, "The system does not allow it."))

    def test_power_off_asks_without_a_password_prompt(self):
        self.fake("yes")
        self.assertEqual(power.power_off(), (True, ""))
        call = self.log.read_text().splitlines()[-1]
        self.assertTrue(call.endswith("org.freedesktop.login1.Manager PowerOff b false"), call)

    def test_a_refusal_is_told(self):
        self.fake("yes", off_exit=1,
                  off_err="Call failed: Operation denied due to active block inhibitor")
        self.assertEqual(power.power_off(),
                         (False, "Haulbay could not shut down the computer: "
                                 "another program is blocking it."))

    def test_no_busctl_says_so(self):
        with mock.patch.dict(os.environ, {"PATH": tempfile.mkdtemp()}):
            ok, text = power.can_power_off()
            self.assertFalse(ok)
            self.assertIn("busctl", text)
            self.assertFalse(power.power_off()[0])

    def test_guard_busctl_is_found_only_through_path(self):
        # a test's fake on PATH must always win: no absolute path to the real one
        source = Path(power.__file__).read_text()
        self.assertNotRegex(source, re.compile(r"[\"']/(usr/)?s?bin/busctl"))
        self.assertIn('shutil.which("busctl")', source)


if __name__ == "__main__":
    unittest.main()
