"""The countdown before
Haulbay closes or shuts the computer down (30 s, a bar
running down, on top of every window, never taking the keyboard). The real dialog, offscreen;
`tick()` is the one-second step its timer runs."""

import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QDialog  # noqa: E402

from app.ui.countdown_dialog import CountdownDialog  # noqa: E402


class CountdownTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def dialog(self, choice, seconds=None):
        d = (CountdownDialog(choice, "Night") if seconds is None
             else CountdownDialog(choice, "Night", seconds))
        self.addCleanup(d.deleteLater)
        return d

    def test_it_counts_down_then_goes_ahead(self):
        d = self.dialog("quit", seconds=3)
        self.assertIn("Haulbay will close in 3 s", d.message.text())
        d.tick()
        self.assertIn("in 2 s", d.message.text())
        d.tick()
        d.tick()
        self.assertEqual(d.result(), QDialog.Accepted)

    def test_now_goes_ahead_cancel_does_not(self):
        d = self.dialog("shutdown")
        self.assertIn("The computer will shut down in 30 s", d.message.text())
        self.assertEqual(d.now_button.text(), "Shut down now")
        d.now_button.click()
        self.assertEqual(d.result(), QDialog.Accepted)
        d2 = self.dialog("quit")
        self.assertEqual(d2.now_button.text(), "Close now")
        d2.cancel_button.click()
        self.assertEqual(d2.result(), QDialog.Rejected)

    def test_a_typed_space_or_enter_never_shuts_down(self):
        # review: a compositor may ignore "show without activating";
        # the keyboard then lands on Cancel, never on "Shut down now"
        from PySide6.QtCore import QEvent
        from PySide6.QtGui import QKeyEvent
        for key, text in ((Qt.Key_Space, " "), (Qt.Key_Return, "\r")):
            d = self.dialog("shutdown")
            d.show()
            self.qt.processEvents()
            self.assertIs(d.focusWidget(), d.cancel_button)
            for kind in (QEvent.KeyPress, QEvent.KeyRelease):
                self.qt.sendEvent(d.focusWidget(), QKeyEvent(kind, key, Qt.NoModifier, text))
            self.qt.processEvents()
            self.assertNotEqual(d.result(), QDialog.Accepted, key)

    def test_it_stays_on_top_without_taking_the_keyboard(self):
        # above every window (X11, Windows; Wayland has no way), and
        # shown without taking the keyboard so typing elsewhere goes on there;
        # Enter and Esc mean Cancel
        d = self.dialog("shutdown")
        self.assertTrue(d.windowFlags() & Qt.WindowStaysOnTopHint)
        self.assertTrue(d.testAttribute(Qt.WA_ShowWithoutActivating))
        self.assertFalse(d.windowFlags() & Qt.WindowDoesNotAcceptFocus)
        self.assertTrue(d.cancel_button.isDefault())
        self.assertFalse(d.now_button.isDefault() or d.now_button.autoDefault())

    def test_the_bar_runs_down_and_the_words_say_downloads_complete(self):
        d = self.dialog("shutdown", seconds=3)
        self.assertEqual(d.windowTitle(), "Downloads complete")
        self.assertEqual(d.headline.text(), "Shutting down in 3 s")
        self.assertIn("Downloads complete.", d.message.text())
        self.assertIn("Save your work in other programs", d.message.text())
        self.assertEqual((d.bar.maximum(), d.bar.value()), (3, 3))
        d.tick()
        self.assertEqual(d.bar.value(), 2)
        self.assertEqual(d.headline.text(), "Shutting down in 2 s")
        q = self.dialog("quit", seconds=3)
        self.assertEqual(q.headline.text(), "Closing Haulbay in 3 s")


if __name__ == "__main__":
    unittest.main()
