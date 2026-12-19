"""Settings.save never swallows a write error (a
warning is logged and the Settings dialog tells the user), and the unused
keep_failed setting is gone while old files that contain it still load."""

import json
import logging
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import sandbox_paths, sandboxed_xdg

_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


from app.store import settings as cfg


class SettingsFileTest(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-settings-")
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))

    def test_write_error_is_logged_and_reported(self):
        blocker = Path(self.work, "not-a-dir")
        blocker.write_text("a file where the folder should be")
        sandbox_paths(self, settings=blocker / "haulbay" / "settings.json")
        with self.assertLogs("haulbay", level="WARNING") as logs:
            ok = cfg.Settings(output_dir=self.work).save()
        self.assertIs(ok, False)
        self.assertTrue(any("settings" in line.lower() for line in logs.output))

    def test_successful_save_returns_true(self):
        sandbox_paths(self, settings=Path(self.work, "s.json"))
        self.assertIs(cfg.Settings(output_dir=self.work).save(), True)

    def test_keep_failed_is_gone_but_old_files_still_load(self):
        path = Path(self.work, "s.json")
        path.write_text(json.dumps({"keep_failed": False, "keep_success": 7,
                                    "output_dir": self.work}))
        sandbox_paths(self, settings=path)
        s = cfg.Settings.load()
        self.assertEqual(s.keep_success, 7)
        self.assertFalse(hasattr(s, "keep_failed"))
        s.save()
        self.assertNotIn("keep_failed", json.loads(path.read_text()))


class SettingsDialogSaveErrorTest(unittest.TestCase):
    def test_dialog_tells_the_user_when_saving_fails(self):
        from PySide6.QtWidgets import QApplication, QMessageBox

        from app.context import App
        from app.ui.settings import SettingsDialog

        QApplication.instance() or QApplication([])
        work = tempfile.mkdtemp(prefix="sg-settings-dlg-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        sandbox_paths(self, cache=work, db=Path(work, "h.db"),
                      settings=Path(work, "s.json"))
        app = App()
        dialog = SettingsDialog(app)
        self.addCleanup(dialog.deleteLater)
        shown = []
        with mock.patch.object(cfg.Settings, "save", return_value=False), \
                mock.patch("app.ui.settings.autostart.set_enabled"), \
                mock.patch.object(QMessageBox, "warning",
                                  side_effect=lambda *a, **k: shown.append(a[2])):
            dialog.accept_with_current()
        self.assertEqual(len(shown), 1, "the user was not told")
        self.assertIn("could not be saved", shown[0])


    def test_two_failures_never_contradict_each_other(self):
        # "your other settings were saved" came before
        # the save, and the save then failed too; the note named a History tab
        from PySide6.QtWidgets import QApplication, QMessageBox

        from app.context import App
        from app.ui.settings import SettingsDialog

        QApplication.instance() or QApplication([])
        work = tempfile.mkdtemp(prefix="sg-settings-dlg2-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        sandbox_paths(self, cache=work, db=Path(work, "h.db"),
                      settings=Path(work, "s.json"))
        dialog = SettingsDialog(App())
        self.addCleanup(dialog.deleteLater)
        self.assertNotIn("History", dialog.keep_note.text())
        shown = []
        with mock.patch.object(cfg.Settings, "save", return_value=False), \
                mock.patch("app.ui.settings.autostart.set_enabled",
                           side_effect=OSError(13, "Permission denied")), \
                mock.patch.object(QMessageBox, "warning",
                                  side_effect=lambda *a, **k: shown.append(a[2])):
            dialog.accept_with_current()
        self.assertEqual(len(shown), 2)
        self.assertNotIn("were saved", shown[0])
        self.assertIn("could not be saved", shown[1])

if __name__ == "__main__":
    unittest.main()
