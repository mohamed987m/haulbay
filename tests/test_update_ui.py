"""Settings > About, the "A new update is available" window and the automatic
check. The real SettingsDialog and
UpdateDialog, offscreen in a sandboxed home; only the network check and the
download are faked (their own tests run them against localhost)."""

from __future__ import annotations

import os
import re
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import sandbox_paths, sandboxed_xdg  # noqa: E402
from tests.platform_skips import linux_only  # noqa: E402

_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


from PySide6.QtWidgets import QApplication, QGroupBox, QPlainTextEdit  # noqa: E402

from app import __version__  # noqa: E402
from app.store import settings as cfg  # noqa: E402
from app.support import updates  # noqa: E402
from app.ui import report_dialog, update_flow  # noqa: E402
from app.ui.update_flow import UpdateController, UpdateDialog  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def _wait(condition, seconds=5.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        QApplication.processEvents()
        if condition():
            return True
        time.sleep(0.01)
    return False


def _newer(version="9.0.0", notes="Fixed things"):
    return updates.Check(updates.NEWER, f"Haulbay {version} is available (you have 0.8.1).",
                         version, notes, {f"haulbay_{version}-1_amd64.deb": (10, None)})


def _outcome(outcome):
    return updates.Check(outcome, updates.MESSAGES.get(outcome, "You have the newest version (0.8.1)."))


class _Base(unittest.TestCase):
    def setUp(self):
        QApplication.instance() or QApplication([])
        self.work = Path(tempfile.mkdtemp(prefix="hb-upd-ui-"))
        self.addCleanup(shutil.rmtree, self.work, True)
        sandbox_paths(self, cache=self.work, db=self.work / "h.db",
                      settings=self.work / "s.json")
        self.settings = cfg.Settings()
        self.checks = []
        self.downloads = []
        self.result = _newer()

    def fake_check(self, current=__version__, why="button", **kw):
        self.checks.append(why)
        return self.result

    def fake_download(self, *args, **kwargs):
        self.downloads.append((args, kwargs))
        return updates.Download(False, updates.CANCELLED)

    def controller(self):
        c = UpdateController(self.settings, check=self.fake_check,
                             download=self.fake_download, kind=lambda: "deb",
                             folder=self.work / "updates")
        self.addCleanup(c.deleteLater)
        return c

    def shown(self, c):
        from shiboken6 import isValid
        return c.dialog if c.dialog is not None and isValid(c.dialog) and c.dialog.isVisible() else None


class AboutTest(_Base):
    def dialog(self, updates_controller=None):
        from app.context import App
        from app.ui.settings import SettingsDialog

        self.app = App()
        dialog = SettingsDialog(self.app, updates=updates_controller or self.controller())
        self.addCleanup(dialog.deleteLater)
        return dialog

    # 20
    @linux_only("the stand-in ffmpeg is a shell script")
    def test_about_is_the_last_group_and_shows_the_versions(self):
        fake = self.work / "bin" / "ffmpeg"
        fake.parent.mkdir()
        fake.write_text("#!/bin/sh\necho 'ffmpeg version 9.0.2-test Copyright (c) the makers'\n")
        fake.chmod(0o755)
        with mock.patch.object(updates.tools, "find_tool", return_value=str(fake)), \
                mock.patch.object(updates.tools, "bundled_tool", return_value=str(fake)):
            dialog = self.dialog()
            self.assertTrue(_wait(lambda: "9.0.2" in dialog.ffmpeg_label.text()))
        groups = dialog.findChildren(QGroupBox)
        self.assertEqual(groups[-1].title(), "About")
        self.assertEqual(dialog.version_label.text(), f"Haulbay {__version__}")
        self.assertEqual(dialog.ffmpeg_label.text(), "ffmpeg 9.0.2-test (bundled)")
        self.assertTrue(dialog.ytdlp_label.text().startswith(("yt-dlp ", "yt-dlp not installed")))
        self.assertEqual(dialog.check_button.text(), "Check for updates")
        self.assertTrue(dialog.download_button.isHidden())
        self.assertTrue(dialog.apply_button.isHidden())

    @linux_only("the stand-in ffmpeg is a shell script")
    def test_system_or_missing_ffmpeg_and_missing_yt_dlp(self):
        self.assertEqual(updates.ffmpeg_text(None, None), "ffmpeg not found")
        fake = self.work / "ffmpeg"
        fake.write_text("#!/bin/sh\necho 'ffmpeg version n9.0.1 Copyright'\n")
        fake.chmod(0o755)
        self.assertEqual(updates.ffmpeg_text(str(fake), "/elsewhere"),
                         "ffmpeg n9.0.1 (your system's)")
        with mock.patch.dict(sys.modules, {"yt_dlp": None, "yt_dlp.version": None}):
            self.assertEqual(updates.ytdlp_text(), "yt-dlp not installed")

    def test_the_yt_dlp_version_is_read_without_loading_yt_dlp(self):
        # About asks on a worker thread: loading the whole package there let a
        # garbage collection free Qt objects off the window's thread (a crash)
        import site
        import subprocess
        code = ("import sys; from app.support import updates; print(updates.ytdlp_text()); "
                "print(sorted(m for m in sys.modules if m == 'yt_dlp' or m.startswith('yt_dlp.')))")
        env = dict(os.environ)    # the sandboxed HOME hides a per-user yt-dlp otherwise
        if site.ENABLE_USER_SITE and site.USER_BASE:
            env["PYTHONUSERBASE"] = site.USER_BASE
        out = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parent.parent,
                             capture_output=True, text=True, timeout=60, env=env)
        text, loaded = out.stdout.splitlines()[:2]
        self.assertRegex(text, r"^yt-dlp \d{4}\.\d{2}\.\d{2}", out.stderr)
        self.assertEqual(loaded, "[]", "the yt_dlp package was loaded")

    # 21 (About side): a known newer version shows Download update
    def test_a_newer_version_shows_download_update_in_about(self):
        c = self.controller()
        dialog = self.dialog(c)
        dialog.show()
        dialog.check_button.click()
        self.assertTrue(_wait(lambda: self.shown(c) is not None))
        self.assertFalse(dialog.download_button.isHidden())
        self.assertEqual(dialog.download_button.text(), "Download update")
        c.dialog.close()
        dialog.download_button.click()
        self.assertTrue(_wait(lambda: self.downloads))

    # 22-23
    def test_checking_is_disabled_and_a_second_press_starts_nothing(self):
        gate = threading.Event()

        def slow_check(*a, **k):
            self.checks.append("button")
            gate.wait(5)
            return _outcome(updates.NEWEST)

        c = UpdateController(self.settings, check=slow_check, download=self.fake_download,
                             kind=lambda: "deb", folder=self.work / "updates")
        self.addCleanup(c.deleteLater)
        dialog = self.dialog(c)
        dialog.check_button.click()
        self.assertEqual(dialog.check_button.text(), "Checking…")
        self.assertFalse(dialog.check_button.isEnabled())
        self.assertFalse(c.check_now(dialog))
        self.assertTrue(any(w.isRunning() for w in report_dialog.running_workers()),
                        "the worker is in the joined-at-quit list")
        gate.set()
        self.assertTrue(_wait(lambda: dialog.check_button.isEnabled()))
        self.assertEqual(self.checks, ["button"])
        self.assertEqual(dialog.check_button.text(), "Check for updates")

    def test_a_check_whose_settings_window_closed_shows_nothing(self):
        c = self.controller()
        dialog = self.dialog(c)
        dialog.show()
        dialog.check_button.click()
        dialog.hide()
        self.assertTrue(_wait(lambda: not c.checking))
        QApplication.processEvents()
        self.assertIsNone(self.shown(c))

    def test_settings_uses_the_main_windows_controller(self):
        from PySide6.QtWidgets import QWidget
        from app.context import App
        from app.ui.settings import SettingsDialog

        parent = QWidget()
        self.addCleanup(parent.deleteLater)
        parent.updates = self.controller()
        dialog = SettingsDialog(App(), parent)
        self.assertIs(dialog.updates, parent.updates)

    # 30 + saving
    def test_the_automatic_switch_greys_out_the_choice_and_is_saved(self):
        dialog = self.dialog()
        self.assertFalse(dialog.auto_check.isChecked())
        self.assertFalse(dialog.when_combo.isEnabled())
        self.assertEqual(dialog.when_combo.currentData(), "week")
        dialog.auto_check.setChecked(True)
        self.assertTrue(dialog.when_combo.isEnabled())
        dialog.when_combo.setCurrentIndex(dialog.when_combo.findData("start"))
        with mock.patch("app.ui.settings.autostart.set_enabled"):
            dialog.accept_with_current()
        self.assertTrue(self.app.settings.update_auto)
        self.assertEqual(self.app.settings.update_when, "start")


class ResultWindowTest(_Base):
    def show(self, result, automatic=False):
        c = self.controller()
        c.show_result(result, automatic=automatic)
        return c, c.dialog

    def buttons(self, dialog):
        return {name for name in ("update", "cancel", "close", "page")
                if not getattr(dialog, f"{name}_button").isHidden()}

    # 21
    def test_each_answer_shows_its_sentence_and_only_its_buttons(self):
        c, dialog = self.show(_newer())
        self.assertEqual(dialog.windowTitle(), "A new update is available")
        self.assertEqual(dialog.message.text(), "Haulbay 9.0.0 is available (you have 0.8.1).")
        self.assertEqual(self.buttons(dialog), {"update", "cancel", "page"})
        self.assertEqual(dialog.update_button.text(), "Update")
        expected = {updates.NEWEST: {"close"}, updates.NO_CONNECTION: {"close"},
                    updates.NO_RELEASE: {"close"}, updates.NOT_SET_UP: {"close"},
                    updates.TOO_MANY: {"close", "page"}, updates.BAD_ANSWER: {"close", "page"},
                    updates.UNREADABLE: {"close", "page"}}
        for outcome, wanted in expected.items():
            _, dialog = self.show(_outcome(outcome))
            self.assertEqual(dialog.message.text(), updates.MESSAGES.get(outcome, dialog.message.text()))
            self.assertEqual(self.buttons(dialog), wanted, outcome)
        _, dialog = self.show(updates.Check(updates.NEWEST, "You have the newest version (0.8.1)."))
        self.assertEqual(dialog.message.text(), "You have the newest version (0.8.1).")

    def test_update_starts_the_download_with_the_expected_file(self):
        c, dialog = self.show(_newer())
        dialog.update_button.click()
        self.assertTrue(_wait(lambda: self.downloads))
        args, kwargs = self.downloads[0]
        self.assertEqual(args[1:5], ("9.0.0", "haulbay_9.0.0-1_amd64.deb", 10, None))
        self.assertTrue(_wait(lambda: dialog.message.text() == updates.CANCELLED))

    def test_no_file_for_this_install_offers_the_download_page(self):
        c = UpdateController(self.settings, check=self.fake_check, download=self.fake_download,
                             kind=lambda: None, folder=self.work / "updates")
        self.addCleanup(c.deleteLater)
        c.show_result(_newer())
        c.dialog.update_button.click()
        self.assertTrue(_wait(lambda: "source code" in c.dialog.message.text()))
        self.assertEqual(self.downloads, [])
        self.assertFalse(c.dialog.page_button.isHidden())

    def test_the_page_button_opens_the_built_address_only(self):
        c, dialog = self.show(_newer())
        with mock.patch.object(update_flow.reveal, "open_page") as opened, \
                mock.patch.object(update_flow.updates, "RELEASES_REPO", "o/r"):
            dialog.page_button.click()
        opened.assert_called_once_with("https://github.com/o/r/releases/latest")

    def test_the_ready_version_is_the_downloaded_one_even_if_a_check_finds_another(self):
        gate = threading.Event()
        path = self.work / "haulbay_9.0.0-1_amd64.deb"

        def slow_download(*args, **kwargs):
            gate.wait(5)
            return updates.Download(True, "Haulbay 9.0.0 is downloaded and checked.", path)

        c = UpdateController(self.settings, check=self.fake_check, download=slow_download,
                             kind=lambda: "deb", folder=self.work / "updates")
        self.addCleanup(c.deleteLater)
        c.show_result(_newer("9.0.0"))
        c.dialog.update_button.click()
        self.result = _newer("9.1.0")
        c.check_now(None)
        self.assertTrue(_wait(lambda: c.offer.version == "9.1.0"))
        gate.set()
        self.assertTrue(_wait(lambda: c.ready is not None))
        self.assertEqual(c.ready, ("9.0.0", path))

    def test_cancel_outside_the_automatic_pop_up_or_during_a_download_hides_nothing(self):
        c, dialog = self.show(_newer())
        dialog.cancel_button.click()
        self.assertEqual(self.settings.update_cancelled, "")
        gate = threading.Event()
        c = UpdateController(self.settings, check=self.fake_check,
                             download=lambda *a, **k: (gate.wait(5), self.fake_download())[1],
                             kind=lambda: "deb", folder=self.work / "updates")
        self.addCleanup(c.deleteLater)
        c.show_result(_newer(), automatic=True)
        c.dialog.update_button.click()
        c.dialog.cancel_button.click()          # stops the download, hides nothing
        self.assertTrue(c.cancel_event.is_set())
        gate.set()
        self.assertTrue(_wait(lambda: not c.downloading))
        self.assertEqual(self.settings.update_cancelled, "")

    def test_escape_on_the_automatic_pop_up_counts_as_cancel(self):
        c, dialog = self.show(_newer(), automatic=True)
        dialog.reject()
        self.assertEqual(self.settings.update_cancelled, "9.0.0")

    def test_quit_stops_a_running_download(self):
        c = self.controller()
        QApplication.instance().aboutToQuit.emit()
        self.assertTrue(c.cancel_event.is_set())

    # 24
    def test_whats_new_is_closed_plain_and_not_clickable(self):
        notes = 'Read <a href="https://elsewhere.example">this</a> and [that](https://x.example)'
        c, dialog = self.show(_newer(notes=notes))
        self.assertTrue(dialog.notes.isHidden())
        self.assertIsInstance(dialog.notes, QPlainTextEdit)
        self.assertTrue(dialog.notes.isReadOnly())
        dialog.notes_button.click()
        self.assertFalse(dialog.notes.isHidden())
        self.assertEqual(dialog.notes.toPlainText(), notes)
        _, dialog = self.show(_newer(notes=""))
        self.assertTrue(dialog.notes_button.isHidden())


class AutomaticCheckTest(_Base):
    # 25
    def test_defaults_and_bad_values_load_as_off(self):
        s = cfg.Settings()
        self.assertEqual((s.update_auto, s.update_when, s.update_last, s.update_cancelled),
                         (False, "week", 0.0, ""))
        path = self.work / "s.json"
        path.write_text('{"update_auto": "yes", "update_when": "hourly", "update_last": "x"}')
        s = cfg.Settings.load()
        self.assertEqual((s.update_auto, s.update_when, s.update_last), (False, "week", 0.0))
        path.write_text('{"update_last": Infinity}')
        self.assertEqual(cfg.Settings.load().update_last, 0.0)

    # 26
    def test_off_never_checks(self):
        c = self.controller()
        c.start_auto()
        c.auto_tick(first=True)
        c.auto_tick(first=False)
        self.assertEqual(self.checks, [])

    # 27
    def test_start_checks_once_30_seconds_after_start(self):
        self.settings.update_auto, self.settings.update_when = True, "start"
        c = self.controller()
        c.start_auto()
        self.assertTrue(c.start_timer.isActive())
        self.assertTrue(c.start_timer.isSingleShot())
        self.assertEqual(c.start_timer.interval(), 30_000)
        c.start_timer.timeout.emit()
        c.week_timer.timeout.emit()
        self.assertTrue(_wait(lambda: not c.checking))
        self.assertEqual(self.checks, ["start-up"])
        timer = c.start_timer
        c.start_auto()
        self.assertIs(c.start_timer, timer, "a second call arms nothing new")

    # 28
    def test_week_checks_only_after_seven_days_and_the_button_never_moves_it(self):
        self.settings.update_auto = True
        c = self.controller()
        self.assertIsNone(c.week_timer)
        c.start_auto()
        self.assertEqual(c.week_timer.interval(), 6 * 3600 * 1000)
        now = 1_000_000_000.0
        c.now = lambda: now
        self.settings.update_last = now - 6 * 86400
        c.start_timer.timeout.emit()
        self.assertEqual(self.checks, [])
        self.settings.update_last = now - 7 * 86400 - 1
        c.week_timer.timeout.emit()
        self.assertTrue(_wait(lambda: not c.checking))
        self.assertEqual(self.checks, ["weekly"])
        self.assertEqual(self.settings.update_last, now)
        self.assertEqual(cfg.Settings.load().update_last, now, "written to the settings file")
        self.result = _outcome(updates.NEWEST)
        c.now = lambda: now + 999
        c.check_now(None)
        self.assertTrue(_wait(lambda: not c.checking))
        self.assertEqual(self.settings.update_last, now, "the button never moves it")

    # 29
    def test_an_automatic_newer_shows_the_same_window_and_cancel_hides_that_version(self):
        self.settings.update_auto, self.settings.update_when = True, "start"
        c = self.controller()
        c.auto_tick(first=True)
        self.assertTrue(_wait(lambda: self.shown(c) is not None))
        self.assertEqual(c.dialog.windowTitle(), "A new update is available")
        self.assertFalse(c.dialog.update_button.isHidden())
        self.assertEqual(self.downloads, [], "nothing downloads until Update")
        c.dialog.cancel_button.click()
        self.assertEqual(self.settings.update_cancelled, "9.0.0")
        c.dialog = None
        c.auto_tick(first=True)
        self.assertTrue(_wait(lambda: not c.checking))
        self.assertIsNone(self.shown(c), "the automatic check does not show it again")
        c.check_now(None)
        self.assertTrue(_wait(lambda: self.shown(c) is not None), "the button still does")

    def test_automatic_newest_or_failure_shows_nothing(self):
        self.settings.update_auto, self.settings.update_when = True, "start"
        for outcome in (updates.NEWEST, updates.NO_CONNECTION, updates.BAD_ANSWER):
            self.result = _outcome(outcome)
            c = self.controller()
            c.auto_tick(first=True)
            self.assertTrue(_wait(lambda: not c.checking))
            self.assertIsNone(self.shown(c), outcome)

    # 31
    def test_the_check_is_started_only_by_the_controller(self):
        callers = [p.relative_to(ROOT).as_posix() for p in (ROOT / "app").rglob("*.py")
                   if re.search(r"\bupdates\.check\b", p.read_text(encoding="utf-8"))]
        self.assertEqual(callers, ["app/ui/update_flow.py"])
        flow = (ROOT / "app" / "ui" / "update_flow.py").read_text(encoding="utf-8")
        self.assertEqual(sorted(set(re.findall(r'why="([\w-]+)"', flow))), ["start-up", "weekly"])
        main = (ROOT / "app" / "main.py").read_text(encoding="utf-8")
        headless = main.split("if args.no_ui:")[1].split("from PySide6")[0]
        self.assertNotIn("update", headless, "no automatic check with --no-ui")


if __name__ == "__main__":
    unittest.main()
