"""The "Send a report" window: built as the real
window class offscreen, in a sandboxed home. Opening it sends nothing; Send
is the only way out, and it sends the preview's exact text; Save writes a
private file; the two entry points open it."""

from __future__ import annotations

import os
import stat
import sys
import time
import unittest
from pathlib import Path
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


from PySide6.QtWidgets import QApplication  # noqa: E402

from app import logging_setup  # noqa: E402
from app.store.settings import Settings  # noqa: E402
from app.support import upload  # noqa: E402
from app.ui import report_dialog  # noqa: E402

URL = "https://report.example.com/report"
GATHERED = {
    "log_text": "2026-12-05 10:00:00,000 INFO app.core.engine: job 7 started\n",
    "checks": "Haulbay self-check\n\nffmpeg   OK   fine\n",
    "versions": {"app": "0.8.0", "platform": "linux", "frozen": False, "os": "TestOS",
                 "python": "3.12", "pyside6": "6.8", "ffmpeg": "6.1"},
    "size_records": "",
}


def wait_for(condition, seconds=5.0):
    qt = QApplication.instance()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        qt.processEvents()
        if condition():
            return True
        time.sleep(0.01)
    return False


class ReportDialogTest(unittest.TestCase):
    def setUp(self):
        QApplication.instance() or QApplication([])
        self.sent = []

    def fake_send(self, text, url=None):
        self.sent.append((text, url))
        return upload.Result(True, id="r_123")

    def make(self, kind="problem", url=URL, send=None, collect=None):
        dialog = report_dialog.ReportDialog(
            Settings(), kind=kind, report_url=url,
            collect=collect or (lambda settings: dict(GATHERED)),
            send=send or self.fake_send)
        self.addCleanup(dialog.deleteLater)
        self.assertTrue(wait_for(lambda: dialog.ready), "the report was never prepared")
        return dialog

    def test_opening_sends_nothing(self):
        dialog = self.make()
        self.assertTrue(dialog.preview.toPlainText().startswith("Haulbay report v1\n"))
        self.assertEqual(self.sent, [])

    def test_send_passes_exactly_the_preview(self):
        dialog = self.make()
        dialog.description.setPlainText("The download stopped at 40 %.")
        dialog.send_button.click()
        self.assertTrue(wait_for(lambda: self.sent))
        text, url = self.sent[0]
        self.assertEqual(text, dialog.preview.toPlainText())
        self.assertIn("The download stopped at 40 %.", text)
        self.assertEqual(url, URL)

    def test_success_shows_the_id_with_copy(self):
        dialog = self.make()
        dialog.send_button.click()
        self.assertTrue(wait_for(lambda: "r_123" in dialog.status.text()))
        self.assertTrue(dialog.copy_button.isVisibleTo(dialog))
        dialog.copy_button.click()
        self.assertEqual(QApplication.clipboard().text(), "r_123")
        self.assertFalse(dialog.send_button.isEnabled())   # one report, one send

    def test_a_failure_shows_the_plain_message_and_keeps_save(self):
        dialog = self.make(send=lambda text, url=None: upload.Result(False, message=upload.DAY_LIMIT))
        dialog.send_button.click()
        self.assertTrue(wait_for(lambda: upload.DAY_LIMIT in dialog.status.text()))
        self.assertTrue(dialog.save_button.isEnabled())

    def test_nothing_but_send_reaches_the_uploader(self):
        dialog = self.make()
        dialog.help_choice.setChecked(True)
        dialog.problem_choice.setChecked(True)
        dialog.description.setPlainText("words")
        with mock.patch.object(report_dialog.reveal, "show_in_folder"):
            dialog.save_button.click()
        wait_for(lambda: False, 0.5)
        self.assertEqual(self.sent, [])

    def test_save_writes_a_private_file_and_shows_it(self):
        dialog = self.make()
        with mock.patch.object(report_dialog.reveal, "show_in_folder") as show:
            dialog.save_button.click()
        show.assert_called_once()
        path = Path(show.call_args[0][0])
        self.assertEqual(path.parent, logging_setup.logs_dir())
        self.assertTrue(path.name.startswith("report-") and path.suffix == ".txt")
        self.assertEqual(path.read_text(encoding="utf-8"), dialog.preview.toPlainText())
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_the_description_is_cleaned_in_the_preview(self):
        dialog = self.make()
        dialog.description.setPlainText("see https://cdn.example.com/x?token=abc and a@example.org")
        dialog.rebuild_now()
        text = dialog.preview.toPlainText()
        self.assertNotIn("example", text)
        self.assertNotIn("token", text)
        self.assertIn("(a site address)", text)

    def test_without_an_address_send_is_off_and_says_why(self):
        dialog = self.make(url="")
        self.assertFalse(dialog.send_button.isEnabled())
        self.assertIn(upload.NOT_SET_UP, dialog.status.text())
        self.assertTrue(dialog.save_button.isEnabled())

    def test_by_default_it_sends_to_the_shipped_address(self):
        dialog = report_dialog.ReportDialog(       # fake send: nothing leaves the machine
            Settings(), collect=lambda settings: dict(GATHERED), send=self.fake_send)
        self.addCleanup(dialog.deleteLater)
        self.assertTrue(wait_for(lambda: dialog.ready))
        dialog.send_button.click()
        self.assertTrue(wait_for(lambda: self.sent))
        self.assertEqual(self.sent[0][1], upload.REPORT_URL)

    def test_helping_shows_an_optional_feedback_box_and_thanks(self):
        # "make it optional to write in and say some
        # thing like give us your feedback"
        dialog = self.make(kind="help")
        self.assertTrue(dialog.description.isVisibleTo(dialog))
        self.assertIn("feedback", dialog.description.placeholderText().lower())
        self.assertIn("optional", dialog.description.placeholderText().lower())
        self.assertTrue(dialog.thanks.isVisibleTo(dialog))
        self.assertIn("Kind: help", dialog.preview.toPlainText())
        self.assertNotIn("Feedback", dialog.preview.toPlainText())
        dialog.description.setPlainText("A dark theme would be nice.")
        dialog.rebuild_now()
        self.assertIn("--- Feedback ---", dialog.preview.toPlainText())
        self.assertIn("A dark theme would be nice.", dialog.preview.toPlainText())
        dialog.problem_choice.setChecked(True)
        self.assertTrue(dialog.description.isVisibleTo(dialog))
        self.assertIn("What happened", dialog.description.placeholderText())
        self.assertFalse(dialog.thanks.isVisibleTo(dialog))
        self.assertIn("Kind: problem", dialog.preview.toPlainText())
        self.assertIn("--- What happened ---", dialog.preview.toPlainText())

    def test_the_hint_on_screen_changes_with_the_choice(self):
        # the hint's words changed, but the box
        # was not redrawn, so the old hint stayed on screen
        dialog = self.make()
        dialog.show()
        self.assertTrue(wait_for(dialog.isVisible))
        view = dialog.description.viewport()
        corner = view.mapTo(dialog, view.rect().topLeft())

        def on_screen():
            wait_for(lambda: False, 0.2)
            return QApplication.primaryScreen().grabWindow(
                dialog.winId(), corner.x(), corner.y(), view.width(), view.height()).toImage()

        before = on_screen()
        self.assertFalse(before.isNull(), "this screen cannot be read back")
        dialog.help_choice.setChecked(True)
        shown = on_screen()
        view.repaint()      # what the box looks like when fully redrawn
        self.assertEqual(shown, on_screen(), "the old hint is still on screen")
        self.assertNotEqual(before, shown, "the hint did not change")

    def test_the_consent_text_is_shown(self):
        dialog = self.make()
        self.assertIn("Nothing is sent until you press Send", dialog.consent.text())
        self.assertIn("30 days", dialog.consent.text())

    def test_a_failed_preparation_is_plain_and_allows_no_send(self):
        def broken(settings):
            raise OSError("disk gone")
        dialog = report_dialog.ReportDialog(Settings(), report_url=URL, collect=broken,
                                            send=self.fake_send)
        self.addCleanup(dialog.deleteLater)
        self.assertTrue(wait_for(lambda: dialog.status.text() != ""))
        self.assertFalse(dialog.send_button.isEnabled())
        self.assertFalse(dialog.save_button.isEnabled())
        self.assertNotIn("OSError", dialog.status.text())


class ReviewFindingsTest(unittest.TestCase):
    """Quit while a worker runs, the preview
    changing during a send, a second window from the tray."""

    def setUp(self):
        QApplication.instance() or QApplication([])

    def test_quit_joins_a_running_worker(self):
        import threading
        release = threading.Event()

        def slow(settings):
            release.wait(5)
            return dict(GATHERED)
        dialog = report_dialog.ReportDialog(Settings(), report_url=URL, collect=slow,
                                            send=lambda t, url=None: upload.Result(True, id="x"))
        self.addCleanup(dialog.deleteLater)
        self.assertTrue(report_dialog.running_workers())
        threading.Timer(0.2, release.set).start()
        report_dialog.join_report_workers(5000)
        self.assertFalse(any(w.isRunning() for w in report_dialog.running_workers()))

    def test_the_preview_and_save_stay_what_was_sent(self):
        import threading
        release, sent = threading.Event(), []

        def slow_send(text, url=None):
            sent.append(text)
            release.wait(5)
            return upload.Result(True, id="r_9")
        dialog = report_dialog.ReportDialog(Settings(), report_url=URL,
                                            collect=lambda s: dict(GATHERED), send=slow_send)
        self.addCleanup(dialog.deleteLater)
        self.assertTrue(wait_for(lambda: dialog.ready))
        dialog.description.setPlainText("first words")
        dialog.send_button.click()
        self.assertTrue(wait_for(lambda: sent))
        self.assertFalse(dialog.help_choice.isEnabled())
        self.assertFalse(dialog.description.isEnabled())
        dialog.help_choice.setChecked(True)          # forced anyway: nothing may change
        dialog.description.setPlainText("other words")
        dialog.rebuild_now()
        release.set()
        self.assertTrue(wait_for(lambda: "r_9" in dialog.status.text()))
        self.assertEqual(dialog.preview.toPlainText(), sent[0])
        with mock.patch.object(report_dialog.reveal, "show_in_folder") as show:
            dialog.save_button.click()
        self.assertEqual(Path(show.call_args[0][0]).read_text(encoding="utf-8"), sent[0])


class GatherTest(unittest.TestCase):
    def test_gather_reads_the_log_and_the_self_check(self):
        from app.support import gather
        path = logging_setup.log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("2026-12-05 10:00:00,000 INFO app.core.engine: job 9 done\n",
                        encoding="utf-8")
        got = gather.gather(Settings())
        self.assertIn("job 9 done", got["log_text"])
        self.assertIn("Haulbay self-check", got["checks"])
        self.assertEqual(got["versions"]["app"], __import__("app").__version__)
        self.assertIn(got["versions"]["platform"], ("linux", "windows", "other"))


class EntryPointsTest(unittest.TestCase):
    def setUp(self):
        QApplication.instance() or QApplication([])
        self.patch = mock.patch.object(report_dialog, "gather",
                                       mock.Mock(gather=lambda settings: dict(GATHERED)))
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_settings_support_button_opens_the_window(self):
        from app.context import App
        from app.ui import settings as ui_settings
        dialog = ui_settings.SettingsDialog(App())
        self.addCleanup(dialog.deleteLater)
        self.assertEqual(dialog.report_button.text(), "Send a report…")
        dialog.report_button.click()
        opened = dialog.findChildren(report_dialog.ReportDialog)
        self.assertEqual(len(opened), 1)
        self.assertTrue(wait_for(lambda: opened[0].ready))
        opened[0].reject()

    def test_tray_menu_has_report_a_problem(self):
        import shutil
        import tempfile
        from helpers import sandbox_paths
        from app.context import App
        from app.ipc.server import ExtensionServer
        from app.ui.main_window import MainWindow
        work = tempfile.mkdtemp(prefix="sg-report-tray-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        sandbox_paths(self, cache=work, db=Path(work) / "t.db", settings=Path(work) / "s.json")
        app = App()
        server = ExtensionServer(app, path=Path(work) / "s.sock")
        window = MainWindow(app, server)
        self.addCleanup(window.deleteLater)
        actions = {a.text(): a for a in window.tray.contextMenu().actions()}
        self.assertIn("Report a problem…", actions)
        actions["Report a problem…"].trigger()
        opened = window.findChildren(report_dialog.ReportDialog)
        self.assertEqual(len(opened), 1)
        self.assertTrue(wait_for(lambda: opened[0].ready))
        self.assertTrue(opened[0].problem_choice.isChecked())
        actions["Report a problem…"].trigger()      # a second click raises the same one
        self.assertEqual(len(window.findChildren(report_dialog.ReportDialog)), 1)
        opened[0].reject()


if __name__ == "__main__":
    unittest.main()
