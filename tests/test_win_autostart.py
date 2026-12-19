"""Start at login on Windows through the per-user Run
value, with a fake registry: enable writes a quoted command with --tray,
disable removes it (twice is harmless), and a sandboxed run neither reads
nor changes the real value."""

import unittest
from unittest import mock

from app.platform import spawn as seam_spawn
from app.platform.windows import autostart, paths, winapi
from tests.win_fakes import FakeWinreg

RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"


class WindowsAutostartTest(unittest.TestCase):
    def setUp(self):
        self.reg = FakeWinreg()
        patches = [mock.patch.object(winapi, "winreg", return_value=self.reg),
                   mock.patch.object(paths, "is_sandboxed", return_value=False),
                   mock.patch.object(seam_spawn, "app_command",
                                     side_effect=lambda *a: [r"C:\Program Files\H\haulbay.exe", *a])]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def test_enable_and_disable_the_run_value(self):
        self.assertFalse(autostart.is_enabled())
        self.assertTrue(autostart.set_enabled(True))
        self.assertEqual(self.reg.value(RUN, "Haulbay"),
                         '"C:\\Program Files\\H\\haulbay.exe" --tray')
        self.assertTrue(autostart.is_enabled())
        self.assertTrue(autostart.set_enabled(False))
        self.assertFalse(autostart.is_enabled())
        self.assertTrue(autostart.set_enabled(False), "removing twice is harmless")

    def test_a_sandboxed_run_leaves_the_real_value_alone(self):
        autostart.set_enabled(True)
        paths.is_sandboxed.return_value = True
        self.assertFalse(autostart.is_enabled())
        self.assertFalse(autostart.set_enabled(False))
        self.assertIsNotNone(self.reg.value(RUN, "Haulbay"))
        self.assertTrue(autostart.set_enabled(True, "haulbay-test-1"),
                        "a test value name is allowed: the real tests use one")


if __name__ == "__main__":
    unittest.main()
