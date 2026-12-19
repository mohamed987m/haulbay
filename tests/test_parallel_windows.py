"""Two downloads arriving at the same
moment get two windows side by side, answered in any order; a repeated
request raises the window already open. Real window classes."""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_file_jobs  # noqa: E402
from test_file_jobs import FileJobCase, setUpModule, tearDownModule  # noqa: E402,F401
from test_pipeline import wait_for  # noqa: E402


class ParallelWindowsTest(FileJobCase):
    window = test_file_jobs.FileWindowTest.window

    def mine(self, offer):
        if not getattr(self, "offers", None):     # review: no window outlives its test
            self.addCleanup(lambda: [w.reject() for w in self.open_file_windows()])
        self.offers = getattr(self, "offers", []) + [offer]
        return offer

    def offer(self, said):
        return self.mine(test_file_jobs.FileWindowTest.offer(self, said))

    def offer_of(self, path, said):
        from app.ipc.file_requests import FileOffer
        return self.mine(FileOffer(url=self.site.url(path), name="movie.mp4", answer=said.append))

    def open_file_windows(self):
        """This test's own windows (earlier tests may leave theirs), found by
        their offers: on Windows they have no owner."""
        from app.ui.file_dialog import FileDialog
        offers = getattr(self, "offers", [])
        return [w for w in self.qt.topLevelWidgets()
                if isinstance(w, FileDialog) and w.isVisible()
                and any(getattr(w, "haulbay_offer", None) is o for o in offers)]

    def watchdog(self):
        """Once each window ran its own event loop and blocked the
        test: close any window left open after a second so it never hangs."""
        from PySide6.QtCore import QTimer
        timer = QTimer()
        timer.timeout.connect(lambda: [w.reject() for w in self.open_file_windows()])
        timer.start(1000)
        self.addCleanup(timer.stop)
        return timer

    def test_two_offers_open_two_windows_answered_in_reverse_order(self):
        app, window = self.window()
        first_said, second_said = [], []
        self.watchdog()
        first, second = (self.offer_of("/f/movie.mp4", first_said),
                         self.offer_of("/f/small.bin", second_said))
        app.signals.file_requested.emit(first)
        app.signals.file_requested.emit(second)
        self.assertEqual(len(self.open_file_windows()), 2,
                         "both windows must be open side by side")
        by_offer = {id(w.haulbay_offer): w for w in self.open_file_windows()}
        shown = [by_offer[id(first)], by_offer[id(second)]]
        shown[1].accept_with(name="second.mp4")      # the second one first
        shown[0].reject()
        self.assertTrue(wait_for(lambda: (self.qt.processEvents(), not self.open_file_windows())[1], 5))
        jobs = [j for j in app.engine.jobs() if j.kind == "file"]
        self.assertEqual([j.filename_base for j in jobs], ["second.mp4"])
        self.assertEqual(first_said, [True], "Cancel cancels Firefox's copy, once")
        self.assertTrue(wait_for(lambda: (self.qt.processEvents(), second_said)[1], 15))
        self.assertEqual(second_said, [True], "its first request took it, once")
        self.assertEqual(window.open_window_count(), 0)

    def test_the_same_file_twice_raises_its_window_and_firefox_keeps_the_second(self):
        from PySide6.QtWidgets import QApplication
        app, window = self.window()
        self.watchdog()
        first_said, second_said = [], []
        app.signals.file_requested.emit(self.offer(first_said))
        app.signals.file_requested.emit(self.offer(second_said))     # the same address
        self.assertEqual(window.open_window_count(), 1)
        self.assertEqual(len(self.open_file_windows()), 1)
        self.assertEqual(second_said, [False], "the second copy stays with Firefox")
        self.assertIsNone(QApplication.activeModalWidget(), "no window blocks another")

    def test_quit_with_a_window_open_leaves_firefox_its_copy(self):
        app, window = self.window()
        said = []
        app.signals.file_requested.emit(self.offer(said))
        self.assertEqual(window.open_window_count(), 1)
        window.quit_app()      # the real Quit
        self.assertEqual(said, [False], "never cancelled by a quit")

    def test_a_browser_window_is_brought_to_the_front(self):
        """On Windows it opened behind the browser; after show()
        the window flow asks the platform to bring it forward."""
        from app.platform import foreground
        app, window = self.window()
        self.watchdog()
        with mock.patch.object(foreground, "to_front") as front:
            app.signals.file_requested.emit(self.offer([]))
        [dialog] = self.open_file_windows()
        front.assert_called_once_with(dialog)
        self.assertTrue(dialog.isVisible())

    def test_a_window_without_an_owner_goes_at_quit(self):
        """On Windows these windows have no owner (one owned by a
        minimized main window stays hidden). One still open at Quit is
        deleted then, not left for Python's shutdown after the QApplication
        (the Windows exit crash order); Firefox still keeps its copy."""
        import shiboken6
        from app.platform import foreground
        app, window = self.window()
        said = []
        with mock.patch.object(foreground, "owner", return_value=None):
            app.signals.file_requested.emit(self.offer(said))
        [dialog] = self.open_file_windows()
        self.assertIsNone(dialog.parent())
        window.quit_app()
        self.assertFalse(shiboken6.isValid(dialog))
        self.assertEqual(said, [False], "never cancelled by a quit")

    def test_a_browser_window_has_no_owner_on_any_system(self):
        """A Linux hand test: with Haulbay minimized the window a
        browser click opened stayed hidden, as on Windows (it hid with its
        minimized owner). No owner on Linux either."""
        import shiboken6
        app, window = self.window()
        said = []
        app.signals.file_requested.emit(self.offer(said))
        [dialog] = self.open_file_windows()
        self.assertIsNone(dialog.parent())
        window.quit_app()
        self.assertFalse(shiboken6.isValid(dialog))

    def test_the_last_resume_window_without_an_owner_goes_at_quit(self):
        """Review: the window keeps the last Continue window (a test hook)
        after it closed; with no owner it would outlive the QApplication."""
        import shiboken6
        from PySide6.QtWidgets import QDialog
        app, window = self.window()
        last = QDialog()
        setattr(window, "_last_resume_dialog", last)
        window.quit_app()
        self.assertFalse(shiboken6.isValid(last))
        self.assertIsNone(window.last_resume_dialog)

if __name__ == "__main__":
    unittest.main()
