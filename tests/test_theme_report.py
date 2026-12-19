"""The colour
report run by hand on Windows writes, for Light and Dark, the platform,
the style, every widget's selection colours in the three palette groups and
a picture of each selection with its measured contrast."""

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication  # noqa: E402

from app.ui import theme  # noqa: E402
from tools import theme_report  # noqa: E402


class ThemeReportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.out = Path(tempfile.mkdtemp(prefix="sg-theme-report-"))
        self.addCleanup(shutil.rmtree, self.out, True)
        saved = self.qt.palette()
        self.addCleanup(self.qt.setPalette, saved)
        self.addCleanup(self.qt.styleHints().unsetColorScheme)

    def test_both_themes_are_reported_with_pictures_and_contrast(self):
        self.assertEqual(theme_report.main([str(self.out)]), 0)
        text = (self.out / "report.txt").read_text(encoding="utf-8")
        for needed in ("platform:", "style:", "Qt:", "scheme:"):
            self.assertIn(needed, text)
        for mode in (theme.LIGHT, theme.DARK):
            self.assertIn(f"== {mode} ==", text)
            for widget in theme_report.WIDGETS:
                self.assertIn(f"{mode} {widget}", text)
                self.assertTrue((self.out / f"{mode}-{widget}.png").is_file(), widget)
            for group in ("Active", "Inactive", "Disabled"):
                self.assertIn(f"{group}: Highlight", text)
        # on Linux every measured selection is readable (the Windows run is the question)
        for line in text.splitlines():
            if "contrast " in line and "not drawn" not in line:
                ratio = float(line.rsplit("contrast ", 1)[1].split(":")[0])
                self.assertGreaterEqual(ratio, 4.5, line)

    def test_a_missing_folder_argument_says_how_to_run_it(self):
        self.assertEqual(theme_report.main([]), 2)


if __name__ == "__main__":
    unittest.main()
