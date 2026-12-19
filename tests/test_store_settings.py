"""app/store/settings - tolerant load, atomic save, unknown
keys kept, the C1 cleanup switch (default off) and one save per dialog OK."""

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests.platform_skips import assert_mode  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import DialogPatcher, sandbox_paths, sandboxed_xdg  # noqa: E402

_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


from app.store import settings as store_settings  # noqa: E402
from app.store.settings import Settings  # noqa: E402


class SettingsFileCase(unittest.TestCase):
    def setUp(self):
        self.work = Path(tempfile.mkdtemp(prefix="sg-set-"))
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))
        self.path = self.work / "cfg" / "settings.json"
        sandbox_paths(self, settings=self.path)

    def _write(self, text):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(text)


class TolerantLoadTest(SettingsFileCase):
    def test_missing_file_gives_defaults_without_a_warning(self):
        with self.assertNoLogs("haulbay", level="WARNING"):
            s = Settings.load()
        self.assertFalse(s.auto_clean_partials)
        self.assertEqual(s.partials_keep_hours, 24)

    def test_non_object_empty_and_truncated_files_give_defaults(self):
        for text in ("[1, 2, 3]", '"text"', "", '{"concurrency": 4', "null"):
            with self.subTest(text=text):
                self._write(text)
                with self.assertLogs("haulbay", level="WARNING") as logs:
                    s = Settings.load()
                self.assertEqual(len(logs.output), 1)
                self.assertEqual(s.concurrency, store_settings.DEFAULT_CONCURRENCY)

    def test_wrong_types_fall_back_one_by_one(self):
        self._write(json.dumps({"concurrency": "8", "exact_cut": "yes",
                                "column_widths": [], "keep_success": 7,
                                "auto_clean_partials": 1}))
        with self.assertLogs("haulbay", level="WARNING") as logs:
            s = Settings.load()
        self.assertEqual(s.keep_success, 7)
        self.assertEqual(s.concurrency, store_settings.DEFAULT_CONCURRENCY)
        self.assertFalse(s.exact_cut)
        self.assertEqual(s.column_widths, {})
        self.assertFalse(s.auto_clean_partials)
        self.assertEqual(len(logs.output), 1)
        for key in ("concurrency", "exact_cut", "column_widths", "auto_clean_partials"):
            self.assertIn(key, logs.output[0])

    def test_the_speed_limits_are_off_by_default_and_kept_in_range(self):
        # KiB/s, 0 = Off; below one read chunk (64 KiB) is raised to it
        s = Settings()
        self.assertEqual((s.limit_all_kib, s.limit_each_kib), (0, 0))
        self.assertEqual(Settings(limit_all_kib=10, limit_each_kib=-5).limit_all_kib, 64)
        self.assertEqual(Settings(limit_each_kib=-5).limit_each_kib, 0)
        self.assertEqual(Settings(limit_each_kib="x").limit_each_kib, 0)

    def test_unknown_keys_are_kept_on_save(self):
        self._write(json.dumps({"future_option": {"a": 1}, "keep_success": 3}))
        s = Settings.load()
        self.assertTrue(s.save())
        data = json.loads(self.path.read_text())
        self.assertEqual(data["future_option"], {"a": 1})
        self.assertEqual(data["keep_success"], 3)

    def test_old_partial_hours_move_to_the_new_key_and_cleanup_stays_off(self):
        self._write(json.dumps({"keep_partial_hours": 48, "keep_failed": True}))
        s = Settings.load()
        self.assertEqual(s.partials_keep_hours, 48)
        self.assertFalse(s.auto_clean_partials)
        self.assertIsNone(s.cleanup_hours())
        s.save()
        data = json.loads(self.path.read_text())
        self.assertNotIn("keep_partial_hours", data)
        self.assertNotIn("keep_failed", data)
        self.assertEqual(data["partials_keep_hours"], 48)

    def test_cleanup_hours_only_when_switched_on(self):
        self.assertIsNone(Settings(partials_keep_hours=5).cleanup_hours())
        self.assertEqual(Settings(auto_clean_partials=True,
                                  partials_keep_hours=5).cleanup_hours(), 5)


class AtomicSaveTest(SettingsFileCase):
    def test_save_is_private_and_leaves_no_temp_file(self):
        self.assertTrue(Settings(keep_success=9).save())
        assert_mode(self, self.path, 0o600)
        self.assertEqual([p.name for p in self.path.parent.iterdir()], ["settings.json"])
        assert_mode(self, self.path.parent, 0o700)

    def test_a_failed_write_keeps_the_old_file(self):
        Settings(keep_success=1).save()
        with mock.patch("app.store.atomic.os.replace", side_effect=OSError("disk full")), \
                self.assertLogs("haulbay", level="WARNING"):
            self.assertFalse(Settings(keep_success=2).save())
        self.assertEqual(json.loads(self.path.read_text())["keep_success"], 1)
        self.assertEqual([p.name for p in self.path.parent.iterdir()], ["settings.json"])


class SettingsDialogTest(SettingsFileCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.qt = QApplication.instance() or QApplication([])

    def _dialog(self):
        from app.context import App
        from app.ui.settings import SettingsDialog

        sandbox_paths(self, cache=self.work / "cache", db=self.work / "h.db",
                      settings=self.path)
        app = App()
        (self.work / "out").mkdir(exist_ok=True)
        dlg = SettingsDialog(app)
        dlg.category_edits["Video"].setText(str(self.work / "out"))
        return app, dlg

    def test_cleanup_switch_is_off_and_hours_follow_it(self):
        app, dlg = self._dialog()
        self.assertFalse(dlg.clean_check.isChecked())
        self.assertFalse(dlg.partial_spin.isEnabled())
        dlg.clean_check.setChecked(True)
        self.assertTrue(dlg.partial_spin.isEnabled())
        dlg.partial_spin.setValue(6)
        with DialogPatcher(sys.modules[type(dlg).__module__]):
            dlg.accept_with_current()
        self.assertTrue(app.settings.auto_clean_partials)
        self.assertEqual(app.settings.partials_keep_hours, 6)
        data = json.loads(self.path.read_text())
        self.assertEqual((data["auto_clean_partials"], data["partials_keep_hours"]),
                         (True, 6))

    def test_ok_saves_the_settings_once(self):
        app, dlg = self._dialog()
        with mock.patch.object(Settings, "save", autospec=True,
                               return_value=True) as save, \
                DialogPatcher(sys.modules[type(dlg).__module__]):
            dlg.accept_with_current()
        self.assertEqual(save.call_count, 1)


if __name__ == "__main__":
    unittest.main()
