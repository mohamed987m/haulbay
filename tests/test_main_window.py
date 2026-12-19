"""The model/view main window. Real
MainWindow, offscreen: no bottom button row, Downloads/History tabs, per-row
buttons and a context menu with visible reasons, three connection
indicators, shortcuts that reach the same core calls, the minimum size,
right-to-left names, the History tab acting on its own selection, Continue
without a link and without a browser staying "needs link" until the browser
connects, and a refused Continue showing "Still stopping"."""

import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import sandbox_paths, sandboxed_xdg  # noqa: E402

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton  # noqa: E402

from app.platform import channel  # noqa: E402
from app.context import App  # noqa: E402
from app.hls.capture import Capture  # noqa: E402
from app.ipc.server import ExtensionServer  # noqa: E402
from app.ui import main_window as mw  # noqa: E402
from app.ui.jobs_model import RTL_ROLE  # noqa: E402

_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


class WindowCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-mainwin-")
        self.addCleanup(shutil.rmtree, self.work, True)
        sandbox_paths(self, cache=self.work, db=Path(self.work) / "h.db",
                      settings=Path(self.work) / "s.json")
        self.app = App()
        self.sock = Path(self.work) / "s.sock"
        self.server = ExtensionServer(self.app, path=self.sock)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.window = mw.MainWindow(self.app, self.server)
        self.window.show()
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(self.window.hide)
        self.qt.processEvents()

    def job(self, jid, state, name=None, title=None, capture=True, path="", runner=None):
        job = self.app.create_job(
            stream_url="http://127.0.0.1:1/v.m3u8",
            capture=Capture(headers={"Referer": "https://page.test/x"},
                            origin_host="127.0.0.1") if capture else Capture(),
            mode="full", start=None, end=None, exact=False, quality="720p",
            title=title or f"Page {jid}", filename_base=name or f"name-{jid}",
            out_dir=self.work, page_url="https://page.test/x", is_master=False)
        job.id = jid
        job.state = state
        job.path = path
        self.app.engine.register(job, runner)
        self.app.history.insert(jid, self.app.engine.history_row(job))
        self.app.history.update(jid, state)
        self.app.signals.job_event.emit(job)
        self.qt.processEvents()
        return job

    def idle_runner(self):
        """A live runner of this session (Pause/Resume/Cancel need one)."""
        stop = threading.Event()
        runner = threading.Thread(target=stop.wait, daemon=True)
        runner.start()
        self.addCleanup(stop.set)
        return runner

    def pump(self, cond, timeout=3.0):
        end = time.time() + timeout
        while time.time() < end:
            self.qt.processEvents()
            if cond():
                return True
            time.sleep(0.02)
        return False


class LayoutTest(WindowCase):
    def test_the_bottom_button_row_is_back(self):
        for old in ("btn_pause", "btn_cancel", "btn_retry", "btn_redetect", "btn_open",
                    "btn_folder", "btn_stop_waiting", "btn_remove", "history_btn"):
            self.assertFalse(hasattr(self.window, old), old)
        # the bottom action row is BACK, one button
        # per action of the view model, acting on the selected row
        labels = [b.text() for b in self.window.buttons.values()]
        # Start now, Move to queue..., Remove from queue;
        # Convert to MP4
        self.assertEqual(labels, ["Pause", "Resume", "Start now", "Cancel", "Continue",
                                  "Re-detect in browser", "Open file", "Show in folder",
                                  "Convert to MP4", "Move to queue...", "Remove from queue",
                                  "Remove"])
        self.assertNotIn("Retry", {b.text() for b in self.window.findChildren(QPushButton)})

    def test_one_list_indicators_and_minimum_size(self):
        from PySide6.QtWidgets import QTabWidget
        self.assertEqual(self.window.findChildren(QTabWidget), [], "QD16: no tabs")
        self.assertIn("Add link", [b.text().replace("&", "")
                                   for b in self.window.findChildren(QPushButton)])
        self.assertEqual(self.window.app_pill.text(), "App: running")
        self.assertTrue(self.window.browser_pill.text().startswith("Browser:"))
        self.assertTrue(self.window.extension_pill.text().startswith("Extension:"))
        # at least 760 x 420; wider when the bottom button row
        # needs it at the current font (it never squeezes a button)
        self.assertGreaterEqual(self.window.minimumWidth(), 760)
        self.assertEqual(self.window.minimumHeight(), 420)

    def test_empty_state_explains_the_three_steps(self):
        self.assertTrue(self.window.empty_label.isVisible())
        self.assertIn("1. Open Firefox", self.window.empty_label.text())
        self.job(1, "downloading")
        self.assertFalse(self.window.empty_label.isVisible())

    def test_name_column_shows_the_typed_name_and_the_page_title_as_tooltip(self):
        self.job(2, "done", name="My own name", title="The page title")
        idx = self.window.table.model().index(self.window.job_row(2), 0)
        self.assertEqual(idx.data(), "My own name")
        self.assertEqual(idx.data(Qt.ToolTipRole), "The page title")

    def test_rtl_name_cell(self):
        self.job(3, "done", name="فيديو عن البحر")
        idx = self.window.table.model().index(self.window.job_row(3), 0)
        self.assertTrue(idx.data(RTL_ROLE))
        self.assertTrue(idx.data(Qt.TextAlignmentRole) & int(Qt.AlignRight))


class ActionsTest(WindowCase):
    def test_bottom_buttons_follow_the_selected_state(self):
        self.job(10, "downloading", runner=self.idle_runner())
        self.window.select_job(10)
        self.assertTrue(self.window.button("pause").isEnabled())
        self.assertFalse(self.window.button("continue").isEnabled())
        self.job(11, "merging", runner=self.idle_runner())
        self.window.select_job(11)
        self.assertFalse(self.window.button("pause").isEnabled())
        self.assertEqual(self.window.button("pause").toolTip(), "Merging cannot be paused.")
        self.assertEqual(self.window.action_state(11, "pause").reason,
                         "Merging cannot be paused.")

    def test_context_menu_items_and_visible_reasons(self):
        self.job(12, "merging", runner=self.idle_runner())
        menu = self.window.context_menu(12)
        items = {a.data(): a for a in menu.actions()}
        self.assertEqual(set(items), set(mw.vm.ACTIONS))
        self.assertFalse(items["pause"].isEnabled())
        self.assertIn("Merging cannot be paused", items["pause"].text())
        # a save is never cancelled; the reason shows
        self.assertFalse(items["cancel"].isEnabled())
        self.assertIn("cannot be stopped now", items["cancel"].text())

    def test_shortcuts_reach_the_same_core_calls(self):
        runner = threading.Thread(target=threading.Event().wait, args=(5,), daemon=True)
        runner.start()
        self.job(13, "downloading", runner=runner)
        self.window.select_job(13)
        with mock.patch.object(self.app.engine, "pause") as pause:
            self.window.shortcut("pause").activated.emit()
        pause.assert_called_once_with(13)
        out = Path(self.work, "f.mp4")
        out.write_bytes(b"x")
        self.job(14, "done", path=str(out))
        self.window.select_job(14)
        with mock.patch.object(mw.reveal, "open_file") as opened:
            self.window.shortcut("open").activated.emit()
        self.assertEqual(Path(opened.call_args.args[0]), Path(out))
        # Remove needs a stopped row; an unfinished one asks first
        self.job(15, "cancelled")
        self.window.select_job(15)
        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.No) as q:
            self.window.shortcut("remove").activated.emit()
        q.assert_called_once()
        self.assertIsNotNone(self.app.engine.job(15), "No keeps the download")
        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            self.window.shortcut("remove").activated.emit()
        self.assertIsNone(self.app.engine.job(15))
        self.window.shortcut("find").activated.emit()
        self.qt.processEvents()
        self.assertTrue(self.window.filter_edit.hasFocus() or
                        QApplication.focusWidget() is self.window.filter_edit)
        # (patching exec on the Qt dialog class itself crashes PySide6)
        with mock.patch.object(mw, "SettingsDialog") as dlg:
            self.window.shortcut("settings").activated.emit()
        dlg.assert_called_once_with(self.app, self.window)
        dlg.return_value.exec.assert_called_once()

    def test_one_list_acts_on_its_one_selection(self):
        # no second tab with a hidden selection
        self.job(20, "done", path="")
        self.job(21, "failed")
        self.window.select_job(21)
        self.window.select_job(20)
        self.window.trigger("remove")
        self.qt.processEvents()
        self.assertIsNone(self.window.job_row(20))
        self.assertIsNotNone(self.app.engine.job(21), "only the selected row is removed")

    def test_a_refused_continue_shows_still_stopping(self):
        release = threading.Event()
        runner = threading.Thread(target=release.wait, daemon=True)
        runner.start()
        self.addCleanup(release.set)
        self.job(30, "cancelled", runner=runner)
        self.window.select_job(30)
        with mock.patch.object(self.app.engine, "join_runner"):
            self.window.trigger("continue")
        self.assertEqual(self.app.engine.job(30).state, "cancelled")
        idx = self.window.table.model().index(self.window.job_row(30), 5)
        self.assertEqual(idx.data(), "Still stopping, try again in a moment.")
        self.assertIn("Still stopping", self.window.status_label.text())


class ContinueWithoutBrowserTest(WindowCase):
    """No saved link and no browser -> needs link with
    the reason, never failed; the browser connecting later asks for it."""

    def test_needs_link_until_the_browser_connects(self):
        self.app.history.insert(40, {"title": "Old", "mode": "full", "state": "cancelled",
                                     "stream_url": "http://127.0.0.1:1/v.m3u8",
                                     "page_url": "https://page.example.invalid/w"})
        job = self.app.engine.adopt_history(self.app.history.recent(5)[0])
        self.window.refresh()
        self.app.engine.continue_job(job.id)
        self.assertTrue(self.pump(lambda: job.error == "Open the video page in Firefox"))
        self.assertEqual(job.state, "needs_link")
        time.sleep(0.3)
        self.qt.processEvents()
        self.assertEqual(job.state, "needs_link", "it must not end failed")
        idx = self.window.table.model().index(self.window.job_row(job.id), 5)
        self.assertEqual(idx.data(), "Open the video page in Firefox")
        s = channel.connect(self.sock)
        self.addCleanup(s.close)
        s.sendall((json.dumps({"v": 2, "type": "hello", "id": "h",
                               "extension_version": "0.3.1", "protocol": 2}) + "\n").encode())
        s.settimeout(0.2)
        got = b""
        end = time.time() + 5
        while time.time() < end and b"redetect.request" not in got:
            self.qt.processEvents()
            try:
                got += s.recv(65536)
            except socket.timeout:
                pass
        self.assertIn(b"redetect.request", got, "the browser was not asked once connected")
        self.assertEqual(job.state, "needs_link")



class TrayAbsentTest(WindowCase):
    """Without a system tray (stock GNOME) the window always
    shows, even for --tray or a scheduled start, and says once where the
    tray went; with a tray, --tray starts hidden as before."""

    def start(self, tray: bool, hidden: bool):
        from app.store import settings as cfg
        with mock.patch("app.ui.main_window.QSystemTrayIcon.isSystemTrayAvailable",
                        return_value=tray):
            window = mw.MainWindow(self.app, self.server)
            self.addCleanup(window.deleteLater)
            self.addCleanup(window.hide)
            window.start(hidden=hidden)
            self.qt.processEvents()
        return window, cfg.Settings.load()

    def test_no_tray_shows_the_window_and_says_so_once(self):
        window, saved = self.start(tray=False, hidden=True)
        self.assertTrue(window.isVisible(), "invisible without a tray: the user sees nothing")
        self.assertIn("no tray", window.status_label.text().lower())
        self.assertTrue(saved.tray_missing_noted)
        again, _ = self.start(tray=False, hidden=True)
        self.assertTrue(again.isVisible())
        self.assertNotIn("no tray", again.status_label.text().lower(), "only once")

    def test_an_unreadable_settings_file_is_never_overwritten(self):
        from app.platform import paths
        settings = paths.settings_path()
        settings.write_text("{not json", encoding="utf-8")
        self.app = App()          # loads the defaults, file unreadable
        window, _ = self.start(tray=False, hidden=True)
        self.assertIn("no tray", window.status_label.text().lower())
        self.assertEqual(settings.read_text(encoding="utf-8"), "{not json")

    def test_with_a_tray_hidden_starts_hidden_and_says_nothing(self):
        window, saved = self.start(tray=True, hidden=True)
        self.assertFalse(window.isVisible())
        self.assertFalse(saved.tray_missing_noted)
        shown, _ = self.start(tray=True, hidden=False)
        self.assertTrue(shown.isVisible())


class ConvertLaterTest(WindowCase):
    """Convert to MP4 on a saved .ts that was moved:
    Browse finds it, the light copy runs off the GUI thread, the row then
    points to the MP4 and the .ts is gone."""

    def test_a_moved_ts_is_found_with_browse_and_converted(self):
        from app.media import tools
        ffmpeg = tools.find_tool("ffmpeg")
        if not ffmpeg:
            self.skipTest("ffmpeg not found")
        import subprocess
        moved = os.path.join(self.work, "moved")
        os.makedirs(moved)
        ts = os.path.join(moved, "name-7.ts")
        subprocess.run([ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i",
                        "color=c=red:s=160x120:r=25:d=2", "-c:v", "libx264",
                        "-preset", "ultrafast", "-f", "mpegts", ts], check=True)
        self.job(7, "done", path=os.path.join(self.work, "name-7.ts"))
        from app.ui import window_convert
        with mock.patch.object(window_convert.QFileDialog, "getOpenFileName",
                               return_value=(ts, "")) as ask:
            self.assertTrue(self.window.perform("convert", 7, history=False))
        ask.assert_called_once()
        self.assertTrue(self.pump(lambda: self.app.engine.job(7).path.endswith(".mp4"),
                                  timeout=30))
        new = self.app.engine.job(7).path
        self.assertEqual(os.path.dirname(new), moved)
        self.assertTrue(os.path.isfile(new))
        self.assertFalse(os.path.exists(ts))
        row = next(r for r in self.app.history.recent(10) if r["id"] == 7)
        self.assertEqual(row["path"], new)


class ConvertTooBigTest(WindowCase):
    """An MP4 over twice the original's size is not kept and
    the row is marked; Convert to MP4 on that row warns first, then converts
    anyway."""

    def saved(self, jid, note=""):
        path = os.path.join(self.work, f"name-{jid}.mkv")
        Path(path).write_bytes(b"video")
        job = self.job(jid, "done", path=path)
        job.note = note
        return job

    def test_a_marked_row_warns_first_and_converts_anyway_on_yes(self):
        from app.core import convert_later
        from app.ui import window_convert
        mark = "Not converted: " + convert_later.TOO_BIG_START + " 6.3 times the original's size"
        self.saved(8, note=mark)
        no, yes = window_convert.QMessageBox.StandardButton.No, \
            window_convert.QMessageBox.StandardButton.Yes
        with mock.patch.object(window_convert.QMessageBox, "question", return_value=no) as ask, \
                mock.patch.object(window_convert.convert_later, "convert_saved") as conv:
            self.window.perform("convert", 8, history=False)
            self.pump(lambda: False, timeout=0.3)
        ask.assert_called_once()
        self.assertIn("twice", ask.call_args[0][2])
        conv.assert_not_called()
        with mock.patch.object(window_convert.QMessageBox, "question", return_value=yes), \
                mock.patch.object(window_convert.convert_later, "convert_saved",
                                  side_effect=convert_later.ConvertError("stop")) as conv:
            self.window.perform("convert", 8, history=False)
            self.assertTrue(self.pump(lambda: conv.called, timeout=5))
        self.assertIs(conv.call_args.kwargs.get("allow_big"), True)

    def test_a_convert_that_comes_out_too_big_marks_the_row(self):
        from app.core import convert_later
        from app.ui import window_convert
        job = self.saved(9)
        big = convert_later.ConvertError(convert_later.TOO_BIG_START + " 3.0 times the "
                                         "original's size, so the original was kept.")
        with mock.patch.object(window_convert.convert_later, "convert_saved", side_effect=big):
            self.window.perform("convert", 9, history=False)
            self.assertTrue(self.pump(lambda: convert_later.TOO_BIG_START in (job.note or ""),
                                      timeout=5))
        row = next(r for r in self.app.history.recent(10) if r["id"] == 9)
        self.assertTrue(row["not_converted"].startswith("Not converted: The MP4 came out"))


class ConvertBusyTest(WindowCase):
    """Windows production test 3: Convert to MP4 was pressed 3 times in 10 s;
    only a 10 s status note said it ran. The row says so while it runs."""

    def test_the_row_shows_the_convert_while_it_runs(self):
        from app.ui import view_model as vm, window_convert
        path = os.path.join(self.work, "name-11.webm")
        Path(path).write_bytes(b"video")
        self.job(11, "done", path=path)
        go = threading.Event()

        def slow(_path, **_kw):
            go.wait(10)
            raise window_convert.convert_later.ConvertError("stop")

        with mock.patch.object(window_convert.convert_later, "convert_saved",
                               side_effect=slow) as conv:
            self.window.perform("convert", 11, history=False)
            busy = self.window.jobs_model.facts(11)
            self.assertTrue(busy.converting, "the row must show the convert at once")
            self.assertEqual(vm.status_sentence(busy), "Converting to MP4...")
            self.assertFalse(vm.action(busy, "convert").enabled)
            # a hand-test case: pressed again while it runs
            self.assertFalse(self.window.perform("convert", 11, history=False))
            self.assertIn("It is being converted already.", self.window.status_label.text())
            go.set()
            self.assertTrue(self.pump(lambda: not self.window.jobs_model.facts(11).converting,
                                      timeout=5))
        self.assertEqual(conv.call_count, 1, "one convert only")


class UnreadableSettingsTest(WindowCase):
    """Resizing or sorting a column never
    overwrites a settings file that could not be read (only the tray note
    checked it)."""

    def test_the_table_layout_save_leaves_an_unreadable_file_alone(self):
        from app.platform import paths
        target = paths.settings_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("{not json")
        self.app.settings.unreadable = True
        self.window.sort_by("name", True)          # saves the table layout
        self.assertEqual(target.read_text(), "{not json")

    def test_a_save_the_user_asked_for_still_writes(self):
        from app.platform import paths
        target = paths.settings_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("{not json")
        self.app.settings.unreadable = True
        self.assertIs(self.app.settings.save(), True)
        self.assertNotEqual(target.read_text(), "{not json")
        self.assertIs(self.app.settings.unreadable, False)


if __name__ == "__main__":
    unittest.main()
