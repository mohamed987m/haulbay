"""Layout helpers: every line gets its space.

- `ELIDED_PROPERTY` marks a label that is shortened with "..." on purpose;
  the clipping detector (tests/layout_check.py) measures it for height only.
- `form(parent)`: a form whose rows put the label above the control when
  they do not fit side by side, and whose fields take the spare width.
- `FitContent` + `VerticalScrollArea`: scrolling content that gets the
  height its wrapped notes need at the current width (a QScrollArea does
  not ask its content for height-for-width by itself), never scrolls
  sideways, and makes the window at least as wide as the widest row.
- `fit_min_size` / `fit_main_min_size`, called from a window's own
  `event()` on `FIT_EVENTS`: its minimum width follows its content (never
  below a floor) and its minimum height follows the height its layout
  needs at the current width, so dragging it smaller never cuts a wrapped
  note; recomputed on font, style and layout changes.
- `default_size(window, fraction)`: the content's height at the default
  width, capped at `fraction` of the screen's available height.
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QSize, Qt
from PySide6.QtWidgets import QFormLayout, QFrame, QScrollArea, QSizePolicy, QWidget

ELIDED_PROPERTY = "haulbay_elided"
SCREEN_FRACTION = 0.85


def form(parent=None) -> QFormLayout:
    layout = QFormLayout(parent) if parent is not None else QFormLayout()
    layout.setRowWrapPolicy(QFormLayout.WrapLongRows)
    layout.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
    return layout


def keep_natural_width(widget) -> None:
    """A button next to a growing field keeps its full width."""
    widget.setSizePolicy(QSizePolicy.Fixed, widget.sizePolicy().verticalPolicy())


def _needed_height(layout, width: int) -> int:
    if layout.hasHeightForWidth():
        return layout.totalHeightForWidth(width)
    return layout.totalMinimumSize().height()


class FitContent(QWidget):
    """The widget inside a VerticalScrollArea: its minimum height is what
    its layout needs at its current width."""

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.fit()

    def event(self, event) -> bool:
        result = super().event(event)
        if event.type() in (QEvent.LayoutRequest, QEvent.FontChange):
            self.fit()
        return result

    def fit(self) -> None:
        layout = self.layout()
        if layout is None:
            return
        need = _needed_height(layout, self.width())
        if need != self.minimumHeight():
            self.setMinimumHeight(need)
        # the scroll area's minimum width follows the widest row
        viewport = self.parentWidget()
        area = viewport.parentWidget() if viewport is not None else None
        if isinstance(area, VerticalScrollArea):
            area.updateGeometry()


class VerticalScrollArea(QScrollArea):
    """Scrolls up and down only. Its minimum width is the content's minimum
    width plus the scroll bar, so the window can never be made narrower
    than the widest row needs."""

    def __init__(self, content: FitContent, parent=None):
        super().__init__(parent)
        self.setWidget(content)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setFrameShape(QFrame.NoFrame)

    def _extra(self) -> int:
        return self.verticalScrollBar().sizeHint().width() + 2 * self.frameWidth()

    def minimumSizeHint(self) -> QSize:
        content = self.widget()
        width = content.layout().totalMinimumSize().width() + self._extra()
        return QSize(width, min(120, content.minimumSizeHint().height()))

    def sizeHint(self) -> QSize:
        content = self.widget()
        width = max(self.minimumSizeHint().width(),
                    content.layout().totalSizeHint().width() + self._extra())
        height = _needed_height(content.layout(), width - self._extra())
        return QSize(width, height + 2 * self.frameWidth())


# the events after which a window re-checks its minimum size
FIT_EVENTS = frozenset({QEvent.LayoutRequest, QEvent.FontChange, QEvent.Resize,
                        QEvent.Show, QEvent.StyleChange})


def fit_min_size(window, floor_width: int) -> None:
    """A dialog's minimum width follows its layout (never below
    `floor_width`) and its minimum height is what the layout needs at the
    current width. Called from the window's own `event()` override: a
    separate Python event filter can be called while the window is being
    destroyed, after its Python side is gone (it crashed the suite)."""
    layout = window.layout()
    if layout is None:
        return
    width = max(floor_width, layout.totalMinimumSize().width())
    if window.minimumWidth() != width:
        window.setMinimumWidth(width)
    height = _needed_height(layout, max(window.width(), width))
    if window.minimumHeight() != height:
        window.setMinimumHeight(height)


def fit_main_min_size(window, floor: tuple[int, int]) -> None:
    """A QMainWindow's minimum size is what its widgets need (the bottom
    button row at the current font), never below `floor`."""
    hint = window.minimumSizeHint()
    size = QSize(max(floor[0], hint.width()), max(floor[1], hint.height()))
    if window.minimumSize() != size:
        window.setMinimumSize(size)


def default_size(window, fraction: float = SCREEN_FRACTION) -> QSize:
    """The layout's natural size, its height capped at `fraction` of the
    screen's available height."""
    hint = window.layout().totalSizeHint()
    width = max(hint.width(), window.minimumWidth())
    height = max(hint.height(), _needed_height(window.layout(), width),
                 window.minimumHeight())
    screen = window.screen()
    if screen is not None:
        height = min(height, int(screen.availableGeometry().height() * fraction))
    return QSize(width, max(height, window.minimumHeight()))
