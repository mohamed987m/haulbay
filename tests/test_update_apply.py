"""A downloaded and checked update in the real main window:
the bar that cannot be closed, the tray item
and About; the file checked again at start and right before installing; the
restart that waits for a save, asks about downloads, and installs. Only the
system install itself (pkexec & co.), the relaunch and Qt's quit are faked;
the update is a real signed one made with a throw-away key."""

import hashlib
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox, QToolButton  # noqa: E402

from app import __version__  # noqa: E402
from app.context import App  # noqa: E402
from app.core import states  # noqa: E402
from app.hls.capture import Capture  # noqa: E402
from app.ipc.server import ExtensionServer  # noqa: E402
from app.platform import update_install  # noqa: E402
from app.support import updates  # noqa: E402
from app.ui import update_apply  # noqa: E402
from app.ui.main_window import MainWindow  # noqa: E402
from helpers import sandbox_paths, sandboxed_xdg  # noqa: E402

NEW = "9.0.0"
NAME = f"haulbay_{NEW}-1_amd64.deb"


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


def _wait(condition, seconds=5.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        QApplication.processEvents()
        if condition():
            return True
        time.sleep(0.01)
    return False


class ApplyTest(unittest.TestCase):
    def setUp(self):
        self.qt = QApplication.instance() or QApplication([])
        self.work = Path(tempfile.mkdtemp(prefix="hb-apply-"))
        self.addCleanup(shutil.rmtree, self.work, True)
        sandbox_paths(self, cache=self.work, db=self.work / "t.db",
                      settings=self.work / "s.json", state=self.work / "state")
        self.folder = self.work / "updates"
        key = Ed25519PrivateKey.generate()
        self.key = key
        public = key.public_key().public_bytes(serialization.Encoding.Raw,
                                               serialization.PublicFormat.Raw).hex()
        for target, value in ((updates, ("RELEASE_KEYS", (public,))),):
            patcher = mock.patch.object(target, *value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.quits, self.installs, self.relaunched = [], [], []
        for name, patch in (
                ("app.ui.main_window.QApplication.quit", lambda: self.quits.append(1)),
                ("app.platform.update_install.relaunch", lambda: self.relaunched.append(1) or True)):
            patcher = mock.patch(name, side_effect=patch)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.outcome = update_install.Outcome(True)
        self.hold = None            # a threading.Event the install waits for

        def install(kind, path, running, digest):
            if self.hold is not None:
                self.hold.wait(10)
            self.installs.append((kind, Path(path).name))
            return self.outcome
        patcher = mock.patch.object(update_install, "install_package", side_effect=install)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.app = App()
        self.app.settings.close_to_tray = False
        from app.ui.report_dialog import join_report_workers
        self.addCleanup(join_report_workers, 5000)     # Qt must never see a running worker go

    def make_ready(self, version=NEW, name=NAME, data=b"package"):
        self.folder.mkdir(exist_ok=True)
        (self.folder / name).write_bytes(data)
        sums = (f"haulbay-release {version}\n"
                f"{hashlib.sha256(data).hexdigest()}  {name}\n").encode()
        (self.folder / "SHA256SUMS").write_bytes(sums)
        (self.folder / "SHA256SUMS.sig").write_bytes(self.key.sign(sums))

    def window(self, kind="deb"):
        server = ExtensionServer(self.app, path=self.work / "s.sock")
        server.start()
        self.addCleanup(server.stop)
        with mock.patch("app.platform.install_kind.kind", return_value=kind):
            window = MainWindow(self.app, server)
        window.updates.kind = lambda: kind
        window.RECHECK_MS = 30
        self.addCleanup(window.deleteLater)
        return window

    def ready_window(self, kind="deb"):
        self.make_ready()
        window = self.window(kind)
        self.assertTrue(_wait(lambda: window.updates.ready is not None))
        return window

    def job(self, state, job_id=900):
        job = self.app.create_job(
            stream_url="http://127.0.0.1:1/v.m3u8",
            capture=Capture(headers={"Referer": "https://page.test/x"},
                            user_agent="FF", origin_host="127.0.0.1"),
            mode="full", start=None, end=None, exact=False, quality="720p",
            title="Busy", filename_base=f"busy{job_id}", out_dir=str(self.work),
            page_url="https://page.test/x", is_master=False)
        job.id, job.state = job_id, state
        stop = threading.Event()
        runner = threading.Thread(target=stop.wait, daemon=True)
        runner.start()
        self.addCleanup(stop.set)
        self.app.engine.register(job, runner)
        return job, stop

    # 48
    def test_a_ready_update_shows_the_bar_the_tray_item_and_about(self):
        window = self.ready_window()
        self.assertFalse(window.update_bar.isHidden())
        self.assertEqual(window.update_label.text(), f"Haulbay {NEW} is ready to install.")
        self.assertEqual(window.update_bar_button.text(), "Restart to apply the update")
        self.assertEqual(window.update_bar.findChildren(QToolButton), [], "no close button")
        self.assertTrue(window.update_tray_action.isVisible())
        self.assertEqual(window.update_tray_action.text(), f"Restart to apply the update ({NEW})")
        from app.ui.settings import SettingsDialog
        about = SettingsDialog(self.app, window)
        self.addCleanup(about.deleteLater)
        self.assertFalse(about.apply_button.isHidden())
        self.assertEqual(self.installs, [], "nothing is installed by being ready")

    def test_nothing_ready_shows_nothing(self):
        window = self.window()
        self.assertTrue(_wait(lambda: True))
        self.assertTrue(window.update_bar.isHidden())
        self.assertFalse(window.update_tray_action.isVisible())

    # 49
    def test_a_changed_or_foreign_file_is_deleted_at_start_and_the_bar_goes(self):
        self.make_ready(data=b"package")
        (self.folder / NAME).write_bytes(b"changed on disk")
        window = self.window()
        self.assertTrue(_wait(lambda: not any(self.folder.iterdir())))
        self.assertIsNone(window.updates.ready)
        self.assertTrue(window.update_bar.isHidden())

    def test_another_install_kinds_file_is_not_ready(self):
        self.make_ready(name=f"haulbay-{NEW}-1.x86_64.rpm")
        window = self.window("deb")
        self.assertTrue(_wait(lambda: not any(self.folder.iterdir())))
        self.assertIsNone(window.updates.ready)

    # 50
    def test_a_save_is_waited_for_and_never_stopped(self):
        window = self.ready_window()
        job, stop = self.job(states.MERGING)
        window.apply_update()
        self.assertTrue(_wait(lambda: window.update_wait_box is not None))
        box = window.update_wait_box
        self.assertEqual(box.text(), "Haulbay restarts to update when the save in progress "
                                     "is finished.")
        self.assertEqual([b.text() for b in box.buttons()], ["Cancel"], "no 'anyway'")
        self.assertEqual(self.installs, [])
        self.assertEqual(self.app.engine.job(900).state, states.MERGING, "the save goes on")
        stop.set()
        self.assertTrue(_wait(lambda: self.installs, 5))
        self.assertEqual(self.installs, [("deb", NAME)])
        self.assertTrue(_wait(lambda: self.quits))
        self.assertEqual(self.relaunched, [1])

    def test_cancel_while_waiting_changes_nothing(self):
        window = self.ready_window()
        _job, stop = self.job(states.MERGING)
        window.apply_update()
        window.cancel_apply()
        stop.set()
        time.sleep(0.1)
        self.assertTrue(_wait(lambda: True, 0.2))
        self.assertEqual(self.installs, [])
        self.assertFalse(window.update_bar.isHidden(), "the bar stays")
        self.assertTrue(window.update_bar_button.isEnabled())

    # 51
    def test_the_downloads_question(self):
        box, choices = update_apply.downloads_question(2)
        self.assertIn("2 downloads are running.", box.text())
        self.assertIn("Re-detect in browser", box.text())
        self.assertEqual(sorted(b.text() for b in choices),
                         ["Not now", "Restart now", "Restart when downloads finish"])
        self.assertEqual(choices[box.defaultButton()], update_apply.WAIT)
        box, _ = update_apply.downloads_question(1)
        self.assertIn("1 download is running.", box.text())

    def test_the_downloads_question_names_the_buttons_seen_after_the_restart(self):
        # a hand test: after the restart the row offers
        # Continue (Resume is for this run only) and an expired link Re-detect
        from app.ui import view_model as vm
        for running in (1, 2):
            text = update_apply.downloads_question(running)[0].text()
            self.assertIn(vm.LABELS[vm.CONTINUE], text)
            self.assertIn(vm.LABELS[vm.REDETECT], text)
            self.assertNotIn("Resume", text)
            self.assertNotIn("Retry", text)
        self.assertNotIn("them", update_apply.downloads_question(1)[0].text())

    def test_restart_when_downloads_finish_waits_for_them(self):
        window = self.ready_window()
        _job, stop = self.job(states.DOWNLOADING)
        with mock.patch.object(update_apply.UpdateApplyMixin, "_ask_downloads",
                               return_value=update_apply.WAIT), \
                mock.patch.object(self.app.engine, "pause", wraps=self.app.engine.pause) as pause:
            window.apply_update()
            self.assertTrue(_wait(lambda: True, 0.2))
            self.assertEqual(self.installs, [])
            pause.assert_not_called()
            stop.set()
            self.assertTrue(_wait(lambda: self.installs, 5))

    def test_restart_now_pauses_the_downloads(self):
        window = self.ready_window()
        self.job(states.DOWNLOADING)
        with mock.patch.object(update_apply.UpdateApplyMixin, "_ask_downloads",
                               return_value=update_apply.NOW), \
                mock.patch.object(self.app.engine, "pause", return_value=True) as pause:
            window.apply_update()
        pause.assert_called_once_with(900)
        self.assertTrue(_wait(lambda: self.installs))

    def test_not_now_changes_nothing(self):
        window = self.ready_window()
        self.job(states.DOWNLOADING)
        with mock.patch.object(update_apply.UpdateApplyMixin, "_ask_downloads",
                               return_value=update_apply.NOT_NOW), \
                mock.patch.object(self.app.engine, "pause") as pause:
            window.apply_update()
        pause.assert_not_called()
        self.assertTrue(_wait(lambda: True, 0.2))
        self.assertEqual(self.installs, [])
        self.assertFalse(window.update_bar.isHidden())

    # 52 (the window side): a failure keeps everything and names the paused downloads
    def test_a_failed_install_keeps_this_version_and_names_the_paused_downloads(self):
        window = self.ready_window()
        self.job(states.DOWNLOADING)
        self.outcome = update_install.Outcome(False, update_install.CANCELLED)
        with mock.patch.object(update_apply.UpdateApplyMixin, "_ask_downloads",
                               return_value=update_apply.NOW), \
                mock.patch.object(self.app.engine, "pause", return_value=True):
            window.apply_update()
        self.assertTrue(_wait(lambda: getattr(window, "update_failure_box", None) is not None))
        text = window.update_failure_box.text()
        self.assertIn("it was cancelled. Nothing changed.", text)
        self.assertIn("press Resume to continue them", text)
        self.assertEqual(self.quits, [])
        self.assertFalse(window.update_bar.isHidden())
        self.assertTrue(window.update_bar_button.isEnabled())
        self.assertFalse(update_install.pending_path().exists(), "no note: nothing started")
        self.assertTrue((self.folder / NAME).exists(), "the ready file is kept for a retry")

    def test_a_file_changed_before_install_is_deleted_and_never_installed(self):
        window = self.ready_window()
        (self.folder / NAME).write_bytes(b"swapped")
        window.apply_update()
        self.assertTrue(_wait(lambda: getattr(window, "update_failure_box", None) is not None))
        self.assertEqual(self.installs, [])
        self.assertEqual(window.update_failure_box.text(), updates.NOT_GENUINE)
        self.assertTrue(window.update_bar_button.isEnabled())
        self.assertTrue(window.update_bar.isHidden())
        self.assertFalse(any(self.folder.iterdir()))

    # 53 + 56
    def test_success_quits_and_starts_the_new_copy_with_a_note(self):
        window = self.ready_window()
        window.apply_update()
        self.assertTrue(_wait(lambda: self.quits))
        self.assertEqual(self.relaunched, [1])
        self.assertEqual(update_install.take_pending(), NEW)

    def test_the_setup_starts_the_new_copy_itself(self):
        self.make_ready(name=f"Haulbay-{NEW}-setup.exe")
        with mock.patch.object(update_install, "start_setup",
                               return_value=update_install.Outcome(True)) as setup:
            window = self.window("setup")
            self.assertTrue(_wait(lambda: window.updates.ready is not None))
            window.apply_update()
            self.assertTrue(_wait(lambda: self.quits))
        setup.assert_called_once()
        self.assertEqual(self.relaunched, [])
        self.assertEqual(update_install.take_pending(), NEW, "the next start says 'updated'")
        self.assertNotEqual(setup.call_args.args[1], self.folder, "never the checked folder")

    def test_the_next_start_says_updated_once_and_empties_the_folder(self):
        update_install.write_pending(__version__)
        self.make_ready()
        window = self.window()
        self.assertIn(f"Haulbay was updated to {__version__}.", window.status_label.text())
        self.assertFalse(any(self.folder.iterdir()))
        self.assertIsNone(update_install.take_pending())

    def test_an_update_that_did_not_finish_says_so(self):
        update_install.write_pending(NEW)
        window = self.window()
        self.assertIn(f"The update to {NEW} did not finish. Haulbay {__version__} is still "
                      "installed.", window.status_label.text())

    # review: a save that begins during the password window is never stopped
    def test_a_save_begun_during_the_install_is_waited_for_before_the_quit(self):
        window = self.ready_window()
        self.hold = threading.Event()
        window.apply_update()
        _job, stop = self.job(states.MERGING)      # a download finished meanwhile
        self.hold.set()
        self.assertTrue(_wait(lambda: self.installs))
        self.assertTrue(_wait(lambda: window.update_wait_box is not None))
        self.assertIn("Haulbay was updated", window.update_wait_box.text())
        self.assertTrue(_wait(lambda: True, 0.2))
        self.assertEqual(self.quits, [], "the save goes on")
        self.assertEqual(self.app.engine.job(900).state, states.MERGING)
        stop.set()
        self.assertTrue(_wait(lambda: self.quits, 5))
        self.assertEqual(self.relaunched, [1])

    def test_quit_while_installing_waits_for_the_update(self):
        window = self.ready_window()
        self.hold = threading.Event()
        self.addCleanup(self.hold.set)
        window.apply_update()
        quit_action = [a for a in window.tray.contextMenu().actions() if a.text() == "Quit"][0]
        quit_action.trigger()
        self.assertEqual(self.quits, [])
        self.assertIn(update_apply.QUIT_WAITS, window.status_label.text())
        self.hold.set()
        self.assertTrue(_wait(lambda: self.quits))

    def test_cancel_after_restart_now_resumes_the_paused_downloads(self):
        window = self.ready_window()
        job, _stop = self.job(states.DOWNLOADING)
        self.job(states.MERGING, job_id=901)            # keeps the restart waiting

        def paused(job_id):
            job.state = states.PAUSED
            return True
        with mock.patch.object(update_apply.UpdateApplyMixin, "_ask_downloads",
                               return_value=update_apply.NOW), \
                mock.patch.object(self.app.engine, "pause", side_effect=paused), \
                mock.patch.object(self.app.engine, "resume", return_value=True) as resume:
            window.apply_update()
            self.assertIsNotNone(window.update_wait_box)
            window.cancel_apply()
        resume.assert_called_once_with(900)
        self.assertEqual(self.installs, [])

    def test_a_second_press_during_the_question_asks_nothing_more(self):
        window = self.ready_window()
        self.job(states.DOWNLOADING)
        asked = []

        def ask(_self, running):
            asked.append(running)
            window.apply_update()       # the tray item pressed while the question is open
            return update_apply.NOT_NOW
        with mock.patch.object(update_apply.UpdateApplyMixin, "_ask_downloads", ask):
            window.apply_update()
        self.assertEqual(asked, [1])
        self.assertTrue(window.update_bar_button.isEnabled())

    def test_a_new_copy_that_cannot_start_is_said_before_the_quit(self):
        window = self.ready_window()
        said = []
        with mock.patch.object(update_install, "relaunch", return_value=False), \
                mock.patch.object(update_apply.QMessageBox, "information",
                                  side_effect=lambda *a: said.append(a[2])):
            window.apply_update()
            self.assertTrue(_wait(lambda: self.quits))
        self.assertEqual(said, [update_apply.NOT_STARTED])

    def test_no_download_replaces_the_file_while_it_is_applied(self):
        window = self.ready_window()
        self.hold = threading.Event()
        self.addCleanup(self.hold.set)
        window.apply_update()
        window.updates.offer = updates.Check(updates.NEWER, "", NEW, "", {})
        self.assertFalse(window.updates.start_download())
        self.hold.set()
        self.assertTrue(_wait(lambda: self.quits))

    def test_no_apply_while_a_new_download_runs(self):
        window = self.ready_window()
        window.updates.downloading = True
        window.updates.changed.emit()
        self.assertFalse(window.update_bar_button.isEnabled())
        window.apply_update()
        self.assertTrue(_wait(lambda: True, 0.2))
        self.assertEqual(self.installs, [])
        window.updates.downloading = False

    def test_quit_is_asked_normally_once_installed(self):
        window = self.ready_window()
        self.hold = threading.Event()
        window.apply_update()
        _job, stop = self.job(states.MERGING, job_id=902)     # began during the install
        self.hold.set()
        self.assertTrue(_wait(lambda: window.update_wait_box is not None))
        asked = []
        with mock.patch.object(QMessageBox, "exec", lambda box: asked.append(box.text())):
            [a for a in window.tray.contextMenu().actions() if a.text() == "Quit"][0].trigger()
        self.assertEqual(asked, ["1 download is still being saved."])
        stop.set()
        self.assertTrue(_wait(lambda: self.quits, 5))

    def test_a_failed_archive_install_leaves_the_ready_file_checkable(self):
        name = f"haulbay-{NEW}-linux-x86_64.tar.gz"
        self.make_ready(name=name)

        def fail(path, folder, running):
            Path(folder, "unpacked").mkdir(exist_ok=True)
            Path(folder, "setup.log").write_text("x", encoding="utf-8")
            return update_install.Outcome(False, "failed", page=True)
        with mock.patch.object(update_install, "install_archive", side_effect=fail):
            for _ in range(2):
                outcome = update_apply.install_ready(self.folder, "archive")
                self.assertEqual(outcome.message, "failed")
        self.assertIsNotNone(update_apply.ready_file(self.folder, "archive"))

    def test_nothing_starts_during_a_quit(self):
        window = self.ready_window()
        with mock.patch.object(type(self.app.engine), "closing", new_callable=mock.PropertyMock,
                               return_value=True):
            window.apply_update()
        self.assertTrue(_wait(lambda: True, 0.2))
        self.assertEqual(self.installs, [])


if __name__ == "__main__":
    unittest.main()
