""""Add link" takes any address.
A file link opens the Download file window; a playlist address (HLS or
DASH) opens the Download window for that stream itself; a page is searched
for a playlist link; a page without one says so. Real window classes,
localhost fixture only."""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_file_jobs  # noqa: E402
from test_file_jobs import FileJobCase, setUpModule, tearDownModule  # noqa: E402,F401
from test_pipeline import wait_for  # noqa: E402

PLAYLIST = b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=800000\nlow.m3u8\n"
MPD = (b'<?xml version="1.0"?>\n<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" '
       b'type="static" mediaPresentationDuration="PT10S"></MPD>\n')


class AddLinkTest(FileJobCase):
    window = test_file_jobs.FileWindowTest.window

    def setUp(self):
        # review: the page reader (yt-dlp) is not part of these tests; it has its own
        patcher = mock.patch("app.hls.page_reader.read", return_value=None)
        patcher.start()
        self.addCleanup(patcher.stop)
        super().setUp()
        self.site.put("master.m3u8", PLAYLIST)
        self.site.put("clip.mpd", MPD)
        self.site.put("with.html", b"<html><title>A page</title><script>var u = '"
                      + self.site.url("/f/master.m3u8").encode() + b"';</script></html>")
        self.site.put("without.html", b"<html><title>Nothing</title><p>text</p></html>")

    titles: list = []

    def opened(self, address, from_browser=False, said=None):
        """What "Add link" opened for `address`: ("file", name) or
        ("stream", [playlist addresses]) or ("none", message title)."""
        from app.ui import main_window as mw
        from app.ui.file_dialog import FileDialog
        app, window = self.window()
        seen = []
        real = mw.DownloadDialog

        def recorded(app_, title, streams, *a, **k):
            # a plain function; the dialog class is not patched or subclassed
            # (patching its show() segfaulted PySide 6.10 in connect())
            seen.append(("stream", [u for u, _c in streams]))
            self.titles.append(title)
            return real(app_, title, streams, *a, **k)

        def file_shown(dialog):
            seen.append(("file", dialog.name_edit.text()))

        info = mock.patch.object(mw.QMessageBox, "information",
                                 side_effect=lambda *a, **k: seen.append(("none", a[1])))
        tray = mock.patch.object(window, "tray_show_message",     # said: the tray messages
                                 side_effect=lambda title, text: (said if said is not None else []).append(
                                     (title, text)))
        with tray, mock.patch.object(mw, "DownloadDialog", recorded), \
                mock.patch.object(FileDialog, "show", file_shown), info:
            if from_browser:      # the page's button
                app.signals.page_requested.emit(address)
            else:
                window.add_link(address)
            self.assertTrue(wait_for(lambda: (self.qt.processEvents(), bool(seen))[1], 15),
                            f"nothing opened for {address}")
        # by type, not by parent: on Windows these windows have no owner
        for dialog in [w for w in self.qt.topLevelWidgets() if isinstance(w, real)]:
            dialog.reject()
        return seen[0]

    def test_a_page_from_the_browser_says_it_is_being_read(self):
        # Windows test 6: the window is often hidden while the page is read
        shown = []
        self.opened(self.site.url("/f/with.html"), from_browser=True, said=shown)
        from app.hls import page_reader
        limit = f"up to {page_reader.TIMEOUT:.0f} s"     # the window says the reader's own limit
        self.assertTrue(any(t == "Reading the page" and limit in m for t, m in shown), shown)

    def test_a_file_link_opens_the_file_window(self):
        self.assertEqual(self.opened(self.site.url("/f/movie.mp4")), ("file", "movie.mp4"))

    def test_a_playlist_address_opens_the_download_window_for_it(self):
        url = self.site.url("/f/master.m3u8")
        self.assertEqual(self.opened(url), ("stream", [url]))

    def test_a_token_in_a_playlist_address_never_reaches_the_title(self):
        # review Q4 (critical): the title becomes the job's title and file name
        self.titles = []
        url = self.site.url("/f/master.m3u8") + "?token=SECRET123"
        self.assertEqual(self.opened(url)[0], "stream")
        self.assertEqual(self.titles, ["master.m3u8"])

    def test_an_unexpected_error_is_told_in_plain_words(self):
        # the probe thread died silently (a traceback, no answer)
        from app import file_jobs
        from app.ui import main_window as mw
        _app, window = self.window()
        told = []
        with mock.patch.object(file_jobs, "look_at",
                               side_effect=RuntimeError("boom ?token=SECRET123")), \
                mock.patch.object(mw.QMessageBox, "critical",
                                  side_effect=lambda *a, **k: told.append(a[1:3])):
            window.add_link(self.site.url("/f/x.bin"))
            self.assertTrue(wait_for(lambda: (self.qt.processEvents(), bool(told))[1], 10))
        self.assertEqual(told[0][0], "Cannot read that page")
        self.assertNotIn("SECRET123", told[0][1])

    def test_a_dash_manifest_address_opens_the_download_window_for_it(self):
        url = self.site.url("/f/clip.mpd")
        self.assertEqual(self.opened(url), ("stream", [url]))

    def test_a_page_with_a_playlist_link_is_searched(self):
        self.assertEqual(self.opened(self.site.url("/f/with.html")),
                         ("stream", [self.site.url("/f/master.m3u8")]))

    def test_a_refused_file_link_says_so_and_is_not_searched_as_a_page(self):
        # it said "No HLS playlist was found in the page"
        from app.ui import main_window as mw
        _app, window = self.window()
        told = []
        self.site.requests.clear()
        with mock.patch.object(mw.QMessageBox, "critical",
                               side_effect=lambda *a, **k: told.append(a[1:3])), \
                mock.patch.object(mw.QMessageBox, "information",
                                  side_effect=lambda *a, **k: told.append(a[1:3])):
            window.add_link(self.site.url("/refused/movie.mp4"))
            self.assertTrue(wait_for(lambda: (self.qt.processEvents(), bool(told))[1], 10))
        title, text = told[0]
        self.assertIn("the site refused this link", text.lower())
        self.assertIn("Download with Haulbay", text)
        self.assertNotIn("HLS playlist", text)
        # one probe; a page search would have read the address again
        self.assertEqual([r.path for r in self.site.requests
                          if r.path.startswith("/refused/")], ["/refused/movie.mp4"])

    def test_a_file_that_refuses_a_range_is_still_a_file(self):
        self.assertEqual(self.opened(self.site.url("/badrange/movie.mp4")),
                         ("file", "movie.mp4"))

    def test_a_page_sent_by_the_browser_takes_the_add_link_path(self):
        self.assertEqual(self.opened(self.site.url("/f/with.html"), from_browser=True),
                         ("stream", [self.site.url("/f/master.m3u8")]))

    def test_one_page_is_read_at_a_time(self):
        # review: repeated page.open messages never start parallel readings
        import threading
        import time
        from app.ui import main_window as mw
        _app, window = self.window()
        calls, gate = [], threading.Event()

        def slow(url, timeout=None):      # Windows test 6: the reader gets the time left
            calls.append(url)
            gate.wait(10)
            return None
        with mock.patch("app.hls.page_reader.read", side_effect=slow), \
                mock.patch.object(mw.QMessageBox, "information") as told:
            url = self.site.url("/f/without.html")
            for _ in range(3):
                window.add_link(url)
            time.sleep(0.5)
            gate.set()
            wait_for(lambda: (self.qt.processEvents(), told.called)[1], 15)
            window.add_link(url)          # free again once the first one answered
            wait_for(lambda: (self.qt.processEvents(), told.call_count == 2)[1], 15)
        self.assertEqual(len(calls), 2, calls)
        self.assertEqual(told.call_count, 2)

    def test_a_page_without_a_playlist_says_so(self):
        kind, title = self.opened(self.site.url("/f/without.html"))
        self.assertEqual((kind, title), ("none", "No stream link on that page"))

    def test_the_address_line_is_gone_and_add_link_is_there(self):
        from PySide6.QtWidgets import QPushButton
        _app, window = self.window()
        self.assertFalse(hasattr(window, "url_edit"))
        labels = [b.text() for b in window.findChildren(QPushButton)]
        self.assertIn("&Add link", labels)
        self.assertNotIn("&Find video", labels)


class PageSearchTokenTest(FileJobCase):
    def test_no_token_in_the_title_or_the_error_of_a_page_search(self):
        # review Q4 (critical): Add link sends any typed address here
        from app.hls import page
        self.site.put("untitled.html", b"<html><p>no title</p></html>")
        reader = mock.patch("app.hls.page_reader.read", return_value=None)   # its own tests
        reader.start()
        self.addCleanup(reader.stop)
        found = page.find_streams(self.site.url("/f/untitled.html") + "?token=SECRET123")
        self.assertNotIn("SECRET123", found["title"])
        failed = page.find_streams("http://127.0.0.1:1/x?token=SECRET123")
        self.assertTrue(failed["error"])
        self.assertNotIn("SECRET123", failed["error"] + failed["title"])


class LookAtTest(FileJobCase):
    def test_a_playlist_address_is_a_stream_not_nothing(self):
        # before Q4 a playlist address gave None and the page search
        # then looked for playlist links INSIDE the playlist (nothing found)
        from app import file_jobs
        self.site.put("master.m3u8", PLAYLIST)
        self.assertEqual(file_jobs.look_at(self.site.url("/f/master.m3u8")),
                         {"manifest": "HLS playlist"})



class PageReadCapTest(unittest.TestCase):
    """"Find video" read a whole answer into memory;
    a large file link could fill it. Only the first few MB are read now."""

    def test_an_endless_answer_is_read_only_up_to_the_cap(self):
        from unittest import mock

        from app.hls import page

        class Endless:
            encoding = "utf-8"
            read = 0

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def close(self):
                pass

            @property
            def text(self):
                raise AssertionError("the whole body was read")

            def iter_content(self, size):
                yield b"<title>Show</title> https://cdn.test/v/master.m3u8 "
                while True:
                    Endless.read += size
                    yield b"x" * size
        with mock.patch("requests.get", return_value=Endless()):
            got = page.find_streams("https://page.test/watch")
        self.assertEqual((got["error"], got["streams"]), ("", ["https://cdn.test/v/master.m3u8"]))
        self.assertLess(Endless.read, 16 * 1024 * 1024)

if __name__ == "__main__":
    unittest.main()
