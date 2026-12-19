"""The colour report for Windows: what the real platform does to Haulbay's selection colours.

    py tools\\theme_report.py <a new folder>

Run from the unpacked source folder with the real platform (not offscreen).
For Light and Dark it writes <folder>/report.txt: the Qt version, the
platform, the style and the colour scheme, and per widget the Highlight,
HighlightedText and Text colours of the Active, Inactive and Disabled
groups. It saves a picture of each selection (<theme>-<widget>.png) with
the contrast measured from its pixels. It reads and writes nothing else:
no settings, no history, no home folder."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QEvent, QRect, qVersion  # noqa: E402
from PySide6.QtGui import QPalette, QStandardItem, QStandardItemModel  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication, QComboBox, QLineEdit, QMenu, QTableView,
)

from app.ui import theme  # noqa: E402
from app.ui.jobs_model import (  # noqa: E402
    PROGRESS_ROLE, STATE_ROLE, ProgressDelegate, StatusDelegate,
)

WIDGETS = ("table-row", "table-row-inactive", "text-field", "drop-down", "menu")
GROUPS = (("Active", QPalette.Active), ("Inactive", QPalette.Inactive),
          ("Disabled", QPalette.Disabled))
ROLES = ("Highlight", "HighlightedText", "Text")


def _settle(qt) -> None:
    for _ in range(6):
        qt.processEvents()


def _contrast(image, rect: QRect) -> tuple[str, float]:
    """The background (right end of the rect) and the best text contrast on it."""
    rect = rect.intersected(QRect(0, 0, image.width(), image.height()))
    background = image.pixelColor(rect.right() - 2, rect.center().y()).name()
    best = max((theme.contrast_ratio(image.pixelColor(x, y).name(), background)
                for y in range(rect.top(), rect.bottom() + 1)
                for x in range(rect.left(), max(rect.left() + 1, rect.right() - 4))),
               default=1.0)
    return background, best


def _palette_lines(widget) -> list[str]:
    pal = widget.palette()
    return [f"    {name}: " + ", ".join(f"{role} {pal.color(group, getattr(QPalette, role)).name()}"
                                   for role in ROLES)
            for name, group in GROUPS]


def _table():
    model = QStandardItemModel(2, 3)
    for row in range(2):
        model.setItem(row, 0, QStandardItem("A finished download.mp4"))
        progress = QStandardItem("")
        progress.setData(60, PROGRESS_ROLE)
        model.setItem(row, 1, progress)
        status = QStandardItem("Saved - 21 MiB")
        status.setData("done", STATE_ROLE)
        model.setItem(row, 2, status)
    view = QTableView()
    view.setModel(model)
    view.setItemDelegateForColumn(1, ProgressDelegate(view))
    view.setItemDelegateForColumn(2, StatusDelegate(view))
    view.setSelectionBehavior(QTableView.SelectRows)
    view.resize(560, 140)
    for column, width in enumerate((220, 120, 180)):
        view.setColumnWidth(column, width)
    view.selectRow(0)
    return view, model


def _table_shots(qt, view, model, other):
    view.show()
    view.activateWindow()
    _settle(qt)
    rect = view.visualRect(model.index(0, 0)).united(view.visualRect(model.index(0, 2)))
    active = view.viewport().grab()
    other.show()
    other.activateWindow()       # the table's window is no longer the active one
    _settle(qt)
    return rect, active, view.viewport().grab()


def _report_mode(qt, mode: str, out: Path) -> list[str]:
    theme.apply(mode)
    _settle(qt)
    lines = [f"== {mode} =="]
    field = QLineEdit("Selected words in a field")
    field.resize(320, 32)
    view, model = _table()
    rect, active, inactive = _table_shots(qt, view, model, field)
    shots = {"table-row": (view, active, rect), "table-row-inactive": (view, inactive, rect)}

    field.setFocus()
    field.selectAll()
    _settle(qt)
    # the area ends inside the selected words, so its right end is the selection
    words = field.fontMetrics().horizontalAdvance(field.text())
    shots["text-field"] = (field, field.grab(), QRect(4, 6, words, field.height() - 12))

    combo = QComboBox()
    combo.addItems(["Video", "Audio", "Other"])
    combo.show()
    combo.showPopup()
    popup = combo.view()
    popup.setCurrentIndex(popup.model().index(1, 0))
    _settle(qt)
    shots["drop-down"] = (popup, popup.viewport().grab(),
                          popup.visualRect(popup.model().index(1, 0)))

    menu = QMenu()
    first = menu.addAction("Show in folder")
    menu.addAction("Remove")
    menu.popup(view.mapToGlobal(view.rect().center()))
    menu.setActiveAction(first)
    _settle(qt)
    shots["menu"] = (menu, menu.grab(), menu.actionGeometry(first))

    for name in WIDGETS:
        widget, pixmap, area = shots[name]
        pixmap.save(str(out / f"{mode}-{name}.png"))
        background, best = _contrast(pixmap.toImage(), area)
        selection = widget.palette().color(QPalette.Highlight).name()
        if name == "text-field" and background == widget.palette().color(QPalette.Base).name():
            verdict = "selection not drawn (the field had no focus)"
        else:
            verdict = f"background {background}, contrast {best:.2f}:1"
        lines.append(f"{mode} {name} ({type(widget).__name__}): {verdict}; "
                     f"palette Highlight {selection}")
        lines.extend(_palette_lines(widget))
    menu.hide()
    combo.hidePopup()
    for widget in (menu, combo, field, view):
        widget.hide()
        widget.deleteLater()
    qt.sendPostedEvents(None, QEvent.DeferredDelete)     # no event loop runs here
    _settle(qt)
    return lines


def main(argv) -> int:
    if not argv:
        print(__doc__)
        return 2
    out = Path(argv[0])
    out.mkdir(parents=True, exist_ok=True)
    qt = QApplication.instance() or QApplication(sys.argv[:1])
    theme.apply(theme.SYSTEM)
    style = qt.style()
    base = style.baseStyle() if hasattr(style, "baseStyle") else style
    screen = qt.primaryScreen()
    lines = [f"Qt: {qVersion()}", f"platform: {QApplication.platformName()}",
             f"style: {type(style).__name__} on {base.name()}",
             f"scheme: the system's is {qt.styleHints().colorScheme().name}",
             f"font: {qt.font().family()} {qt.font().pointSizeF()} pt",
             f"screen: {screen.size().width()} px wide (logical), "
             f"scale {screen.devicePixelRatio()}"]
    for mode in (theme.LIGHT, theme.DARK):
        lines += _report_mode(qt, mode, out)
    qt.styleHints().unsetColorScheme()
    (out / "report.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    print(f"\nWritten to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
