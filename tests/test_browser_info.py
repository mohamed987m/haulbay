"""read-only Firefox/add-on detection on fake trees."""

import json
import os
import tempfile
import unittest
from pathlib import Path

from app import ADDON_ID
from app.browser_info import BrowserInfo


class BrowserInfoTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="sg-browser-"))
        self.home = self.root / "home"
        self.profile = self.home / ".mozilla" / "firefox" / "abc.default"
        self.profile.mkdir(parents=True)
        (self.home / ".mozilla" / "firefox" / "profiles.ini").write_text(
            "[Profile0]\nName=default\nIsRelative=1\nPath=abc.default\nDefault=1\n")
        self.proc = self.root / "proc"

    def addon(self, *, active=True, user_disabled=False, app_disabled=False):
        (self.profile / "extensions.json").write_text(json.dumps({"addons": [{
            "id": ADDON_ID, "active": active,
            "userDisabled": user_disabled, "appDisabled": app_disabled,
        }]}))

    def test_installed_and_enabled(self):
        self.addon()
        info = BrowserInfo(home=str(self.home), proc_root=str(self.proc))
        self.assertEqual(info.addon_state(), "installed and enabled")

    def test_installed_but_disabled(self):
        self.addon(active=False, user_disabled=True)
        info = BrowserInfo(home=str(self.home), proc_root=str(self.proc))
        self.assertEqual(info.addon_state(), "installed but disabled")

    def test_absent(self):
        info = BrowserInfo(home=str(self.home), proc_root=str(self.proc))
        self.assertEqual(info.addon_state(), "not found")

    def test_snap_profile_is_read(self):
        snap = (self.home / "snap" / "firefox" / "common" / ".mozilla" /
                "firefox")
        prof = snap / "snap.default"
        prof.mkdir(parents=True)
        (snap / "profiles.ini").write_text(
            "[Profile0]\nName=snap\nIsRelative=1\nPath=snap.default\n")
        (prof / "extensions.json").write_text(json.dumps({"addons": [{
            "id": ADDON_ID, "active": True,
            "userDisabled": False, "appDisabled": False,
        }]}))
        info = BrowserInfo(home=str(self.home), proc_root=str(self.proc))
        self.assertEqual(info.addon_state(), "installed and enabled")

    def test_firefox_running_scans_proc_without_writing(self):
        pid = self.proc / "4242"
        pid.mkdir(parents=True)
        (pid / "cmdline").write_bytes(b"/usr/lib/firefox/firefox\0--new-window\0")
        info = BrowserInfo(home=str(self.home), proc_root=str(self.proc))
        self.assertTrue(info.firefox_running())
        self.assertFalse((self.root / "touched").exists())

    def test_status_text_names_every_part(self):
        self.addon()
        info = BrowserInfo(home=str(self.home), proc_root=str(self.proc))
        text = info.status_text(connected=False)
        self.assertIn("Firefox: not running", text)
        self.assertIn("Extension: installed and enabled", text)
        self.assertIn("Connection: not connected", text)
        self.assertNotIn(str(self.home), text)


if __name__ == "__main__":
    unittest.main()
