"""The Download window's quality step:
the user's approved order. The Download window first lists the
qualities (player-style names, a size when known, the playing one marked
and preselected); clicking one opens the form for that quality; "Back to
qualities" returns; with nothing to choose the form opens directly.
Real window classes, a local signed test site."""

import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from helpers import sandbox_paths, sandboxed_xdg  # noqa: E402

from PySide6.QtWidgets import QApplication  # noqa: E402

from app.context import App  # noqa: E402
from app.hls import variants  # noqa: E402
from app.hls.capture import Capture  # noqa: E402
from app.hls.playlist import parse_playlist  # noqa: E402
from app.media import tools  # noqa: E402
from fixtures.signed_hls import SignedHlsSite, build_content  # noqa: E402

HAVE_FFMPEG = tools.find_tool("ffmpeg") is not None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


class PlayingVariantTest(unittest.TestCase):
    MASTER = "https://cdn.example.invalid/v/master.m3u8"

    def ladder(self):
        text = ("#EXTM3U\n"
                "#EXT-X-STREAM-INF:BANDWIDTH=900000,RESOLUTION=1280x720\n"
                "https://cdn.example.invalid/v/hi.m3u8?sig=a\n"
                "#EXT-X-STREAM-INF:BANDWIDTH=500000,RESOLUTION=854x480\n"
                "https://cdn.example.invalid/v/lo.m3u8?sig=a\n")
        return parse_playlist(text, self.MASTER).variants

    def test_the_most_recently_loaded_variant_is_playing(self):
        ladder = self.ladder()
        tab = [("https://cdn.example.invalid/v/hi.m3u8?sig=b", 10),
               ("https://cdn.example.invalid/v/lo.m3u8?sig=c", 20), (self.MASTER, 30)]
        self.assertEqual(variants.playing_variant(ladder, tab), 1)

    def test_unknown_when_no_tab_playlist_names_a_variant(self):
        self.assertIsNone(variants.playing_variant(self.ladder(), [(self.MASTER, 1)]))
        self.assertIsNone(variants.playing_variant(self.ladder(), []))


def collapsed_ladder(form, token):
    """Three qualities whose addresses differ only in a value
    the stable key drops, re-signed with `token` (a new one on every fetch)."""
    text = "#EXTM3U\n" + "".join(
        f"#EXT-X-STREAM-INF:BANDWIDTH={b},RESOLUTION={w}x{h}\n{form(h, token)}\n"
        for w, h, b in ((1920, 1080, 5000000), (1280, 720, 2500000), (854, 480, 1000000)))
    return parse_playlist(text, "http://127.0.0.1:1/master.m3u8").variants


def BY_ID(h, t):
    return f"http://127.0.0.1:1/hls/v.m3u8?id={h}&token={t}"


def BY_SOURCE(h, t):
    return f"http://127.0.0.1:1/hls/source/{h}/v.m3u8?token={t}"


class CollapsedPlayingVariantTest(unittest.TestCase):
    """The app fetches the master again (a new token), so the
    tab's address is never exact; the qualities share one stable key. The
    values that differ between the qualities still tell the playing one."""

    def test_an_id_only_difference_finds_the_playing_quality(self):
        tab = [("http://127.0.0.1:1/master.m3u8", 1), (BY_ID(480, "old"), 2)]
        self.assertEqual(variants.playing_variant(collapsed_ladder(BY_ID, "new"), tab), 2)

    def test_a_source_path_difference_finds_the_playing_quality(self):
        tab = [(BY_SOURCE(720, "old"), 2)]
        self.assertEqual(variants.playing_variant(collapsed_ladder(BY_SOURCE, "new"), tab), 1)

    def test_a_signature_that_differs_per_quality_is_ignored(self):
        # review: a dropped value that rotates per quality and per fetch
        def signed(h, t):
            return f"http://127.0.0.1:1/hls/v.m3u8?ID={h}&sig={t}{h}"
        tab = [(signed(480, "old"), 2)]
        self.assertEqual(variants.playing_variant(collapsed_ladder(signed, "new"), tab), 2)

    def test_an_empty_value_still_tells_a_quality_apart(self):
        def form(h, t):
            return f"http://127.0.0.1:1/hls/v.m3u8?id={'' if h == 480 else h}&token={t}"
        tab = [(form(480, "old"), 2)]
        self.assertEqual(variants.playing_variant(collapsed_ladder(form, "new"), tab), 2)

    def test_no_guess_when_the_differing_value_names_no_quality(self):
        tab = [(BY_ID(360, "old"), 2)]
        self.assertIsNone(variants.playing_variant(collapsed_ladder(BY_ID, "new"), tab))

    def test_the_real_probe_marks_the_playing_quality(self):
        import itertools
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        from app.hls import probe

        visit = itertools.count(1)

        class Site(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if self.path.startswith("/master"):
                    tok = f"t{next(visit)}"          # re-signed on every fetch
                    body = "#EXTM3U\n" + "".join(
                        f"#EXT-X-STREAM-INF:BANDWIDTH={b},RESOLUTION={w}x{h}\n"
                        f"/hls/v.m3u8?id={h}&token={tok}\n"
                        for w, h, b in ((1920, 1080, 5000000), (854, 480, 1000000)))
                else:
                    body = "#EXTM3U\n#EXT-X-TARGETDURATION:5\n#EXTINF:5,\ns.ts\n#EXT-X-ENDLIST\n"
                data = body.encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        srv = ThreadingHTTPServer(("127.0.0.1", 0), Site)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        base = f"http://127.0.0.1:{srv.server_port}"
        tab = [(base + "/master.m3u8", 1), (base + "/hls/v.m3u8?id=480&token=t0", 2)]
        res = probe.probe(base + "/master.m3u8", Capture(), tab_playlists=tab)
        self.assertIsNotNone(res.playing)
        self.assertEqual(res.qualities[res.playing].height, 480)


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class OneKeyMasterWindowTest(unittest.TestCase):
    """A master whose qualities differ from it only in `id=`
    (one stable key). The add-on now sends the playing quality AND the
    master; the real Download window groups them under the master, lists the
    qualities and marks the playing one."""

    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        self.work = tempfile.mkdtemp(prefix="sg-onekey-")
        self.addCleanup(shutil.rmtree, self.work, True)
        sandbox_paths(self, cache=self.work, db=Path(self.work) / "h.db",
                      settings=Path(self.work) / "s.json")
        self.app = App()
        self.addCleanup(self.app.history.close)

        class Site(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if self.path.endswith("id=m1"):
                    body = ("#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=5000000,RESOLUTION=1920x1080\n"
                            "/hls/p.m3u8?id=v1080\n#EXT-X-STREAM-INF:BANDWIDTH=1000000,"
                            "RESOLUTION=854x480\n/hls/p.m3u8?id=v480\n")
                elif "id=v" in self.path:
                    body = "#EXTM3U\n#EXT-X-TARGETDURATION:5\n" + "#EXTINF:5,\ns.ts\n" * 4 + \
                        "#EXT-X-ENDLIST\n"
                else:
                    self.send_error(404)
                    return
                data = body.encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/vnd.apple.mpegurl")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Site)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        self.base = f"http://127.0.0.1:{self.srv.server_port}"

    def pump(self, cond, timeout=30.0):
        end = time.time() + timeout
        while time.time() < end:
            self.qt.processEvents()
            if cond():
                return True
            time.sleep(0.02)
        return False

    def test_the_master_leads_and_the_playing_quality_is_marked(self):
        from app.ui.dialogs import DownloadDialog
        master, playing = self.base + "/hls/p.m3u8?id=m1", self.base + "/hls/p.m3u8?id=v480"
        cap = Capture(headers={}, origin_host="127.0.0.1")
        dlg = DownloadDialog(self.app, "An invented page title", [(playing, cap), (master, cap)],
                             position=None, tab_playlists=[(playing, 3), (master, 1)])
        self.addCleanup(lambda: self.pump(dlg.probe_finished, 30))
        self.addCleanup(dlg.deleteLater)
        self.assertTrue(self.pump(lambda: dlg.probe_finished() and dlg.quality_list.count() >= 2, 60))
        self.assertEqual(dlg.stream_combo.count(), 1, "one video, led by the master")
        self.assertEqual(dlg.quality_list.count(), 2)
        row = dlg.quality_list.currentRow()
        self.assertIn("480p", dlg.quality_list.item(row).text())
        self.assertIn("playing", dlg.quality_list.item(row).text())


class QualityStepTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])
        cls.content_dir = tempfile.mkdtemp(prefix="sg-qstep-site-")
        cls.content = build_content(cls.content_dir, seconds=10, seg=2)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.content_dir, ignore_errors=True)

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-qstep-")
        self.addCleanup(shutil.rmtree, self.work, True)
        sandbox_paths(self, cache=self.work, db=Path(self.work) / "h.db",
                      settings=Path(self.work) / "s.json")
        self.app = App()
        self.addCleanup(self.app.history.close)
        self.site = SignedHlsSite(self.content).start()
        self.addCleanup(self.site.stop)

    def capture(self):
        h = self.site.capture_headers()
        return Capture(headers=dict(h), user_agent=h["User-Agent"], origin_host="127.0.0.1")

    def pump(self, cond, timeout=30.0):
        end = time.time() + timeout
        while time.time() < end:
            self.qt.processEvents()
            if cond():
                return True
            time.sleep(0.02)
        return False

    def dialog(self, streams, **kw):
        from app.ui.dialogs import DownloadDialog
        dlg = DownloadDialog(self.app, "An invented page title", streams, position=None, **kw)
        self.addCleanup(lambda: self.pump(dlg.probe_finished, 30))
        self.addCleanup(dlg.deleteLater)
        self.assertTrue(self.pump(lambda: dlg.probe_finished()
                                  and dlg.stream_combo.count() > 0, 60))
        for _ in range(5):
            self.qt.processEvents()
        return dlg

    def download_button(self, dlg):
        return dlg.download_button()

    def test_the_window_opens_on_the_quality_list(self):
        dlg = self.dialog([(self.site.master_url, self.capture())])
        self.assertTrue(dlg.on_quality_step())
        self.assertEqual(dlg.quality_list.count(), dlg.quality_combo.count())
        self.assertEqual(dlg.quality_combo.count(), 2)
        # the list has its own Download button (beside Cancel)
        self.assertFalse(self.download_button(dlg).isHidden())
        texts = [dlg.quality_list.item(i).text() for i in range(dlg.quality_list.count())]
        self.assertTrue(all(t.startswith("480p") for t in texts), texts)
        # "measuring..." until each quality's parts arrive, then
        # the measured size; never a declared range ("up to")
        self.assertTrue(all("up to" not in t for t in texts), texts)
        self.assertTrue(self.pump(lambda: all(
            "~" in dlg.quality_list.item(i).text() for i in range(dlg.quality_list.count())), 30))

    def test_a_single_click_only_selects_a_quality(self):
        # a 0.6.2 hand test: protection from a
        # mis-click: one click selects, it never opens the form
        dlg = self.dialog([(self.site.master_url, self.capture())])
        dlg.show()
        self.addCleanup(dlg.hide)
        self.qt.processEvents()
        from PySide6.QtCore import QEvent, QPointF, Qt
        from PySide6.QtGui import QMouseEvent
        view = dlg.quality_list.viewport()
        at = QPointF(dlg.quality_list.visualItemRect(dlg.quality_list.item(1)).center())
        for kind in (QEvent.MouseButtonPress, QEvent.MouseButtonRelease):
            QApplication.sendEvent(view, QMouseEvent(kind, at, view.mapToGlobal(at), Qt.LeftButton,
                                                     Qt.LeftButton if kind == QEvent.MouseButtonPress
                                                     else Qt.NoButton, Qt.NoModifier))
        for _ in range(5):
            self.qt.processEvents()
        self.assertTrue(dlg.on_quality_step(), "one click opened the form")
        self.assertEqual(dlg.quality_list.currentRow(), 1)
        self.download_button(dlg).click()
        for _ in range(5):
            self.qt.processEvents()
        self.assertFalse(dlg.on_quality_step())
        self.assertEqual(dlg.quality_combo.currentIndex(), 1)
        self.assertIsNone(getattr(dlg, "result_data", None))

    def test_double_clicking_a_quality_opens_the_form_for_it_and_back_returns(self):
        dlg = self.dialog([(self.site.master_url, self.capture())])
        dlg.quality_list.itemDoubleClicked.emit(dlg.quality_list.item(1))
        self.qt.processEvents()
        self.assertFalse(dlg.on_quality_step())
        self.assertEqual(dlg.quality_combo.currentIndex(), 1)
        self.assertFalse(self.download_button(dlg).isHidden())
        self.assertIn("500k", dlg.quality_combo.currentText())
        dlg.back_button.click()
        self.qt.processEvents()
        self.assertTrue(dlg.on_quality_step())

    def test_enter_on_a_quality_opens_the_form_and_does_not_download(self):
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QKeyEvent
        dlg = self.dialog([(self.site.master_url, self.capture())])
        dlg.show()
        self.addCleanup(dlg.hide)
        self.qt.processEvents()
        dlg.quality_list.setFocus()
        for kind in (QEvent.KeyPress, QEvent.KeyRelease):
            QApplication.sendEvent(dlg.quality_list, QKeyEvent(kind, Qt.Key_Return, Qt.NoModifier))
        for _ in range(5):
            self.qt.processEvents()
        self.assertFalse(dlg.on_quality_step())
        self.assertTrue(dlg.isVisible(), "Enter also pressed Download")
        self.assertIsNone(getattr(dlg, "result_data", None))

    def test_download_on_the_list_opens_the_form_for_the_preselected_quality(self):
        # Download on the quality list = a click on the
        # preselected (playing) quality: the form opens for it, nothing starts
        lo = self.site.cdn_origin + self.site.sign_query("/v/lo/index.m3u8")
        dlg = self.dialog([(self.site.master_url, self.capture())],
                          tab_playlists=[(self.site.master_url, 1), (lo, 2)])
        self.assertTrue(dlg.on_quality_step())
        self.download_button(dlg).click()
        for _ in range(5):
            self.qt.processEvents()
        self.assertFalse(dlg.on_quality_step())
        self.assertIn("500k", dlg.quality_combo.currentText())
        self.assertIsNone(getattr(dlg, "result_data", None))
        self.assertNotEqual(dlg.result(), dlg.DialogCode.Accepted)

    def test_several_videos_each_row_carries_its_video_length(self):
        # a short intro probed FIRST and the main video (the
        # playing one, by its length). The 0.6.4 hand test showed only the
        # intro's rows and a "Stream 1 of 2" box: the length match ran when
        # only the first answer was in and was never run again.
        short_dir = tempfile.mkdtemp(prefix="sg-qstep-short-")
        self.addCleanup(shutil.rmtree, short_dir, True)
        short = SignedHlsSite(build_content(short_dir, seconds=4, seg=2)).start()
        self.addCleanup(short.stop)
        h = short.capture_headers()
        short_cap = Capture(headers=dict(h), user_agent=h["User-Agent"], origin_host="127.0.0.1")
        dlg = self.dialog([(short.master_url, short_cap), (self.site.master_url, self.capture())],
                          video_duration=10.0)
        texts = [dlg.quality_list.item(i).text() for i in range(dlg.quality_list.count())]
        self.assertEqual(len(texts), 4, texts)
        self.assertTrue(all(t.startswith("00:10 \u00b7 480p") for t in texts[:2]), texts)
        self.assertTrue(all(t.startswith("00:04 \u00b7 480p") for t in texts[2:]), texts)
        self.assertEqual(dlg.quality_list.currentRow(), 0, "the playing video is pre-selected")
        # every row's size is measured on its own video (10 s vs 4 s of parts)
        self.assertTrue(self.pump(lambda: all(
            "~" in dlg.quality_list.item(i).text() for i in range(4)), 30))
        texts = [dlg.quality_list.item(i).text() for i in range(4)]
        self.assertNotEqual(texts[0].split(" \u00b7 ")[-1], texts[2].split(" \u00b7 ")[-1], texts)
        # the form has no Stream box: the list chose the video
        from PySide6.QtWidgets import QLabel
        self.assertNotIn("Stream:", [w.text() for w in dlg.findChildren(QLabel)])
        self.assertFalse(dlg.stream_combo.isVisibleTo(dlg))
        dlg.pick_current_quality()
        for _ in range(5):
            self.qt.processEvents()
        self.assertFalse(dlg.on_quality_step())
        self.assertEqual(dlg.duration_label.text(), "00:10")
        dlg.back_button.click()
        self.qt.processEvents()
        dlg.quality_list.itemDoubleClicked.emit(dlg.quality_list.item(3))
        for _ in range(5):
            self.qt.processEvents()
        self.assertFalse(dlg.on_quality_step())
        self.assertEqual(dlg.duration_label.text(), "00:04", "the intro's row opens the intro")
        self.assertEqual(dlg.quality_combo.currentIndex(), 1)
        dlg.back_button.click()
        self.qt.processEvents()
        self.assertEqual(dlg.quality_list.currentRow(), 3, "Back keeps the row the user picked")

    def test_the_playing_quality_is_marked_and_preselected(self):
        lo = self.site.cdn_origin + self.site.sign_query("/v/lo/index.m3u8")
        dlg = self.dialog([(self.site.master_url, self.capture())],
                          tab_playlists=[(self.site.master_url, 1), (lo, 2)])
        row = dlg.quality_list.currentRow()
        self.assertIn("500k", dlg.quality_combo.itemText(row))
        self.assertIn("playing", dlg.quality_list.item(row).text())

    def test_remember_makes_the_folder_the_video_location(self):
        # a checkbox under the location
        import json
        dlg = self.dialog([(self.site.master_url, self.capture())])
        self.assertEqual(dlg.remember_check.text(), "Remember this as the video location")
        self.assertFalse(dlg.remember_check.isChecked())
        mine = Path(self.work, "my videos")
        mine.mkdir()
        dlg.pick_current_quality()
        self.qt.processEvents()
        dlg.folder_edit.setText(str(mine))
        dlg.remember_check.setChecked(True)
        dlg.accept_with_current()
        self.assertEqual(dlg.result_data["out_dir"], str(mine))
        self.assertEqual(self.app.settings.category_dirs.get("Video"), str(mine))
        saved = json.loads(Path(self.work, "s.json").read_text())
        self.assertEqual(saved["category_dirs"]["Video"], str(mine), "not saved")

    def test_a_typed_home_folder_is_expanded(self):
        # "~/..." made a folder literally named "~" where Haulbay started
        from unittest import mock
        dlg = self.dialog([(self.site.master_url, self.capture())])
        dlg.pick_current_quality()
        self.qt.processEvents()
        here = os.getcwd()
        # Windows reads "~" from USERPROFILE, Linux from HOME
        with mock.patch.dict(os.environ, {"HOME": self.work, "USERPROFILE": self.work}):
            os.chdir(self.work)
            self.addCleanup(os.chdir, here)
            dlg.folder_edit.setText("~/typed")
            dlg.remember_check.setChecked(True)
            dlg.accept_with_current()
        mine = Path(self.work, "typed")    # as Path: Windows gives "<work>/typed" with a "/"
        self.assertEqual(Path(dlg.result_data["out_dir"]), mine)
        self.assertEqual(Path(self.app.settings.category_dirs.get("Video")), mine)
        self.assertFalse(Path(self.work, "~").exists())

    def test_unticked_remembers_nothing(self):
        dlg = self.dialog([(self.site.master_url, self.capture())])
        dlg.pick_current_quality()
        self.qt.processEvents()
        dlg.folder_edit.setText(self.work)
        dlg.accept_with_current()
        self.assertEqual(self.app.settings.category_dirs, {})

    def test_nothing_to_choose_opens_the_form_directly(self):
        lo = self.site.cdn_origin + self.site.sign_query("/v/lo/index.m3u8")
        dlg = self.dialog([(lo, self.capture())])
        self.assertFalse(dlg.on_quality_step())
        self.assertFalse(self.download_button(dlg).isHidden())


if __name__ == "__main__":
    unittest.main()
