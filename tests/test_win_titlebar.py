"""The title bar
follows the theme on Windows. The theme sets every open window's title bar
dark or light when it applies a theme, and a window that gets the focus
later too; on Windows that is DWM attribute 20 (19 on older Windows 10),
on Linux the desktop draws the title bar and nothing is called."""

import os
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from app.platform import titlebar  # noqa: E402
from app.platform.windows import titlebar as wtitle, winapi as w  # noqa: E402
from app.ui import theme  # noqa: E402
from tests.platform_skips import linux_only  # noqa: E402


class WindowsTitleBarTest(unittest.TestCase):
    def window(self):
        return SimpleNamespace(winId=lambda: 4242)

    def test_dark_and_light_set_the_dwm_dark_mode_attribute(self):
        with mock.patch.object(w, "set_window_attribute", return_value=True) as dwm:
            wtitle.set_dark(self.window(), True)
            wtitle.set_dark(self.window(), False)
        self.assertEqual(dwm.call_args_list, [mock.call(4242, 20, 1), mock.call(4242, 20, 0)])

    def test_older_windows_10_gets_attribute_19(self):
        with mock.patch.object(w, "set_window_attribute", side_effect=[False, True]) as dwm:
            wtitle.set_dark(self.window(), True)
        self.assertEqual(dwm.call_args_list, [mock.call(4242, 20, 1), mock.call(4242, 19, 1)])

    @linux_only("the Linux seam: on Windows set_dark is the DWM call")
    def test_linux_calls_nothing(self):
        with mock.patch.object(w, "set_window_attribute") as dwm:
            self.assertIsNone(titlebar.set_dark(self.window(), True))
        dwm.assert_not_called()


class ThemeSetsTheTitleBarTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        saved = self.qt.palette()
        self.addCleanup(self.qt.setPalette, saved)
        self.addCleanup(self.qt.styleHints().unsetColorScheme)
        self.widget = QWidget()
        self.widget.show()
        self.qt.processEvents()
        self.addCleanup(self.widget.close)
        patcher = mock.patch.object(theme.titlebar, "set_dark")
        self.set_dark = patcher.start()
        self.addCleanup(patcher.stop)

    def calls_for(self, window):
        return [c.args[1] for c in self.set_dark.call_args_list if c.args[0] is window]

    def test_every_open_window_follows_the_applied_theme(self):
        window = self.widget.windowHandle()
        theme.apply(theme.DARK)
        theme.apply(theme.LIGHT)
        self.assertEqual(self.calls_for(window), [True, False])

    def test_a_window_that_gets_the_focus_later_follows_the_theme(self):
        theme.apply(theme.DARK)
        self.set_dark.reset_mock()
        window = self.widget.windowHandle()
        self.qt.focusWindowChanged.emit(window)
        self.assertEqual(self.calls_for(window), [True])
        self.qt.focusWindowChanged.emit(None)     # no window has the focus: nothing to set
        self.assertEqual(len(self.set_dark.call_args_list), 1)

    def test_a_failing_title_bar_call_never_stops_the_theme(self):
        # review: a missing DWM function or a refused call must not abort apply()
        self.set_dark.side_effect = OSError(126, "the module was not found")
        with self.assertLogs("haulbay", "WARNING") as logs:
            theme.apply(theme.DARK)
        self.assertEqual(self.qt.palette().color(self.qt.palette().ColorRole.Base).name(),
                         theme.PALETTES[theme.DARK]["Base"])
        self.assertIn("OSError", "\n".join(logs.output))


class WinapiAttributeTest(unittest.TestCase):
    def test_the_value_goes_as_four_bytes_and_zero_means_done(self):
        seen = []

        def dwm(hwnd, attribute, value, size):
            seen.append((hwnd, attribute, value.contents.value, size))
            return 0 if attribute == 20 else -2147024809     # E_INVALIDARG

        with mock.patch.object(w, "api", return_value=SimpleNamespace(DwmSetWindowAttribute=dwm)):
            self.assertTrue(w.set_window_attribute(4242, 20, 1))
            self.assertFalse(w.set_window_attribute(4242, 19, 0))
        self.assertEqual(seen, [(4242, 20, 1, 4), (4242, 19, 0, 4)])


if __name__ == "__main__":
    unittest.main()
