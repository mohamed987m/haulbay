"""The per-user Firefox registration, `--register`,
`--unregister [--purge]`, all in a sandboxed HOME and XDG folders."""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock
from tests.platform_skips import linux_only  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import ADDON_ID  # noqa: E402
from app.platform import autostart, paths, register, start_timer  # noqa: E402
from tests.helpers import sandboxed_xdg  # noqa: E402


def frozen(folder="/opt/haulbay"):
    return (mock.patch.object(sys, "frozen", True, create=True),
            mock.patch.object(sys, "executable", f"{folder}/haulbay"))


class Sandboxed(unittest.TestCase):
    def setUp(self):
        ctx = sandboxed_xdg()
        self.tmp, _env = ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        self.manifest = Path(self.tmp, "home", ".mozilla", "native-messaging-hosts",
                             "haulbay.json")


class RegisterTest(Sandboxed):
    @linux_only("the per-user Firefox manifest path; Windows: tests/test_win_register.py")
    def test_the_user_manifest_lives_where_firefox_and_the_doctor_look(self):
        from app import doctor
        self.assertEqual(register.user_manifest_path(), self.manifest)
        self.assertEqual(doctor.manifest_candidates()[0], self.manifest)

    @linux_only("the per-user Firefox manifest file; Windows: tests/test_win_register.py")
    def test_frozen_register_writes_the_absolute_host_path_once(self):
        a, b = frozen()
        with a, b:
            self.assertEqual(register.register(), self.manifest)
            first = self.manifest.read_text()
            self.assertEqual(register.register(), self.manifest)
        data = json.loads(first)
        self.assertEqual(data["path"], "/opt/haulbay/haulbay-host")
        self.assertEqual((data["name"], data["type"], data["allowed_extensions"]),
                         ("haulbay", "stdio", [ADDON_ID]))
        self.assertEqual(self.manifest.read_text(), first, "idempotent")
        self.assertEqual(self.manifest.stat().st_mode & 0o777, 0o644)

    @linux_only("the install.sh wrapper; Windows: tests/test_win_register.py")
    def test_from_source_register_needs_the_install_sh_wrapper(self):
        with mock.patch.object(register.spawn, "program_dir", return_value=Path(self.tmp)):
            self.assertIsNone(register.register(), "no wrapper: nothing written")
            self.assertFalse(self.manifest.exists())
            Path(self.tmp, "run-haulbay.sh").write_text("#!/bin/sh\n")
            register.register()
        self.assertEqual(json.loads(self.manifest.read_text())["path"],
                         str(Path(self.tmp, "run-haulbay.sh")))

    @linux_only("the per-user Firefox manifest file; Windows: tests/test_win_register.py")
    def test_ensure_rewrites_a_stale_manifest_and_leaves_a_good_one(self):
        a, b = frozen("/opt/old")
        with a, b:
            register.register()
        folder = Path(self.tmp, "opt", "haulbay")
        folder.mkdir(parents=True)
        (folder / "haulbay-host").write_text("#!/bin/sh\n")
        a, b = frozen(str(folder))
        with a, b:
            self.assertTrue(register.ensure(), "stale: points at the old folder")
            self.assertFalse(register.ensure(), "already right: nothing written")
        self.assertEqual(json.loads(self.manifest.read_text())["path"],
                         str(folder / "haulbay-host"))

    def test_ensure_never_writes_from_source(self):
        self.assertFalse(register.ensure())
        self.assertFalse(self.manifest.exists())

    @linux_only("the XDG per-user traces; Windows: tests/test_win_register.py")
    def test_unregister_removes_every_per_user_trace_and_keeps_data(self):
        a, b = frozen()
        with a, b:
            register.register()
            autostart.set_enabled(True)
        paths.ensure_private_dir(paths.config_dir())
        paths.settings_path().write_text("{}")
        with mock.patch.object(start_timer, "apply", return_value=True) as timer:
            register.unregister()
        timer.assert_called_once_with([])
        self.assertFalse(self.manifest.exists())
        self.assertFalse(autostart.entry_path().exists())
        self.assertTrue(paths.settings_path().exists(), "kept without --purge")

    def test_unregister_leaves_someone_elses_manifest(self):
        self.manifest.parent.mkdir(parents=True)
        self.manifest.write_text(json.dumps({"name": "haulbay", "allowed_extensions": ["x@y"]}))
        with mock.patch.object(start_timer, "apply", return_value=True):
            register.unregister()
        self.assertTrue(self.manifest.exists())

    def test_purge_removes_settings_history_and_cache_never_downloads(self):
        downloads = Path(self.tmp, "home", "Downloads")
        downloads.mkdir(parents=True)
        (downloads / "video.mp4").write_text("v")
        for folder in (paths.config_dir(), paths.state_dir(), paths.cache_dir()):
            paths.ensure_private_dir(folder)
            (folder / "x").write_text("x")
        with mock.patch.object(start_timer, "apply", return_value=True):
            register.unregister(purge=True)
        for folder in (paths.config_dir(), paths.state_dir(), paths.cache_dir()):
            self.assertFalse(folder.exists(), folder)
        self.assertTrue((downloads / "video.mp4").exists())

    def test_purge_never_removes_a_folder_not_named_haulbay(self):
        odd = Path(self.tmp, "elsewhere")
        odd.mkdir()
        (odd / "keep").write_text("k")
        with mock.patch.dict(os.environ, {"HAULBAY_STATE_DIR": str(odd)}), \
                mock.patch.object(start_timer, "apply", return_value=True):
            register.unregister(purge=True)
        self.assertTrue((odd / "keep").exists())

    def test_ensure_writes_nothing_when_the_host_program_is_missing(self):
        a, b = frozen(self.tmp)          # no haulbay-host in that folder
        with a, b:
            self.assertFalse(register.ensure())
        self.assertFalse(self.manifest.exists())

    @linux_only("a symlink (needs a privilege on Windows) in the XDG folders")
    def test_purge_never_follows_a_link_named_haulbay(self):
        target = Path(self.tmp, "precious")
        target.mkdir()
        (target / "keep").write_text("k")
        link = Path(self.tmp, "linked", "haulbay")
        link.parent.mkdir()
        link.symlink_to(target)
        with mock.patch.dict(os.environ, {"HAULBAY_STATE_DIR": str(link)}), \
                mock.patch.object(start_timer, "apply", return_value=True):
            register.unregister(purge=True)
        self.assertTrue((target / "keep").exists())

    def test_a_removed_timer_is_reported(self):
        timer = start_timer.unit_dir() / "haulbay-schedule.timer"
        timer.parent.mkdir(parents=True)
        timer.write_text("[Timer]\n")
        with mock.patch.object(start_timer, "apply", return_value=True):
            self.assertIn("the scheduled start", register.unregister())

    @linux_only("the per-user Firefox manifest file; Windows: tests/test_win_register.py")
    def test_a_failed_write_leaves_no_temp_file(self):
        a, b = frozen()
        with a, b, mock.patch.object(register.os, "replace", side_effect=OSError(28, "full")):
            with self.assertRaises(OSError):
                register.register()
        self.assertEqual(list(self.manifest.parent.iterdir()), [])


class DoctorHintTest(Sandboxed):
    @linux_only("the Linux doctor lines (manifest, socket wrapper, Firefox build); Windows: test_doctor.WindowsDoctorTest")
    def test_an_installed_app_is_told_to_run_haulbay_register(self):
        a, b = frozen()
        with a, b:
            check = self.manifest_check()
        self.assertFalse(check.ok)
        self.assertIn("haulbay --register", check.detail)
        self.assertNotIn("install.sh", check.detail)

    @linux_only("the Linux doctor lines (manifest, socket wrapper, Firefox build); Windows: test_doctor.WindowsDoctorTest")
    def test_from_source_the_hint_stays_install_sh(self):
        self.assertIn("./install.sh", self.manifest_check().detail)

    def manifest_check(self):
        from app import doctor
        checks = doctor.run_checks()      # no manifest: no wrapper is run
        return next(c for c in checks if c.name == "Native messaging manifest")


class CommandLineTest(Sandboxed):
    """The flags through the entry point, in a sandboxed HOME."""

    def main(self, *args):
        from app import main as entry
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["haulbay", *args]), \
                contextlib.redirect_stdout(out):
            try:
                rc = entry.main()
            except SystemExit as e:
                rc = e.code
        return rc, out.getvalue()

    def test_register_from_source_without_the_wrapper_says_what_to_do(self):
        with mock.patch.object(register.spawn, "program_dir", return_value=Path(self.tmp)):
            rc, out = self.main("--register")
        self.assertEqual(rc, 1)
        self.assertIn("./install.sh", out)
        self.assertFalse(self.manifest.exists())

    @linux_only("the per-user Firefox manifest path in the message")
    def test_frozen_register_says_where(self):
        a, b = frozen()
        with a, b:
            rc, out = self.main("--register")
        self.assertEqual(rc, 0)
        self.assertIn(str(self.manifest), out)

    def test_unregister_says_downloads_are_kept(self):
        with mock.patch.object(start_timer, "apply", return_value=True):
            rc, out = self.main("--unregister")
        self.assertEqual(rc, 0)
        self.assertIn("downloads", out.lower())

    def test_unregister_refuses_while_another_haulbay_holds_the_lock(self):
        from app import main as entry
        with mock.patch.object(entry, "take_instance_lock", return_value=False), \
                mock.patch.object(register, "unregister") as undo:
            rc, out = self.main("--unregister", "--purge")
        self.assertEqual(rc, 1)
        self.assertIn("Quit it first", out)
        undo.assert_not_called()

    def test_unregister_refuses_a_running_haulbay_that_does_not_answer(self):
        from app import main as entry
        with mock.patch.object(entry, "_ask", return_value="silent"), \
                mock.patch.object(register, "unregister") as undo:
            rc, _out = self.main("--unregister")
        self.assertEqual(rc, 1)
        undo.assert_not_called()

    def test_purge_needs_unregister(self):
        with contextlib.redirect_stderr(io.StringIO()):
            rc, _out = self.main("--purge")
        self.assertEqual(rc, 2)

    def test_the_real_entry_point_accepts_unregister(self):
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
        done = subprocess.run([sys.executable, "-m", "app.main", "--unregister"], cwd=ROOT,
                              env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)



TEST_ID = "abcdefghijklmnopabcdefghijklmnop"     # 32 letters a-p, a test id only
ORIGIN = f"chrome-extension://{TEST_ID}/"


class _ChromiumHelpers:
    """A test Chrome-family id, the config folder and its browser folders."""

    def setUp(self):
        Sandboxed.setUp(self)
        self.config = Path(os.environ.get("XDG_CONFIG_HOME") or Path(self.tmp, "home", ".config"))
        self.ids = mock.patch.object(register, "CHROMIUM_ADDON_IDS", (TEST_ID,))
        self.ids.start()
        self.addCleanup(self.ids.stop)

    def file(self, browser):
        return self.config / browser / "NativeMessagingHosts" / "haulbay.json"

    def installed(self, *browsers):
        for b in browsers:
            (self.config / b).mkdir(parents=True, exist_ok=True)


class ChromiumRegisterTest(_ChromiumHelpers, Sandboxed):
    """The Chrome family's per-user connection files, written
    beside Firefox's by the same register / ensure / unregister."""

    @linux_only("the Chrome family's Linux folders; Windows: tests/test_win_register.py")
    def test_register_writes_each_installed_chrome_family_browser_and_firefox_as_before(self):
        self.installed("google-chrome", "BraveSoftware/Brave-Browser")
        a, b = frozen()
        with a, b:
            register.register()
        for browser in ("google-chrome", "BraveSoftware/Brave-Browser"):
            data = json.loads(self.file(browser).read_text())
            self.assertEqual((data["name"], data["type"], data["path"], data["allowed_origins"]),
                             ("haulbay", "stdio", "/opt/haulbay/haulbay-host", [ORIGIN]))
            self.assertNotIn("allowed_extensions", data)
            self.assertEqual(self.file(browser).stat().st_mode & 0o777, 0o644)
        self.assertFalse(self.file("chromium").exists(), "not installed: nothing written")
        self.assertFalse(self.file("microsoft-edge").parent.exists())
        self.assertEqual(json.loads(self.manifest.read_text())["allowed_extensions"], [ADDON_ID])

    @linux_only("the Chrome family's Linux folders")
    def test_no_id_no_chrome_family_file(self):
        self.installed("google-chrome")
        a, b = frozen()
        with a, b, mock.patch.object(register, "CHROMIUM_ADDON_IDS", ()):
            register.register()
        self.assertFalse(self.file("google-chrome").exists())
        self.assertTrue(self.manifest.exists())

    @linux_only("the Chrome family's Linux folders")
    def test_ensure_writes_a_missing_or_stale_file_and_never_another_add_ons(self):
        self.installed("google-chrome", "vivaldi")
        self.file("vivaldi").parent.mkdir(parents=True)
        other = {"name": "haulbay", "allowed_origins": ["chrome-extension://otheraddon/"]}
        self.file("vivaldi").write_text(json.dumps(other))
        folder = Path(self.tmp, "opt", "haulbay")
        folder.mkdir(parents=True)
        (folder / "haulbay-host").write_text("#!/bin/sh\n")
        a, b = frozen(str(folder))
        with a, b:
            self.assertTrue(register.ensure())
            self.assertFalse(register.ensure(), "already right: nothing written")
            self.file("google-chrome").write_text(json.dumps(dict(
                json.loads(self.file("google-chrome").read_text()), path="/old/haulbay-host")))
            # review: ensure() still means "Firefox's file was written"; Chrome's is fixed quietly
            self.assertFalse(register.ensure(), "Firefox right: False, Chrome's stale file rewritten")
        self.assertEqual(json.loads(self.file("google-chrome").read_text())["path"],
                         str(folder / "haulbay-host"))
        self.assertEqual(json.loads(self.file("vivaldi").read_text()), other, "another add-on's file")

    @linux_only("the Chrome family's Linux folders")
    def test_unregister_removes_ours_and_leaves_another_add_ons(self):
        self.installed("google-chrome", "chromium")
        a, b = frozen()
        with a, b:
            register.register()
        other = {"name": "haulbay", "allowed_origins": ["chrome-extension://otheraddon/"]}
        self.file("chromium").write_text(json.dumps(other))
        with mock.patch.object(start_timer, "apply", return_value=True):
            done = register.unregister()
        self.assertFalse(self.file("google-chrome").exists())
        self.assertTrue(self.file("chromium").exists())
        self.assertIn("the Chrome-family connection", done)


class ChromiumReviewTest(_ChromiumHelpers, Sandboxed):
    """The Chrome family never costs Firefox anything, and a
    file shared with another add-on is never ours to rewrite or remove."""

    @linux_only("the Chrome family's Linux folders")
    def test_a_chrome_family_failure_never_stops_firefox(self):
        self.installed("google-chrome")
        folder = Path(self.tmp, "opt", "haulbay")
        folder.mkdir(parents=True)
        (folder / "haulbay-host").write_text("#!/bin/sh\n")
        boom = mock.patch.object(register, "write_chromium", side_effect=PermissionError(13, "denied"))
        a, b = frozen(str(folder))
        with a, b, boom:
            self.assertEqual(register.register(), self.manifest)
            self.manifest.unlink()
            self.assertTrue(register.ensure())
        self.assertTrue(self.manifest.exists())

    @linux_only("the Chrome family's Linux folders")
    def test_ensure_still_means_the_firefox_file_was_written(self):
        self.installed("google-chrome")
        folder = Path(self.tmp, "opt", "haulbay")
        folder.mkdir(parents=True)
        (folder / "haulbay-host").write_text("#!/bin/sh\n")
        a, b = frozen(str(folder))
        with a, b:
            with mock.patch.object(register, "CHROMIUM_ADDON_IDS", ()):
                self.assertTrue(register.ensure())          # Firefox only
            self.assertFalse(register.ensure(), "Firefox right, only Chrome's file written")
        self.assertTrue(self.file("google-chrome").exists())

    @linux_only("the Chrome family's Linux folders")
    def test_a_shared_or_unreadable_file_is_left_alone(self):
        self.installed("google-chrome", "chromium")
        mixed = {"name": "haulbay", "allowed_origins": [ORIGIN, "chrome-extension://otheraddon/"]}
        self.file("google-chrome").parent.mkdir(parents=True)
        self.file("google-chrome").write_text(json.dumps(mixed))
        self.file("chromium").parent.mkdir(parents=True)
        self.file("chromium").write_text("")
        a, b = frozen()
        with a, b:
            register.register()
        with mock.patch.object(start_timer, "apply", return_value=True):
            register.unregister()
        self.assertEqual(json.loads(self.file("google-chrome").read_text()), mixed)
        self.assertEqual(self.file("chromium").read_text(), "")


class ChromiumDoctorTest(Sandboxed):
    """--doctor says where the Chrome family's files are."""

    @linux_only("the Chrome family's Linux folders")
    def test_doctor_names_the_chrome_family_files(self):
        from app import doctor
        with mock.patch.object(register, "CHROMIUM_ADDON_IDS", ()):
            check = doctor.check_chromium()
        self.assertTrue(check.ok)
        self.assertIn("no Chrome-family add-on id", check.detail)
        config = Path(os.environ["XDG_CONFIG_HOME"])
        (config / "google-chrome").mkdir(parents=True)
        a, b = frozen()
        with a, b, mock.patch.object(register, "CHROMIUM_ADDON_IDS", (TEST_ID,)):
            register.register()
            check = doctor.check_chromium()
        self.assertTrue(check.ok)
        self.assertIn("google-chrome", check.detail)
        with mock.patch.object(register, "CHROMIUM_ADDON_IDS", (TEST_ID,)):
            names = [c.name for c in doctor.run_checks()]
        self.assertIn("Chrome-family connection", names)


if __name__ == "__main__":
    unittest.main()
