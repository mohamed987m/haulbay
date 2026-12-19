"""Diagnostic logging: a Settings switch,
OFF by default. Off: the log keeps warnings, errors and the app.diag lines, and no size
records are written. On: everything (debug details, every action, the size
records) goes into the "logs" folder of Haulbay's data folder, with links
and addresses still stripped. The log moves there from the data folder
itself on the first start (renamed, never deleted)."""

import logging
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import sandboxed_xdg  # noqa: E402

_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


from app import logging_setup  # noqa: E402
from app.core import size_record  # noqa: E402
from app.platform import paths  # noqa: E402
from app.store import settings as cfg  # noqa: E402

SECRET_URL = "https://cdn.example.test/v/index.m3u8?token=SECRETTOKEN&exp=99"


class DiagnosticsCase(unittest.TestCase):
    def setUp(self):
        self.state = paths.state_dir()
        self.addCleanup(logging_setup.reset_file_logging)
        self.addCleanup(setattr, size_record, "ENABLED", size_record.ENABLED)
        haulbay = logging.getLogger("haulbay")
        self.addCleanup(haulbay.setLevel, haulbay.level)

    def start(self, on: bool) -> Path:
        logging_setup.reset_file_logging()
        return logging_setup.start_logging(self.state, on)

    def text(self, path: Path) -> str:
        for handler in logging.getLogger().handlers:
            handler.flush()
        return path.read_text(encoding="utf-8") if path.exists() else ""


class SettingTest(unittest.TestCase):
    # since 0.8.0: on for new installs; an install
    # from before keeps its "off", whether or not its file names the switch
    def test_on_for_a_new_install_and_only_a_real_bool_turns_it_on(self):
        self.assertIs(cfg.Settings().diagnostic_logging, True)
        self.assertIs(cfg.Settings(diagnostic_logging="yes").diagnostic_logging, False)
        self.assertIs(cfg.Settings(diagnostic_logging=True).diagnostic_logging, True)

    def _load(self, text):
        path = paths.settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        if text is None:
            if path.exists():
                path.unlink()
        else:
            path.write_text(text, encoding="utf-8")
            self.addCleanup(lambda: path.unlink(missing_ok=True))
        return cfg.Settings.load()

    def test_no_settings_file_means_on(self):
        self.assertIs(self._load(None).diagnostic_logging, True)

    def test_an_earlier_file_without_the_switch_stays_off(self):
        self.assertIs(self._load('{"theme": "dark"}').diagnostic_logging, False)

    def test_the_users_own_choice_is_kept(self):
        self.assertIs(self._load('{"diagnostic_logging": false}').diagnostic_logging, False)
        self.assertIs(self._load('{"diagnostic_logging": true}').diagnostic_logging, True)

    def test_an_unreadable_file_does_not_switch_it_on(self):
        self.assertIs(self._load("{broken").diagnostic_logging, False)
        self.assertIs(self._load("[]").diagnostic_logging, False)

    def test_a_wrong_typed_switch_stays_off(self):
        for raw in ('"yes"', "null", "1", '"false"'):
            with self.subTest(raw=raw):
                loaded = self._load('{"diagnostic_logging": %s}' % raw)
                self.assertIs(loaded.diagnostic_logging, False)


class LevelsTest(DiagnosticsCase):
    def test_off_keeps_only_warnings_and_errors_in_the_logs_folder(self):
        path = self.start(False)
        self.assertEqual(path, self.state / "logs" / "haulbay.log")
        log = logging.getLogger("haulbay")
        log.info("action cancel on job 7")
        log.warning("a warning line")
        text = self.text(path)
        self.assertNotIn("action cancel on job 7", text)
        self.assertIn("a warning line", text)
        self.assertIs(size_record.ENABLED, False)

    def test_on_keeps_everything_with_links_still_stripped(self):
        path = self.start(True)
        log = logging.getLogger("haulbay")
        log.info("action cancel on job 7")
        log.debug("details for %s", SECRET_URL)
        text = self.text(path)
        self.assertIn("action cancel on job 7", text)
        self.assertIn("details for", text)
        self.assertNotIn("SECRETTOKEN", text)
        self.assertIs(size_record.ENABLED, True)

    def test_other_libraries_debug_lines_stay_out(self):
        root = logging.getLogger()
        self.addCleanup(root.setLevel, root.level)
        root.setLevel(logging.INFO)             # as the app runs
        path = self.start(True)
        self.assertEqual(root.level, logging.INFO, "the root logger is never raised")
        logging.getLogger("otherlib").debug("third-party detail")
        self.assertNotIn("third-party detail", self.text(path))

    def test_verbose_still_shows_haulbays_debug_lines_when_off(self):
        root = logging.getLogger()
        self.addCleanup(root.setLevel, root.level)
        root.setLevel(logging.DEBUG)            # --verbose
        self.start(False)
        self.assertEqual(logging.getLogger("haulbay").getEffectiveLevel(), logging.DEBUG)

    def test_a_traceback_hides_the_home_folder_and_the_link_token(self):
        path = self.start(True)
        try:
            raise ValueError(f"failed for {SECRET_URL} in {Path.home()}/Videos/a.mp4")
        except ValueError:
            logging.getLogger("haulbay").debug("details", exc_info=True)
        text = self.text(path)
        self.assertIn("ValueError", text)
        self.assertNotIn("SECRETTOKEN", text)
        self.assertNotIn(str(Path.home()) + "/", text)
        self.assertIn("~/Videos/a.mp4", text)

    def test_the_diagnosis_lines_are_kept_with_detailed_logs_off(self):
        # the "app.diag" lines always reach the file
        root = logging.getLogger()
        self.addCleanup(root.setLevel, root.level)
        root.setLevel(logging.WARNING)          # even without the app's INFO root
        path = self.start(True)
        logging_setup.apply_diagnostics(False)
        logging.getLogger("app.diag").info("diag job 9: fetch done=3/3")
        logging.getLogger("haulbay").info("action cancel on job 9")
        logging.getLogger("otherlib").info("third-party note")
        text = self.text(path)
        self.assertIn("INFO app.diag: diag job 9: fetch done=3/3", text)
        self.assertNotIn("action cancel on job 9", text)
        self.assertNotIn("third-party note", text)

    def test_switching_it_changes_the_running_log_at_once(self):
        path = self.start(False)
        logging_setup.apply_diagnostics(True)
        logging.getLogger("haulbay").info("now detailed")
        logging_setup.apply_diagnostics(False)
        logging.getLogger("haulbay").info("quiet again")
        text = self.text(path)
        self.assertIn("now detailed", text)
        self.assertNotIn("quiet again", text)


class SizeRecordTest(DiagnosticsCase):
    def test_no_size_record_is_written_when_off(self):
        self.start(False)
        rec = size_record.open_for(41, kind="hls", clock=time.monotonic)
        self.assertFalse(rec.save())
        self.assertFalse((self.state / "logs" / "sizes" / "41.json").exists())

    def test_size_records_go_into_the_logs_folder_when_on(self):
        self.start(True)
        rec = size_record.open_for(42, kind="hls", clock=time.monotonic)
        self.assertTrue(rec.save())
        self.assertTrue((self.state / "logs" / "sizes" / "42.json").exists())


class SizeSummaryTest(DiagnosticsCase):
    """With detailed logs on, each finished download
    leaves ONE plain size line in the log, with what is needed to make the
    estimate better from users' logs; nothing when off."""

    def finish(self, job_id):
        clock = [100.0]
        rec = size_record.open_for(job_id, kind="hls", clock=lambda: clock[0])
        rec.plan([{"name": "v", "container": "ts", "parts": 100, "seconds": 600.0,
                   "byte_ranges": False, "bitrate_tag": False}],
                 bandwidth=2_000_000, average_bandwidth=None, mode="full")
        rec.samples({"v": SimpleNamespace(positions=[0, 50], samples=[1_000_000, 1_200_000])})
        for secs, total in ((0, 130), (5, 112), (12, 104), (30, 101)):
            clock[0] = 100.0 + secs
            rec.shown(total * 1024 * 1024, 2)
        rec.finish(parts_total=100 * 1024 * 1024, file_size=98 * 1024 * 1024)

    def test_on_one_plain_line_with_how_the_estimate_did(self):
        path = self.start(True)
        self.finish(51)
        lines = [ln for ln in self.text(path).splitlines() if "size job 51:" in ln]
        self.assertEqual(len(lines), 1, lines)
        line = lines[0]
        for piece in ("hls ts full", "video 100 parts 600 s", "samples video 2",
                      "first 130.0 MiB", "first off +30.0 %", "last off +1.0 %",
                      "within 5 % after 12 s", "file 98.0 MiB"):
            self.assertIn(piece, line)

    def test_the_line_says_how_many_measured_parts_were_reused(self):
        # a report once said "nothing logs which part went where"
        path = self.start(True)
        clock = [100.0]
        rec = size_record.open_for(53, kind="hls", clock=lambda: clock[0])
        rec.plan([{"name": "v", "container": "ts", "parts": 100, "seconds": 600.0,
                   "byte_ranges": False, "bitrate_tag": False}],
                 bandwidth=None, average_bandwidth=None, mode="full")
        rec.reused(8)
        rec.finish(parts_total=100, file_size=98)
        lines = [ln for ln in self.text(path).splitlines() if "size job 53:" in ln]
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("reused 8", lines[0])

    def test_off_no_size_line(self):
        path = self.start(False)
        self.finish(52)
        self.assertNotIn("size job 52:", self.text(path))


class MoveTest(DiagnosticsCase):
    def test_the_old_log_and_size_records_are_moved_not_deleted(self):
        self.state = Path(tempfile.mkdtemp(prefix="hb-diag-"))   # a first start
        self.addCleanup(shutil.rmtree, self.state, True)
        (self.state / "haulbay.log").write_text("old line\n")
        (self.state / "haulbay.log.1").write_text("older line\n")
        (self.state / "sizes").mkdir(exist_ok=True)
        (self.state / "sizes" / "5.json").write_text("{}")
        self.start(False)
        logs = self.state / "logs"
        self.assertIn("old line", (logs / "haulbay.log").read_text())
        self.assertEqual((logs / "haulbay.log.1").read_text(), "older line\n")
        self.assertTrue((logs / "sizes" / "5.json").exists())
        self.assertFalse((self.state / "haulbay.log").exists())
        self.assertFalse((self.state / "sizes").exists())

    def test_a_failing_move_still_starts_the_log(self):
        self.state = Path(tempfile.mkdtemp(prefix="hb-diag-"))
        self.addCleanup(shutil.rmtree, self.state, True)
        (self.state / "haulbay.log").write_text("old line\n")
        with mock.patch.object(Path, "rename", side_effect=OSError(18, "cross-device")):
            path = self.start(True)
        logging.getLogger("haulbay").info("still logging")
        self.assertIn("still logging", self.text(path))
        self.assertTrue((self.state / "haulbay.log").exists(), "the old log is kept")
        self.assertIs(size_record.ENABLED, True)

    def test_the_doctor_reads_the_log_where_it_is(self):
        path = self.start(False)
        logging.getLogger("haulbay").warning("doctor line")
        self.text(path)
        self.assertIn("doctor line", logging_setup.tail_log(5))


class SettingsWindowTest(unittest.TestCase):
    def setUp(self):
        from PySide6.QtWidgets import QApplication

        QApplication.instance() or QApplication([])
        from app.context import App
        from app.ui import settings as ui_settings

        self.ui = ui_settings
        self.app = App()
        self.addCleanup(logging_setup.reset_file_logging)
        self.addCleanup(setattr, size_record, "ENABLED", size_record.ENABLED)
        self.dialog = ui_settings.SettingsDialog(self.app)
        self.addCleanup(self.dialog.deleteLater)

    def test_the_switch_follows_the_setting_and_a_change_applies_at_once(self):
        self.assertEqual(self.dialog.diagnostics_check.isChecked(),
                         self.app.settings.diagnostic_logging)
        wanted = not self.app.settings.diagnostic_logging
        self.dialog.diagnostics_check.setChecked(wanted)
        with mock.patch.object(logging_setup, "apply_diagnostics") as apply, \
                mock.patch.object(cfg.Settings, "save", return_value=True):
            self.dialog.accept_with_current()
        self.assertIs(self.app.settings.diagnostic_logging, wanted)
        apply.assert_called_once_with(wanted)

    def test_open_logs_folder_opens_it(self):
        # the pointer kept loading (as Show in folder did),
        # so the folder opens through app/platform/reveal.py
        with mock.patch.object(self.ui.reveal, "open_folder") as open_folder:
            self.dialog.open_logs_button.click()
        open_folder.assert_called_once_with(str(paths.state_dir() / "logs"))
        self.assertTrue((paths.state_dir() / "logs").is_dir())


if __name__ == "__main__":
    unittest.main()
