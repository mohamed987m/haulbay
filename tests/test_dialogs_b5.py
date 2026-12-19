"""The dialogs of the dialog proposal.

- Download dialog: ONE entry per video (hls/streams.group_streams; the
  master supplies the qualities; the Stream row disappears with one entry),
  no raw playlist address or home path anywhere, a "Size: about ..." line
  from the probe BEFORE Download that follows quality and range ("unknown"
  without an estimate), the default name is the page title, and the
  estimate travels with the job.
- Continue dialog: default "Not now", Start over is explicit and never the
  default, the typed name and the page title, the reason in words.
- Already downloaded: names the quality.
- Settings: plain wording, close-to-tray switch persists, the C1 switch kept
  (off), no internal paths, one save per OK; `--doctor` prints the paths.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import sandbox_paths, sandboxed_xdg  # noqa: E402

from PySide6.QtWidgets import (QAbstractButton, QApplication, QComboBox,  # noqa: E402
                               QGroupBox, QLabel, QLineEdit)

from app.context import App  # noqa: E402
from app.core.resume import ResumeInspection  # noqa: E402
from app.hls.capture import Capture  # noqa: E402
from app.media import tools  # noqa: E402
from fixtures.signed_hls import SignedHlsSite, build_content  # noqa: E402

PAGE_TITLE = "An invented page title"
ROOT = Path(__file__).resolve().parent.parent
HAVE_FFMPEG = tools.find_tool("ffmpeg") is not None

_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


def visible_texts(widget) -> list[str]:
    out = [widget.windowTitle()]
    for label in widget.findChildren(QLabel):
        out.append(label.text())
    for combo in widget.findChildren(QComboBox):
        out += [combo.itemText(i) for i in range(combo.count())]
    for edit in widget.findChildren(QLineEdit):
        out.append(edit.text())
    for button in widget.findChildren(QAbstractButton):
        out.append(button.text())
    for box in widget.findChildren(QGroupBox):
        out.append(box.title())
    return out


class DialogCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-dlg5-")
        self.addCleanup(shutil.rmtree, self.work, True)
        sandbox_paths(self, cache=self.work, db=Path(self.work) / "h.db",
                      settings=Path(self.work) / "s.json")
        self.app = App()
        self.addCleanup(self.app.history.close)

    def pump(self, cond, timeout=30.0):
        end = time.time() + timeout
        while time.time() < end:
            self.qt.processEvents()
            if cond():
                return True
            time.sleep(0.02)
        return False


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class DownloadDialogTest(DialogCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.content_dir = tempfile.mkdtemp(prefix="sg-dlg5-site-")
        cls.content = build_content(cls.content_dir, seconds=20, seg=2)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.content_dir, ignore_errors=True)

    def setUp(self):
        super().setUp()
        self.site = SignedHlsSite(self.content).start()
        self.addCleanup(self.site.stop)

    def capture(self):
        h = self.site.capture_headers()
        return Capture(headers=dict(h), user_agent=h["User-Agent"], origin_host="127.0.0.1")

    def dialog(self, streams):
        from app.ui.dialogs import DownloadDialog

        dlg = DownloadDialog(self.app, PAGE_TITLE, streams, position=None)
        self.addCleanup(lambda: self.pump(dlg.probe_finished, 30))
        self.addCleanup(dlg.deleteLater)
        self.assertTrue(self.pump(lambda: dlg.probe_finished()
                                  and dlg.stream_combo.count() > 0, 60))
        for _ in range(5):
            self.qt.processEvents()
        return dlg

    def variant_url(self):
        # the variant the player loaded, on the CDN, signed like the site's
        # master lists it ("lo" is listed absolute on the CDN host)
        return self.site.cdn_origin + self.site.sign_query("/v/lo/index.m3u8")

    def test_master_and_its_variant_are_one_entry_without_a_stream_row(self):
        dlg = self.dialog([(self.variant_url(), self.capture()),
                           (self.site.master_url, self.capture())])
        self.assertEqual(dlg.stream_combo.count(), 1)
        self.assertEqual(dlg.stream_combo.itemText(0), "From the video you are playing")
        self.assertFalse(dlg.stream_combo.isVisibleTo(dlg))
        # the master supplies the qualities
        self.assertEqual(dlg.quality_combo.count(), 2)

    def test_no_address_and_no_home_path_is_shown(self):
        dlg = self.dialog([(self.site.master_url, self.capture())])
        for text in visible_texts(dlg):
            self.assertNotIn("127.0.0.1", text)
            self.assertNotIn("m3u8", text)
            self.assertNotIn("/home/", text)

    def measured(self, dlg):
        """"measuring..." until the parts arrive, then ~X."""
        self.assertTrue(self.pump(lambda: dlg.size_text().startswith("Size: ~"), 30),
                        dlg.size_text())
        return dlg.size_text()

    def test_size_line_before_download_follows_quality_and_range(self):
        dlg = self.dialog([(self.site.master_url, self.capture())])
        # a measured size, never the declared rate ("up to")
        first = self.measured(dlg)
        dlg.quality_combo.setCurrentIndex(1)       # the lower bandwidth
        self.qt.processEvents()
        second = self.measured(dlg)
        # the fixture serves the SAME parts for both qualities (only the
        # declared rates differ), so their measured sizes are equal
        self.assertEqual(second, first)
        dlg.radio_part.setChecked(True)
        dlg.start_edit.setText("0:02")
        dlg.end_edit.setText("0:06")
        self.qt.processEvents()
        part = self.measured(dlg)
        self.assertNotEqual(part, second)

    def test_a_playlist_without_a_declared_rate_is_measured_too(self):
        dlg = self.dialog([(self.variant_url(), self.capture())])   # no bandwidth
        self.assertTrue(dlg.size_text().startswith(("Size: measuring", "Size: ~")),
                        dlg.size_text())
        self.measured(dlg)

    def test_the_estimate_travels_with_the_download_and_the_name_is_the_page_title(self):
        dlg = self.dialog([(self.site.master_url, self.capture())])
        self.assertEqual(dlg.name_edit.text().strip(), PAGE_TITLE)
        self.measured(dlg)
        dlg.accept_with_current()
        self.assertGreater(dlg.result_data["size_estimate"] or 0, 0)


class ContinueDialogTest(DialogCase):
    def job(self):
        return SimpleNamespace(filename_base="My typed name", title="Page title",
                               page_title="Page title", segments_done=5,
                               segments_total=40, out_dir="/data/out", quality="720p")

    def test_mismatch_defaults_to_not_now_and_says_why(self):
        from app.ui.continue_dialog import ContinueDialog

        dlg = ContinueDialog(self.job(), ResumeInspection(
            matches=False, reasons=["At least one part's duration changed."],
            segment_count=40))
        self.addCleanup(dlg.deleteLater)
        self.assertTrue(dlg.cancel_btn.isDefault())
        self.assertFalse(dlg.start_btn.isDefault())
        self.assertFalse(dlg.resume_btn.isEnabled())
        self.assertIn("Not now", dlg.cancel_btn.text())
        self.assertIn("delete the 5 saved parts", dlg.start_btn.text())
        self.assertIn("duration changed", dlg.verdict_label.text())
        self.assertEqual(dlg.name_edit.text(), "My typed name")
        self.assertEqual(dlg.page_label.text(), "Page title")

    def test_match_still_defaults_to_not_now_and_never_to_start_over(self):
        from app.ui.continue_dialog import ContinueDialog

        dlg = ContinueDialog(self.job(), ResumeInspection(matches=True, segment_count=40))
        self.addCleanup(dlg.deleteLater)
        self.assertTrue(dlg.resume_btn.isEnabled())
        self.assertTrue(dlg.cancel_btn.isDefault())
        self.assertFalse(dlg.start_btn.isDefault())
        self.assertIn("missing 35 parts", dlg.verdict_label.text())
        dlg.choose("resume")
        self.assertEqual(dlg.choice, "resume")


class AlreadyDownloadedTest(DialogCase):
    def test_the_quality_is_named(self):
        from app.ui.already_dialog import AlreadyDownloadedDialog

        dlg = AlreadyDownloadedDialog("A title", 1_800_000_000, "", quality="720p")
        self.addCleanup(dlg.deleteLater)
        self.assertTrue(any("720p" in t for t in visible_texts(dlg)))
        self.assertTrue(dlg.again_btn.isDefault())     # the file is missing


class SettingsDialogTest(DialogCase):
    def dialog(self):
        from app.ui.settings import SettingsDialog

        dlg = SettingsDialog(self.app)
        self.addCleanup(dlg.deleteLater)
        return dlg

    def test_no_internal_paths_and_plain_wording(self):
        from app.platform import paths

        texts = " ".join(visible_texts(self.dialog()))
        self.assertNotIn(str(paths.socket_path()), texts)
        self.assertNotIn(str(paths.db_path()), texts)
        for technical in ("ffmpeg:", "Extension channel", "History file", "<code>",
                          "segment"):
            self.assertNotIn(technical, texts)
        self.assertIn("Delete unfinished downloads automatically", texts)

    def test_close_to_tray_switch_persists_with_one_save(self):
        from app.store import settings as cfg

        dlg = self.dialog()
        self.assertFalse(dlg.clean_check.isChecked())          # C1 off by default
        dlg.tray_check.setChecked(not self.app.settings.close_to_tray)
        want = dlg.tray_check.isChecked()
        with mock.patch.object(type(self.app.settings), "save",
                               autospec=True, return_value=True) as save:
            dlg.accept_with_current()
        self.assertEqual(save.call_count, 1)
        self.assertEqual(self.app.settings.close_to_tray, want)
        self.app.settings.save()
        self.assertEqual(cfg.Settings.load().close_to_tray, want)


class DoctorPathsTest(unittest.TestCase):
    def test_doctor_prints_the_channel_and_history_paths(self):
        root = tempfile.mkdtemp(prefix="sg-doc5-")
        self.addCleanup(shutil.rmtree, root, True)
        env = {k: v for k, v in os.environ.items() if not k.startswith("HAULBAY_")}
        for sub, var in (("home", "HOME"), ("cfg", "XDG_CONFIG_HOME"),
                         ("state", "XDG_STATE_HOME"), ("cache", "XDG_CACHE_HOME"),
                         ("run", "XDG_RUNTIME_DIR")):
            os.makedirs(os.path.join(root, sub), mode=0o700)
            env[var] = os.path.join(root, sub)
        # Windows: the same folders through %APPDATA% and %LOCALAPPDATA%
        env.update(USERPROFILE=env["HOME"], APPDATA=env["XDG_CONFIG_HOME"],
                   LOCALAPPDATA=env["XDG_STATE_HOME"])
        out = subprocess.run([sys.executable, "-m", "app.main", "--doctor"],
                             capture_output=True, text=True, env=env, cwd=str(ROOT),
                             timeout=60).stdout
        from app.platform import channel    # Windows names its pipe, not this file
        self.assertIn("Extension channel: "
                      + channel.describe(os.path.join(root, "run", "haulbay.sock")), out)
        self.assertIn("History file:", out)
        self.assertIn(os.path.join(root, "state", "haulbay", "history.db"), out)


class TwoVideosOfOneLengthTest(DialogCase):
    """Two caught videos of the same length (a single-page
    site keeps the old video's playlist): the window starts on the one the
    tab loaded last, not the first listed (the old one)."""

    def serve(self):
        import http.server
        import threading

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                lines = ["#EXTM3U", "#EXT-X-TARGETDURATION:4"]
                name = self.path.strip('/').split('.')[0]      # "d3": 3 parts, else 10
                for n in range(int(name[1:]) if name[1:].isdigit() else 10):
                    lines += ["#EXTINF:4.0,", f"{self.path.strip('/').split('.')[0]}-{n}.ts"]
                body = ("\n".join(lines + ["#EXT-X-ENDLIST"]) + "\n").encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        httpd.daemon_threads = True
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        return f"http://127.0.0.1:{httpd.server_port}"

    def test_the_newest_of_two_videos_of_one_length_is_chosen(self):
        from app.ui.dialogs import DownloadDialog
        base = self.serve()
        old, new = base + "/old.m3u8", base + "/new.m3u8"
        cap = Capture(headers={"User-Agent": "Fixture"}, user_agent="Fixture",
                      origin_host="127.0.0.1")
        dlg = DownloadDialog(self.app, PAGE_TITLE, [(old, cap), (new, cap)], position=None,
                             video_duration=40.0, tab_playlists=[(old, 100.0), (new, 200.0)])
        self.addCleanup(lambda: self.pump(dlg.probe_finished, 30))
        self.addCleanup(dlg.deleteLater)
        self.assertTrue(self.pump(lambda: dlg.probe_finished()
                                  and dlg.stream_combo.count() == 2, 30))
        for _ in range(5):
            self.qt.processEvents()
        dlg.accept_with_current()          # Download with what the window shows
        chosen = dlg.result_data["stream_url"]
        self.assertEqual(chosen, new, "the old video of the same length was chosen")

    # which stream the window picked, and why
    def pick_facts(self, video_duration, user_row=None):
        from app.ui.dialogs import DownloadDialog
        base = self.serve()
        cap = Capture(headers={"User-Agent": "Fixture"}, user_agent="Fixture",
                      origin_host="127.0.0.1")
        dlg = DownloadDialog(self.app, PAGE_TITLE, [(base + "/d2.m3u8", cap),
                                                    (base + "/d10.m3u8", cap)],
                             position=None, video_duration=video_duration)
        self.addCleanup(lambda: self.pump(dlg.probe_finished, 30))
        self.addCleanup(dlg.deleteLater)
        self.assertTrue(self.pump(lambda: dlg.probe_finished()
                                  and dlg.stream_combo.count() == 2, 30))
        for _ in range(5):
            self.qt.processEvents()
        if user_row is not None:
            dlg.stream_combo.setCurrentIndex(user_row)
        dlg.accept_with_current()
        self.assertIsNotNone(dlg.result_data, "the Download press failed")
        facts = dlg.result_data["pick"]
        for word in ("127.0.0.1", "http", "d10", PAGE_TITLE):
            self.assertNotIn(word, facts)
        return facts

    def test_the_window_says_it_picked_by_the_players_length(self):
        self.assertEqual(self.pick_facts(40.5), "picked s2 rule=duration gap=0.5 player=40.5 "
                                                "durations s1=8.0 s2=40.0 mode=full")

    def test_without_a_player_length_the_first_readable_stream(self):
        self.assertEqual(self.pick_facts(None), "picked s1 rule=first-ok gap=none "
                                                "player=unknown durations s1=8.0 s2=40.0 "
                                                "mode=full")

    def test_a_failing_pick_line_never_stops_the_download_press(self):
        from app.ui import stream_pick
        with mock.patch.object(stream_pick, "facts", side_effect=RuntimeError("boom")):
            self.assertEqual(self.pick_facts(40.0), "")

    def test_a_stream_the_user_chose(self):
        self.assertTrue(self.pick_facts(40.0, user_row=0).startswith(
            "picked s1 rule=user gap=32.0 player=40.0 "))


class PickRuleTest(unittest.TestCase):
    """app/ui/stream_pick.pick, the window's own choice and its rule."""

    def test_the_rules_in_order(self):
        from app.ui import stream_pick
        ok = lambda d: SimpleNamespace(ok=True, duration=d)     # noqa: E731
        bad = SimpleNamespace(ok=False, duration=None)
        rows = [("a", ok(30.0)), ("b", ok(600.0)), ("c", bad)]
        self.assertEqual(stream_pick.pick(rows, "c", 600.0, {}), (2, "preferred"))
        self.assertEqual(stream_pick.pick(rows, "", 599.0, {}), (1, "duration"))
        self.assertEqual(stream_pick.pick(rows, "", None, {}), (0, "first-ok"))
        self.assertEqual(stream_pick.pick([("c", bad)], "", 600.0, {}), (0, "first"))
        self.assertEqual(stream_pick.pick([], "", 600.0, {}), (None, "none"))

    def test_the_facts_of_an_exact_fit_and_a_range(self):
        from app.ui import stream_pick
        rows = [(4, SimpleNamespace(ok=True, duration=600.0)),
                (7, SimpleNamespace(ok=False, duration=None))]
        self.assertEqual(stream_pick.facts(rows, 4, 4, "duration", 600.0, "range", 0.0, 90.0),
                         "picked s1 rule=duration gap=0.0 player=600.0 durations s1=600.0 "
                         "s2=none mode=range start=0.0 end=90.0")
        self.assertEqual(stream_pick.facts(rows, 9, 4, "duration", None, "full", None, None), "")

if __name__ == "__main__":
    unittest.main()
