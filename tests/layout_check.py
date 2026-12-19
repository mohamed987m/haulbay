"""The clipping detector.

`clipping_problems(top)` measures a shown widget tree and returns one line
per fault: a wrapped label shorter than its text needs, a label, button or
field narrower than it needs, a field squeezed flat, a widget cut off by
its parent or the window, two siblings of one layout on top of each other,
and a scroll area whose content is shorter than its layout needs or that
scrolls sideways. `sweep(...)` runs it over themes, font scales and widths.
`cell_text_problems(view, column)` finds table cells whose text is elided.

A label that is elided on purpose carries the `ELIDED_PROPERTY` property
(`app.ui.layout.ELIDED_PROPERTY`) and is measured for height only.
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QRect, Qt
from PySide6.QtWidgets import (
    QAbstractButton, QAbstractSpinBox, QApplication, QComboBox, QLabel,
    QLayout, QLineEdit, QMainWindow, QScrollArea, QWidget,
)

from app.ui.layout import ELIDED_PROPERTY

FOLDER_FIELD_MIN = 200
SCALES = (1.0, 1.25, 1.5)


def describe(widget) -> str:
    text = ""
    for attr in ("text", "title", "accessibleName", "objectName"):
        value = getattr(widget, attr, None)
        value = value() if callable(value) else value
        if value:
            text = str(value)
            break
    return f"{type(widget).__name__} {text[:60]!r}"


def _managed_widgets(owner) -> list:
    """The child widgets that `owner`'s layouts place. Layout items are never
    read: they are not QObjects, so PySide 6.12 handed back stale wrappers of
    another type for them (the same itemAt() entry once a layout, then a
    spacer) and any call on one crashed (Linux). Layouts are QObjects, and
    indexOf(widget) asks them directly. QMainWindow's private layout places
    its direct children (central area, bars, docks)."""
    children = owner.findChildren(QWidget, options=Qt.FindChildOption.FindDirectChildrenOnly)
    if isinstance(owner, QMainWindow):
        return children
    layouts = [owner.layout()] + owner.layout().findChildren(QLayout)
    return [w for w in children if any(layout.indexOf(w) >= 0 for layout in layouts)]


def _scroll_ancestor(widget, top):
    parent = widget.parentWidget()
    while parent is not None and parent is not top:
        if isinstance(parent, QScrollArea):
            return parent
        parent = parent.parentWidget()
    return None


def clipping_problems(top, folder_fields=()) -> list[str]:
    problems: list[str] = []
    owners = [top] + top.findChildren(QWidget)
    groups = []                      # the widgets of one layout (siblings)
    for owner in owners:
        if owner.layout() is not None and (owner is top or owner.isVisibleTo(top)):
            groups.append([w for w in _managed_widgets(owner)
                           if w.isVisibleTo(top) and not w.isWindow()])
    managed = {id(w): w for group in groups for w in group}

    for w in managed.values():
        name = describe(w)
        rect = w.geometry()
        parent = w.parentWidget()
        if parent is not None and not parent.rect().contains(rect):
            problems.append(f"{name}: cut off by its parent ({_r(rect)} outside "
                            f"{_r(parent.rect())})")
        if _scroll_ancestor(w, top) is None:
            mapped = QRect(w.mapTo(top, w.rect().topLeft()), w.size())
            if not top.rect().contains(mapped):
                problems.append(f"{name}: cut off by the window ({_r(mapped)} "
                                f"outside {_r(top.rect())})")
        if isinstance(w, QLabel):
            if not w.text() or w.pixmap() is not None and not w.pixmap().isNull():
                continue
            if w.wordWrap():
                need = w.heightForWidth(w.width())
                if need > w.height():
                    problems.append(f"{name}: wrapped text needs {need} px of height, "
                                    f"has {w.height()}")
            else:
                if w.height() < w.minimumSizeHint().height():
                    problems.append(f"{name}: needs {w.minimumSizeHint().height()} px "
                                    f"of height, has {w.height()}")
                if not w.property(ELIDED_PROPERTY) and w.width() < w.sizeHint().width():
                    problems.append(f"{name}: needs {w.sizeHint().width()} px of width, "
                                    f"has {w.width()}")
        elif isinstance(w, QAbstractButton):
            hint = w.sizeHint()
            if w.width() < hint.width() or w.height() < w.minimumSizeHint().height():
                problems.append(f"{name}: needs {hint.width()}x"
                                f"{w.minimumSizeHint().height()}, has {w.width()}x{w.height()}")
        elif isinstance(w, (QLineEdit, QAbstractSpinBox, QComboBox)):
            hint = w.minimumSizeHint()
            if w.width() < hint.width() or w.height() < hint.height():
                problems.append(f"{name}: needs at least {hint.width()}x{hint.height()}, "
                                f"has {w.width()}x{w.height()}")
    for field in folder_fields:
        if field.isVisibleTo(top) and field.width() < FOLDER_FIELD_MIN:
            problems.append(f"{describe(field)}: the folder field is {field.width()} px "
                            f"wide, needs at least {FOLDER_FIELD_MIN}")

    for group in groups:
        for i, a in enumerate(group):
            for b in group[i + 1:]:
                if a.parentWidget() is b.parentWidget() and \
                        a.geometry().intersects(b.geometry()):
                    problems.append(f"{describe(a)} overlaps {describe(b)}")

    for area in top.findChildren(QScrollArea):
        if not area.isVisibleTo(top) or area.widget() is None:
            continue
        content = area.widget()
        lay = content.layout()
        if lay is not None:
            need = (lay.totalHeightForWidth(content.width()) if lay.hasHeightForWidth()
                    else lay.totalMinimumSize().height())
            if content.height() < need:
                problems.append(f"scroll content: needs {need} px of height at "
                                f"{content.width()} px wide, has {content.height()}")
        if area.horizontalScrollBar().isVisible():
            problems.append("scroll area: a horizontal scroll bar is shown")
    return problems


def cell_text_problems(view, column: int) -> list[str]:
    """Every cell of a table column whose text is wider than
    the column (Qt elides it): the text plus the cell's two text margins."""
    from PySide6.QtWidgets import QStyle

    margin = view.style().pixelMetric(QStyle.PM_FocusFrameHMargin, None, view) + 1
    width = view.columnWidth(column)
    model = view.model()
    out = []
    for row in range(model.rowCount()):
        text = str(model.index(row, column).data() or "")
        need = view.fontMetrics().horizontalAdvance(text) + 2 * margin
        if need > width:
            out.append(f"row {row}: {text!r} needs {need} px, the column has {width}")
    return out


def _r(rect) -> str:
    return f"{rect.x()},{rect.y()} {rect.width()}x{rect.height()}"


def settle(qt, rounds=6) -> None:
    for _ in range(rounds):
        qt.sendPostedEvents(None, QEvent.LayoutRequest)
        qt.processEvents()


def set_font_scale(qt, base_font, scale: float) -> None:
    font = type(base_font)(base_font)
    font.setPointSizeF(base_font.pointSizeF() * scale)
    qt.setFont(font)


def sweep(test, top, *, folder_fields=(), prepare=None, label=""):
    """Measure `top` in both themes, at every font scale, at widths from its
    minimum to 1.5x its default, at its smallest height and at its default
    size. Fails `test` with every distinct fault (first context each)."""
    from app.ui import theme

    qt = QApplication.instance()
    base_font = QApplication.font()
    saved_palette = qt.palette()
    had_manager = theme.manager() is not None
    faults: dict[str, str] = {}
    try:
        for mode in (theme.LIGHT, theme.DARK):
            theme.apply(mode)
            for scale in SCALES:
                set_font_scale(qt, base_font, scale)
                if prepare:
                    prepare()
                top.show()
                top.adjustSize()
                settle(qt)
                default = top.size()
                for fault in clipping_problems(top, folder_fields):
                    faults.setdefault(fault, f"{mode}, {int(scale * 100)}%, default size "
                                             f"{default.width()}x{default.height()}")
                low = max(top.minimumWidth(), top.minimumSizeHint().width())
                high = max(low, int(default.width() * 1.5))
                for width in sorted({low, (low + high) // 2, high}):
                    top.resize(width, 1)          # as short as the window allows
                    settle(qt)
                    for fault in clipping_problems(top, folder_fields):
                        faults.setdefault(fault, f"{mode}, {int(scale * 100)}%, "
                                                 f"{top.width()}x{top.height()}")
    finally:
        qt.setFont(base_font)
        qt.styleHints().unsetColorScheme()
        qt.setPalette(saved_palette)
        if not had_manager and theme.manager() is not None:
            leftover = theme.manager()
            leftover.setParent(None)
            leftover.deleteLater()
        top.hide()
        settle(qt, 2)
    if faults:
        lines = [f"{label}: {len(faults)} clipping fault(s)"]
        lines += [f"  - {fault}  [{where}]" for fault, where in list(faults.items())[:60]]
        test.fail("\n".join(lines))

