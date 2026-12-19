"""Every colour of the UI: the light and dark
palettes, the state colours in both variants and on a selected row, the row
backgrounds, the tray icon and the warning text, with the contrast maths
that checks them (WCAG 4.5:1). No other module in app/ui names a colour
(tests/test_theme.py checks it).

The `theme` setting: "system" (the default) follows the desktop's colour
scheme and its changes; "light" and "dark" fix it. The platform is told
the scheme (`QStyleHints.setColorScheme`) and our palette is applied as
well, so the app looks the same on styles that ignore the hint.

`BORDERS` and `VisibleControlsStyle` give check boxes, radio
buttons, text fields, spin boxes and combo boxes an outline of at least
3:1 against the background in both themes (2:1 when disabled); the base
style draws everything else as before.

The base style is Fusion on every system,
so every colour comes from these palettes."""

from __future__ import annotations

import logging

from PySide6.QtCore import QObject, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPalette, QPen
from PySide6.QtWidgets import QProxyStyle, QStyle

from ..platform import titlebar

log = logging.getLogger("haulbay")

SYSTEM, LIGHT, DARK = "system", "light", "dark"
CHOICES = (SYSTEM, LIGHT, DARK)
LABELS = {SYSTEM: "System", LIGHT: "Light", DARK: "Dark"}

# "Disabled" is the text of a disabled control and of the quiet notes
PALETTES = {
    LIGHT: {
        "Window": "#f1f3f4", "WindowText": "#202124", "Base": "#ffffff",
        "AlternateBase": "#f1f3f4", "Text": "#202124", "Button": "#e8eaed",
        "ButtonText": "#202124", "ToolTipBase": "#3c4043", "ToolTipText": "#f8f9fa",
        "PlaceholderText": "#5f6368", "Link": "#1967d2", "BrightText": "#ffffff",
        # a pale selection with the
        # normal dark text, readable whether Text or HighlightedText is painted
        "Highlight": "#d2e3fc", "HighlightedText": "#202124", "Disabled": "#5f6368",
        # set, not left to Qt (white, magenta)
        "Accent": "#d2e3fc", "LinkVisited": "#1967d2",
    },
    DARK: {
        "Window": "#202124", "WindowText": "#e8eaed", "Base": "#202124",
        "AlternateBase": "#2b2c30", "Text": "#e8eaed", "Button": "#303134",
        "ButtonText": "#e8eaed", "ToolTipBase": "#3c4043", "ToolTipText": "#f8f9fa",
        "PlaceholderText": "#a8adb3", "Link": "#8ab4f8", "BrightText": "#ffffff",
        # blue, so the selected row stands out from the dark grey rows
        "Highlight": "#264d7a", "HighlightedText": "#f8f9fa", "Disabled": "#a8adb3",
        "Accent": "#264d7a", "LinkVisited": "#8ab4f8",
    },
}

# the outline of check boxes, radio buttons and fields:
# >= 3:1 on Window, Base and Button; disabled >= 2:1
BORDERS = {
    LIGHT: {"normal": "#80868b", "disabled": "#9aa0a6"},
    DARK: {"normal": "#9aa0a6", "disabled": "#5f6368"},
}

# the check box mark: an X, white on
# dark and black on light, on every system; disabled: the theme's quiet grey
CHECK_MARK = {
    LIGHT: {"normal": "#000000", "disabled": PALETTES[LIGHT]["Disabled"]},
    DARK: {"normal": "#ffffff", "disabled": PALETTES[DARK]["Disabled"]},
}

# row backgrounds the state colours are checked against (WCAG 4.5:1)
ROW_BACKGROUND_LIGHT = PALETTES[LIGHT]["Base"]
ROW_BACKGROUND_DARK = PALETTES[DARK]["Base"]
SELECTED_ROW_BACKGROUND = PALETTES[LIGHT]["Highlight"]     # dark: PALETTES[DARK]
# the state colours on a selected row: light (dark tones on the pale
# selection) and dark (light tones on the blue selection)
STATUS_COLORS = {
    "done": "#137333", "failed": "#a50e0e", "cancelled": "#5f6368",
    "paused": "#975a00", "downloading": "#1967d2",
}
STATUS_COLORS_DARK = {
    "done": "#81c995", "failed": "#f28b82", "cancelled": "#bdc1c6",
    "paused": "#fdd663", "downloading": "#8ab4f8",
}
STATUS_COLORS_SELECTED = {
    "done": "#0d652d", "failed": "#a50e0e", "cancelled": "#4a4e52",
    "paused": "#7a4800", "downloading": "#174ea6",
}
STATUS_COLORS_SELECTED_DARK = {
    "done": "#b7e1c1", "failed": "#f6aea9", "cancelled": "#d5d7da",
    "paused": "#ffd28a", "downloading": "#aecbfa",
}
# text tones a widget can ask for (`set_tone`), per theme
# the Progress bar's fill and the percent on it (no longer
# the selection colour, which is pale in light)
PROGRESS_FILL = {LIGHT: {"fill": "#3c4043", "text": "#f8f9fa"},
                 DARK: {"fill": "#264d7a", "text": "#f8f9fa"}}
TONES = {"warning": {LIGHT: STATUS_COLORS["failed"], DARK: STATUS_COLORS_DARK["failed"]}}
# the tray and window icon: an orange tile, white walls and an amber load
# (the H bay mark), readable on light and dark panels
ICON_TILE = "#c2410c"
ICON_MARK = "#ffffff"
ICON_LOAD = "#ffd166"

_TONE_PROPERTY = "haulbay_tone"


def normalise(value) -> str:
    """The setting as one of CHOICES; anything else is "system"."""
    return value if value in CHOICES else SYSTEM


def _linear(channel: int) -> float:
    value = channel / 255.0
    return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4


def relative_luminance(color: str) -> float:
    color = color.lstrip("#")
    r, g, b = (int(color[i:i + 2], 16) for i in (0, 2, 4))
    return 0.2126 * _linear(r) + 0.7152 * _linear(g) + 0.0722 * _linear(b)


def contrast_ratio(first: str, second: str) -> float:
    high, low = sorted((relative_luminance(first), relative_luminance(second)),
                       reverse=True)
    return (high + 0.05) / (low + 0.05)


def state_color(state: str, dark: bool = False, selected: bool = False) -> str:
    """Pick a state colour readable on the current row background."""
    if selected:
        colors = STATUS_COLORS_SELECTED_DARK if dark else STATUS_COLORS_SELECTED
        return colors.get(state, PALETTES[DARK if dark else LIGHT]["HighlightedText"])
    palette = STATUS_COLORS_DARK if dark else STATUS_COLORS
    return palette.get(state, PALETTES[DARK if dark else LIGHT]["Text"])


def is_dark(palette: QPalette) -> bool:
    return palette.color(QPalette.Base).lightness() < 128


def progress_border(palette: QPalette) -> str:
    """The Progress bar's outline: the theme's border colour."""
    return BORDERS[DARK if is_dark(palette) else LIGHT]["normal"]


def progress_fill(palette: QPalette) -> dict:
    """The Progress bar's fill colour and the percent's colour on it."""
    return PROGRESS_FILL[DARK if is_dark(palette) else LIGHT]


def palette(mode: str) -> QPalette:
    colors = PALETTES[DARK if mode == DARK else LIGHT]
    pal = QPalette(QColor(colors["Button"]), QColor(colors["Window"]))
    for role, value in colors.items():
        if role != "Disabled":
            pal.setColor(getattr(QPalette, role), QColor(value))
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        pal.setColor(QPalette.Disabled, role, QColor(colors["Disabled"]))
    return pal


def _paint_tone(widget, mode: str) -> None:
    tone = widget.property(_TONE_PROPERTY)
    if tone in TONES:
        pal = widget.palette()
        pal.setColor(QPalette.WindowText, QColor(TONES[tone][mode]))
        widget.setPalette(pal)


def set_tone(widget, tone: str) -> None:
    """Give a label a text tone ("warning") that follows the theme."""
    widget.setProperty(_TONE_PROPERTY, tone)
    current = manager()
    _paint_tone(widget, current.mode if current else LIGHT)


class VisibleControlsStyle(QProxyStyle):
    """The base style, plus an outline in the theme's border colour around
    check box and radio indicators, text fields, spin boxes and combo
    boxes (Fusion draws them darker than a dark window: invisible), and the
    check box's own X mark."""

    def _outline(self, painter, option, round_: bool) -> None:
        mode = DARK if is_dark(option.palette) else LIGHT
        key = "normal" if option.state & QStyle.State_Enabled else "disabled"
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, round_)
        painter.setPen(QPen(QColor(BORDERS[mode][key]), 1))
        painter.setBrush(Qt.NoBrush)
        rect = QRectF(option.rect).adjusted(0.5, 0.5, -0.5, -0.5)
        if round_:
            painter.drawEllipse(rect)
        else:
            painter.drawRect(rect)
        painter.restore()

    def _mark(self, painter, option) -> None:
        """An X for checked, a dash for partly
        checked, in the theme's mark colour."""
        state = option.state
        if not state & (QStyle.State_On | QStyle.State_NoChange):
            return
        mode = DARK if is_dark(option.palette) else LIGHT
        key = "normal" if state & QStyle.State_Enabled else "disabled"
        rect = QRectF(option.rect)
        inset = rect.width() * 0.25
        box = rect.adjusted(inset, inset, -inset, -inset)
        pen = QPen(QColor(CHECK_MARK[mode][key]), max(1.5, rect.width() / 8))
        pen.setCapStyle(Qt.RoundCap)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(pen)
        if state & QStyle.State_On:
            painter.drawLine(box.topLeft(), box.bottomRight())
            painter.drawLine(box.topRight(), box.bottomLeft())
        else:
            middle = box.center().y()
            painter.drawLine(QPointF(box.left(), middle), QPointF(box.right(), middle))
        painter.restore()

    def drawPrimitive(self, element, option, painter, widget=None) -> None:
        if element == QStyle.PE_IndicatorCheckBox:
            # the base style draws an empty box (the option as given, pressed or
            # disabled, without its check); the X (or dash) is ours
            empty = type(option)(option)
            empty.state = ((option.state & ~(QStyle.State_On | QStyle.State_NoChange))
                           | QStyle.State_Off)
            super().drawPrimitive(element, empty, painter, widget)
            self._outline(painter, option, round_=False)
            self._mark(painter, option)
            return
        super().drawPrimitive(element, option, painter, widget)
        if element == QStyle.PE_IndicatorRadioButton:
            self._outline(painter, option, round_=True)
        elif element == QStyle.PE_PanelLineEdit and getattr(option, "lineWidth", 0) > 0:
            self._outline(painter, option, round_=False)

    def drawComplexControl(self, control, option, painter, widget=None) -> None:
        super().drawComplexControl(control, option, painter, widget)
        if control in (QStyle.CC_SpinBox, QStyle.CC_ComboBox) and getattr(option, "frame", True):
            self._outline(painter, option, round_=False)


# kept for the life of the process: Qt calls the style's Python overrides,
# so its Python side must never be freed while the application uses it
_STYLE: list = []


def _install_style(qt_app) -> None:
    # Fusion on every system - Windows' own
    # styles draw ticks and selected rows in fixed colours, ignoring the palette
    if not isinstance(qt_app.style(), VisibleControlsStyle):
        proxy = VisibleControlsStyle("Fusion")
        _STYLE.append(proxy)
        qt_app.setStyle(proxy)


class ThemeManager(QObject):
    """Applies the chosen theme to the whole application at once and, for
    "system", follows the desktop's colour scheme changes."""

    def __init__(self, qt_app):
        super().__init__(qt_app)
        self.setObjectName("haulbay-theme")
        self._qt = qt_app
        self.choice = SYSTEM
        self.mode = LIGHT
        _install_style(qt_app)
        qt_app.styleHints().colorSchemeChanged.connect(self.system_changed)
        # a window opened later gets the theme's title bar
        # when it first takes the focus (a signal, no event filter)
        qt_app.focusWindowChanged.connect(self._title_bar)

    def set_choice(self, choice) -> None:
        self.choice = normalise(choice)
        hints = self._qt.styleHints()
        if self.choice == SYSTEM:
            hints.unsetColorScheme()
        else:
            hints.setColorScheme(Qt.ColorScheme.Dark if self.choice == DARK
                                 else Qt.ColorScheme.Light)
        scheme = hints.colorScheme()
        self._apply(self.choice if self.choice != SYSTEM else
                    DARK if scheme == Qt.ColorScheme.Dark else LIGHT)

    def system_changed(self, scheme) -> None:
        """The desktop switched light/dark: followed only with "system"."""
        if self.choice == SYSTEM:
            self._apply(DARK if scheme == Qt.ColorScheme.Dark else LIGHT)

    def _apply(self, mode: str) -> None:
        self.mode = mode
        self._qt.setPalette(palette(mode))
        for widget in self._qt.allWidgets():
            _paint_tone(widget, mode)
        for window in self._qt.topLevelWindows():
            if window.isVisible():      # winId() would create a hidden one's native window
                self._title_bar(window)

    def _title_bar(self, window) -> None:
        # shortcut: a window shown without ever taking the focus (the countdown
        # popup) keeps the frame Qt gave it; set it on show if Windows shows one light
        if window is None:
            return
        try:
            titlebar.set_dark(window, self.mode == DARK)
        except Exception as e:      # the look only: never stop the theme for it
            log.warning("the title bar could not follow the theme: %s", e.__class__.__name__)


def manager() -> ThemeManager | None:
    qt = QGuiApplication.instance()
    return qt.findChild(ThemeManager, "haulbay-theme") if qt else None


def apply(choice) -> ThemeManager:
    """Apply the `theme` setting now (the window at start, Settings on OK)."""
    current = manager() or ThemeManager(QGuiApplication.instance())
    current.set_choice(choice)
    return current
