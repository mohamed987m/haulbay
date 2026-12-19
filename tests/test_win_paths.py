"""The Windows folders (app/platform/windows/paths.py), on Linux
with the Win32 door (winapi) replaced: env values win (so a sandbox works),
Known Folders otherwise, never created; a sandbox is detected from either
folder; the seam's hook names are the public functions."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app.platform.windows import winapi
from app.platform.windows import paths as wpaths

ROAMING, LOCAL = winapi.FOLDERID["RoamingAppData"], winapi.FOLDERID["LocalAppData"]


class WindowsPathsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sg-win-"))
        self.real = {ROAMING: str(self.tmp / "Roaming"), LOCAL: str(self.tmp / "Local"),
                     winapi.FOLDERID["Downloads"]: str(self.tmp / "Downloads")}
        (self.tmp / "Downloads").mkdir()
        patches = [mock.patch.object(winapi, "known_folder", side_effect=self.real.get),
                   mock.patch.dict(os.environ, {"APPDATA": self.real[ROAMING],
                                                "LOCALAPPDATA": self.real[LOCAL]})]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_base_folders_follow_the_environment(self):
        self.assertEqual(wpaths.config_home(), Path(self.real[ROAMING]))
        self.assertEqual(wpaths.state_home(), Path(self.real[LOCAL]))
        self.assertEqual(wpaths.cache_home(), Path(self.real[LOCAL]) / "cache",
                         "kept apart from the state folder (--purge)")
        for d in (wpaths.config_home(), wpaths.state_home(), wpaths.cache_home()):
            self.assertFalse(d.exists(), "a path function must never create a folder")

    def test_a_relative_or_empty_env_value_falls_back_to_the_known_folder(self):
        with mock.patch.dict(os.environ, {"APPDATA": "relative", "LOCALAPPDATA": ""}):
            self.assertEqual(wpaths.config_home(), Path(self.real[ROAMING]))
            self.assertEqual(wpaths.state_home(), Path(self.real[LOCAL]))
            self.assertFalse(wpaths.is_sandboxed(), "the known folders are in use: the real account")

    def test_real_account_is_not_sandboxed_and_reads_known_folders(self):
        self.assertFalse(wpaths.is_sandboxed())
        self.assertEqual(wpaths.user_dir("DOWNLOAD"), str(self.tmp / "Downloads"))
        self.assertEqual(wpaths.user_dir("VIDEOS"), "", "a missing folder means none")
        self.assertEqual(wpaths.user_dir("NOSUCHKIND"), "")

    def test_either_folder_elsewhere_is_a_sandbox_that_reads_no_known_folder(self):
        for env in ("APPDATA", "LOCALAPPDATA"):
            with mock.patch.dict(os.environ, {env: str(self.tmp / "sandbox")}):
                self.assertTrue(wpaths.is_sandboxed(), env)
                self.assertEqual(wpaths.user_dir("DOWNLOAD"), "")

    def test_no_known_folder_answer_counts_as_sandboxed(self):
        winapi.known_folder.side_effect = lambda guid: None
        self.assertTrue(wpaths.is_sandboxed(), "fail safe: never touch an account we cannot name")

    def test_the_seam_names_are_the_public_functions(self):
        names = {"_config_home": wpaths.config_home, "_state_home": wpaths.state_home,
                 "_cache_home": wpaths.cache_home, "_user_dir": wpaths.user_dir}
        for name, fn in names.items():
            self.assertIs(getattr(wpaths, name), fn)

if __name__ == "__main__":
    unittest.main()
