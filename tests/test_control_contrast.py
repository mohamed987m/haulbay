"""Check boxes, radio buttons, spin boxes, combo
boxes and text fields show their shape in the light AND the dark theme.

Each control is rendered offscreen (QWidget.grab) unchecked, checked and
disabled, and its border ring is measured from the pixels: the indicator
rectangle the style reports (QStyle sub-element rect) for check boxes and
radio buttons, the widget's own outline for the fields. The most visible
ring pixel must reach 3:1 against the background next to the control
(2:1 when disabled, which may be dimmer but must keep its shape).
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from layout_check import settle  # noqa: E402

from PySide6.QtCore import QRect, Qt  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QCheckBox, QComboBox, QHBoxLayout, QLineEdit, QRadioButton,
    QSpinBox, QStyle, QStyleOptionButton, QTableWidget, QTableWidgetItem, QWidget,
)

from app.ui import theme  # noqa: E402

RING = 3          # px of the outline that are measured
ENABLED_MIN = 3.0
DISABLED_MIN = 2.0


def _ring_pixels(image, rect: QRect):
    for y in range(rect.top(), rect.bottom() + 1):
        for x in range(rect.left(), rect.right() + 1):
            inner = (rect.left() + RING <= x <= rect.right() - RING
                     and rect.top() + RING <= y <= rect.bottom() - RING)
            if not inner and 0 <= x < image.width() and 0 <= y < image.height():
                yield image.pixelColor(x, y)


class ThemedCase(unittest.TestCase):
    """Applies a theme per test and puts the palette back afterwards."""

    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.saved_palette = self.qt.palette()
        self.had_manager = theme.manager() is not None

    def tearDown(self):
        self.qt.styleHints().unsetColorScheme()
        self.qt.setPalette(self.saved_palette)
        if not self.had_manager and theme.manager() is not None:
            leftover = theme.manager()
            leftover.setParent(None)
            leftover.deleteLater()


class ControlContrastTest(ThemedCase):
    def _controls(self):
        unchecked_box, checked_box = QCheckBox(), QCheckBox()
        unchecked_radio, checked_radio = QRadioButton(), QRadioButton()
        checked_box.setChecked(True)
        checked_radio.setChecked(True)
        spin, combo, edit = QSpinBox(), QComboBox(), QLineEdit()
        combo.addItems(["4", "8"])
        spin.setSuffix(" hours")
        return {
            "check box unchecked": unchecked_box, "check box checked": checked_box,
            "radio unchecked": unchecked_radio, "radio checked": checked_radio,
            "spin box": spin, "combo box": combo, "text field": edit,
        }

    def _indicator(self, widget) -> QRect:
        if isinstance(widget, (QCheckBox, QRadioButton)):
            opt = QStyleOptionButton()
            widget.initStyleOption(opt)
            element = (QStyle.SE_CheckBoxIndicator if isinstance(widget, QCheckBox)
                       else QStyle.SE_RadioButtonIndicator)
            return widget.style().subElementRect(element, opt, widget)
        return widget.rect()

    def _measure(self, mode, enabled):
        theme.apply(mode)
        host = QWidget()
        row = QHBoxLayout(host)
        row.setContentsMargins(12, 12, 12, 12)
        row.setSpacing(16)
        controls = self._controls()
        for control in controls.values():
            control.setEnabled(enabled)
            row.addWidget(control)
        host.show()
        settle(self.qt)
        image = host.grab().toImage()
        background = image.pixelColor(2, 2).name()
        results = {}
        for name, control in controls.items():
            local = self._indicator(control)
            rect = QRect(control.mapTo(host, local.topLeft()), local.size())
            best = max(theme.contrast_ratio(c.name(), background)
                       for c in _ring_pixels(image, rect))
            results[name] = best
        host.hide()
        host.deleteLater()
        settle(self.qt, 2)
        return results

    def test_every_control_shows_its_shape_in_both_themes(self):
        faults = []
        for mode in (theme.LIGHT, theme.DARK):
            for enabled in (True, False):
                floor = ENABLED_MIN if enabled else DISABLED_MIN
                for name, ratio in self._measure(mode, enabled).items():
                    if ratio < floor:
                        faults.append(f"{mode} {name}{'' if enabled else ' (disabled)'}: "
                                      f"{ratio:.2f}:1, needs {floor}:1")
        self.assertEqual(faults, [], "controls hard to see:\n" + "\n".join(faults))

    def test_the_border_colours_meet_the_contrast_on_every_background(self):
        # the colours themselves, against what a control sits on
        for mode in (theme.LIGHT, theme.DARK):
            pal = theme.PALETTES[mode]
            for bg in (pal["Window"], pal["Base"], pal["Button"]):
                self.assertGreaterEqual(theme.contrast_ratio(
                    theme.BORDERS[mode]["normal"], bg), ENABLED_MIN, (mode, bg))
                self.assertGreaterEqual(theme.contrast_ratio(
                    theme.BORDERS[mode]["disabled"], bg), DISABLED_MIN, (mode, bg))



class SelectedRowTest(ThemedCase):
    """A selected row keeps its text readable in
    both themes (4.5:1 against the row's own colour, from the pixels)."""

    def _selected_text_contrast(self, mode):
        theme.apply(mode)
        table = QTableWidget(2, 1)
        table.resize(360, 120)
        for row in range(2):
            table.setItem(row, 0, QTableWidgetItem("A finished download, 21 MiB"))
        table.selectRow(0)
        table.show()
        settle(self.qt)
        image = table.viewport().grab().toImage()
        cell = table.visualItemRect(table.item(0, 0))
        background = image.pixelColor(cell.right() - 2, cell.center().y()).name()
        best = max(theme.contrast_ratio(image.pixelColor(x, y).name(), background)
                   for y in range(cell.top(), cell.bottom() + 1)
                   for x in range(cell.left(), cell.right() + 1))
        table.hide()
        table.deleteLater()
        settle(self.qt, 2)
        return background, best

    def test_selected_row_text_is_readable_in_both_themes(self):
        for mode in (theme.LIGHT, theme.DARK):
            background, best = self._selected_text_contrast(mode)
            # the row is the palette's Highlight (Fusion may shade it by one step)
            self.assertLess(theme.contrast_ratio(background, theme.PALETTES[mode]["Highlight"]),
                            1.05, f"{mode}: the row is {background}")
            self.assertGreaterEqual(best, 4.5, f"{mode}: selected text {best:.2f}:1")


class CheckMarkTest(ThemedCase):
    """A checked box shows an X in the
    theme's mark colour on every system (white on dark, black on light), a
    partly checked one a dash, an unchecked one nothing. Measured from the
    pixels inside the box's outline: an X marks all four corners, a tick
    (the base style's own mark) does not."""

    def _quadrants(self, mode, state):
        theme.apply(mode)
        host = QWidget()
        row = QHBoxLayout(host)
        row.setContentsMargins(12, 12, 12, 12)
        box = QCheckBox()
        box.setTristate(state == Qt.PartiallyChecked)
        box.setCheckState(state)
        row.addWidget(box)
        host.show()
        settle(self.qt)
        image = host.grab().toImage()
        opt = QStyleOptionButton()
        box.initStyleOption(opt)
        local = box.style().subElementRect(QStyle.SE_CheckBoxIndicator, opt, box)
        rect = QRect(box.mapTo(host, local.topLeft()), local.size())
        mark = theme.CHECK_MARK[mode]["normal"]
        inner = rect.adjusted(RING, RING, -RING, -RING)
        cx, cy = inner.center().x(), inner.center().y()
        found = {"top left": 0, "top right": 0, "bottom left": 0, "bottom right": 0, "middle": 0}
        for y in range(inner.top(), inner.bottom() + 1):
            for x in range(inner.left(), inner.right() + 1):
                if theme.contrast_ratio(image.pixelColor(x, y).name(), mark) >= 1.3:
                    continue
                if abs(y - cy) <= 1:
                    found["middle"] += 1
                else:
                    found[("top" if y < cy else "bottom") + (" left" if x < cx else " right")] += 1
        host.hide()
        host.deleteLater()
        settle(self.qt, 2)
        return found

    def test_checked_is_an_x_unchecked_is_empty_in_both_themes(self):
        for mode in (theme.LIGHT, theme.DARK):
            checked = self._quadrants(mode, Qt.Checked)
            for corner in ("top left", "top right", "bottom left", "bottom right"):
                self.assertGreater(checked[corner], 0, f"{mode}: no X in the {corner}: {checked}")
            self.assertEqual(sum(self._quadrants(mode, Qt.Unchecked).values()), 0, mode)

    def test_a_box_drawn_without_its_widget_looks_the_same(self):
        # review: the box follows the option it is given (pressed,
        # disabled, no widget): never the base style's own tick under the X
        from PySide6.QtGui import QImage, QPainter
        for mode in (theme.LIGHT, theme.DARK):
            theme.apply(mode)
            for enabled in (True, False):
                box = QCheckBox()
                box.setChecked(True)
                box.setEnabled(not enabled)       # the widget says the opposite
                opt = QStyleOptionButton()
                box.initStyleOption(opt)
                opt.state = (opt.state | QStyle.State_Enabled) if enabled else \
                    (opt.state & ~QStyle.State_Enabled)
                local = box.style().subElementRect(QStyle.SE_CheckBoxIndicator, opt, box)
                opt.rect = QRect(0, 0, local.width(), local.height())
                images = []
                for widget in (box, None):
                    image = QImage(opt.rect.size(), QImage.Format_ARGB32)
                    image.fill(0)
                    painter = QPainter(image)
                    self.qt.style().drawPrimitive(QStyle.PE_IndicatorCheckBox, opt, painter, widget)
                    painter.end()
                    images.append(image)
                self.assertEqual(images[0], images[1], f"{mode} enabled={enabled}")
                box.deleteLater()

    def test_partly_checked_is_a_dash(self):
        for mode in (theme.LIGHT, theme.DARK):
            partly = self._quadrants(mode, Qt.PartiallyChecked)
            self.assertGreater(partly["middle"], 0, f"{mode}: {partly}")
            self.assertEqual(partly["top left"] + partly["top right"], 0, f"{mode}: {partly}")


if __name__ == "__main__":
    unittest.main()
