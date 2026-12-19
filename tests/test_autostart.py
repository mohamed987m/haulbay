"""Login autostart desktop entry."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.platform import autostart, paths
from tests.helpers import sandboxed_xdg
from tests.platform_skips import linux_only  # noqa: E402


@linux_only("the XDG .desktop autostart entry; Windows: tests/test_win_autostart.py")
class AutostartTest(unittest.TestCase):
    def test_enable_writes_a_tray_desktop_entry(self):
        with sandboxed_xdg():
            path = autostart.set_enabled(True)
            self.assertEqual(path, paths.config_dir().parent / "autostart" / "haulbay.desktop")
            self.assertTrue(path.is_file())
            text = path.read_text()
            self.assertIn("[Desktop Entry]", text)
            self.assertIn("Name=Haulbay", text)
            self.assertIn(" -m app.main --tray", text)
            self.assertIn("Terminal=false", text)
            self.assertNotIn("Terminal=true", text)
            self.assertIn(f"Path={Path(__file__).resolve().parent.parent}", text)

    def test_disable_removes_the_entry_and_is_idempotent(self):
        with sandboxed_xdg():
            path = autostart.set_enabled(True)
            self.assertTrue(path.exists())
            autostart.set_enabled(False)
            self.assertFalse(path.exists())
            autostart.set_enabled(False)
            self.assertFalse(path.exists())

    def test_status_reflects_the_entry(self):
        with sandboxed_xdg():
            self.assertFalse(autostart.is_enabled())
            autostart.set_enabled(True)
            self.assertTrue(autostart.is_enabled())
            autostart.set_enabled(False)
            self.assertFalse(autostart.is_enabled())


if __name__ == "__main__":
    unittest.main()
