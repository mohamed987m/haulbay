"""The Progress cell's bar fills from the LEFT edge
to the right in proportion to the progress, over the bar's full inner
height (user report: a thin strip along the bottom with "25%" above it),
left to right even under a right-to-left desktop, and its percent text is
readable over the filled and the unfilled part in both themes.

The delegate is painted offscreen into an image and the pixels are read:
each pixel is "fill" or "groove", whichever reference colour it is nearer
(the references are sampled from the 100 % and 0 % bars)."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import QRect, Qt  # noqa: E402
from PySide6.QtGui import QColor, QImage, QPainter, QPalette, QStandardItem, QStandardItemModel  # noqa: E402
from PySide6.QtWidgets import QApplication, QStyleOptionViewItem, QTableView  # noqa: E402

from app.ui import theme  # noqa: E402
from app.ui.jobs_model import PROGRESS_ROLE, ProgressDelegate  # noqa: E402

CELLS = ((100, 24), (100, 40))
VALUES = (0, 25, 50, 100)
MIN_TEXT_CONTRAST = 4.5


def _dist(a: QColor, b: QColor) -> int:
    return abs(a.red() - b.red()) + abs(a.green() - b.green()) + abs(a.blue() - b.blue())


class ProgressPaintTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])
        cls.view = QTableView()
        cls.model = QStandardItemModel(1, 1)
        cls.model.setItem(0, 0, QStandardItem())
        cls.view.setModel(cls.model)
        cls.delegate = ProgressDelegate(cls.view)

    def tearDown(self):
        theme.apply(theme.LIGHT)
        self.view.setLayoutDirection(Qt.LeftToRight)

    def render(self, value, size):
        self.model.item(0, 0).setData(value, PROGRESS_ROLE)
        w, h = size
        image = QImage(w, h, QImage.Format_RGB32)
        image.fill(self.view.palette().color(QPalette.Base))
        option = QStyleOptionViewItem()
        option.initFrom(self.view.viewport())
        option.rect = QRect(0, 0, w, h)
        option.widget = self.view
        painter = QPainter(image)
        self.delegate.paint(painter, option, self.model.index(0, 0))
        painter.end()
        return image

    def bar_box(self, size):
        """The bar's inner box: where the 100 % bar differs from the cell,
        less its 1 px frame."""
        image = self.render(100, size)
        base = self.view.palette().color(QPalette.Base)
        w, h = size
        xs, ys = [], []
        for y in range(h):
            for x in range(w):
                if _dist(image.pixelColor(x, y), base) > 60:
                    xs.append(x)
                    ys.append(y)
        return min(xs) + 1, max(xs) - 1, min(ys) + 1, max(ys) - 1

    def is_fill(self, image, x, y, fill, groove):
        c = image.pixelColor(x, y)
        return _dist(c, fill) < _dist(c, groove) and _dist(c, fill) < 90

    def check(self, mode, direction):
        theme.apply(mode)
        self.view.setLayoutDirection(direction)
        self.qt.processEvents()          # the palette reaches the view
        problems = []
        for size in CELLS:
            x0, x1, y0, y1 = self.bar_box(size)
            mid = (y0 + y1) // 2
            # references away from the centred text
            fill = self.render(100, size).pixelColor(x0 + 4, mid)
            groove = self.render(0, size).pixelColor(x0 + 4, mid)
            if _dist(fill, groove) < 60:
                problems.append(f"{mode} {size}: fill and groove look the same")
                continue
            inner_w, inner_h = x1 - x0 + 1, y1 - y0 + 1
            centre = (x0 + x1) / 2
            for value in VALUES:
                image = self.render(value, size)
                half = self.view.fontMetrics().horizontalAdvance(f"{value}%") / 2 + 3
                text = range(int(centre - half) - x0, int(centre + half) - x0 + 2)
                filled = [sum(self.is_fill(image, x, y, fill, groove)
                              for y in range(y0, y1 + 1)) for x in range(x0, x1 + 1)]
                want = round(inner_w * value / 100)
                tag = f"{mode} {'rtl' if direction == Qt.RightToLeft else 'ltr'} {size} {value}%"
                wrong = [i for i, n in enumerate(filled)
                         if i not in text and abs(i - want) > 2
                         and (n * 2 >= inner_h) != (i < want)]
                if wrong:
                    problems.append(f"{tag}: columns {wrong[:4]}..{wrong[-2:]} "
                                    f"({len(wrong)}) wrong, want 0..{want - 1} filled "
                                    f"of {inner_w}")
                    continue
                if want > 3 and min(filled[:3]) < inner_h - 2:
                    problems.append(f"{tag}: fill {min(filled[:3])} px high of {inner_h}")
            palette = self.view.palette()
            text = palette.color(QPalette.Text).name()
            on_fill = theme.progress_fill(palette)["text"]
            for name, a, b in (("text on groove", text, groove.name()),
                               ("text on fill", on_fill, fill.name())):
                ratio = theme.contrast_ratio(a, b)
                if ratio < MIN_TEXT_CONTRAST:
                    problems.append(f"{mode} {size}: {name} {ratio:.2f}:1")
        return problems

    def test_light_left_to_right(self):
        problems = self.check(theme.LIGHT, Qt.LeftToRight)
        self.assertEqual(problems, [], "\n".join(problems))

    def test_dark_left_to_right(self):
        problems = self.check(theme.DARK, Qt.LeftToRight)
        self.assertEqual(problems, [], "\n".join(problems))

    def test_light_right_to_left_desktop(self):
        problems = self.check(theme.LIGHT, Qt.RightToLeft)
        self.assertEqual(problems, [], "\n".join(problems))

    def test_dark_right_to_left_desktop(self):
        problems = self.check(theme.DARK, Qt.RightToLeft)
        self.assertEqual(problems, [], "\n".join(problems))


if __name__ == "__main__":
    unittest.main()
