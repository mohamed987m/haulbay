"""Table models for the Downloads and History tabs.

The rows are kept by job id and updated IN PLACE: a progress update emits
`dataChanged` for that one row, a state change likewise; rows are only
inserted or removed when a job appears or goes away. No widget is created
per cell: the progress bar is painted by `ProgressDelegate`. Sorting and
filtering go through `JobsProxy`, which keeps the selection by job id.

What a cell shows comes from the pure view model (`view_model.py`).
"""

from __future__ import annotations

import os

from ..core import size_estimate

from PySide6.QtCore import (QAbstractTableModel, QModelIndex, QRect,
                            QSortFilterProxyModel, Qt)
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import QApplication, QStyle, QStyledItemDelegate, QStyleOptionViewItem

from ..core import states
from ..util import format_eta, format_time, human_speed, parse_time
from . import view_model as vm
from .format import STATE_ORDER, format_last_attempt, last_attempt_tooltip, quality_height
from .theme import is_dark, progress_border, progress_fill, state_color

JOB_ID_ROLE = Qt.UserRole
SORT_ROLE = Qt.UserRole + 1
PROGRESS_ROLE = Qt.UserRole + 2
STATE_ROLE = Qt.UserRole + 3
RTL_ROLE = Qt.UserRole + 4

# ONE list of every download (no History table any more)
JOB_COLUMNS = ("Name", "Size", "Progress", "Speed", "ETA", "Status", "Queue",
               "Range", "Quality", "Added")


def range_text(mode, start, end, kind: str = "hls") -> str:
    whole = mode == "full" or (start is None and end is None)
    if whole and kind == "file":     # 0.6.1: start/end is for videos only
        return ""
    if whole:
        return "Full"
    s = format_time(start) if start is not None else "00:00"
    e = format_time(end) if end is not None else "end"
    return f"{s} - {e}"


def facts_from_job(job, *, has_link: bool, connected: bool,
                   waiting_left: float | None = None,
                   stopping: bool = False, runner_alive: bool = False) -> vm.RowFacts:
    """A live job of the engine as view facts."""
    downloading = job.state == states.DOWNLOADING
    return vm.RowFacts(
        job_id=job.id, state=job.state, name=job.name, page_title=job.page_title,
        live=True, runner_alive=runner_alive, has_link=has_link,
        file_exists=bool(job.path) and os.path.exists(job.path),
        path=job.path, error=job.error or "", reason=getattr(job, "reason", "") or "",
        note=job.note or "", segments_done=job.segments_done,
        segments_total=job.segments_total,
        media_share=_media_share(job),
        speed=job.speed_bps() if downloading else 0.0,
        eta=job.eta_seconds() if downloading else None,
        size=job.size if job.state == states.DONE else 0,
        size_estimate=getattr(job, "size_estimate", None),
        size_quality=getattr(job, "size_quality", 0),
        size_error=getattr(job, "size_error", 0),
        bytes_done=job.bytes_done,
        waiting_left=waiting_left, connected=connected, stopping=stopping,
        range_text=job.display_range(), quality=job.quality or "",
        added=getattr(job, "last_attempt", job.created) or job.created,
        queue_id=job.queue_id, queue_pos=float(job.queue_pos or 0.0),
        kind=getattr(job, "kind", "hls") or "hls")


def _media_share(job):
    try:
        return size_estimate.media_share(job)
    except Exception:          # a row must always render
        return None


def facts_from_row(row: dict, *, has_link: bool, connected: bool,
                   bytes_done: int | None = None,
                   total: int | None = None) -> vm.RowFacts:
    """A history row (an earlier session or this one) as view facts.
    `bytes_done`: the engine's count when it holds the job, or the kept
    bytes of a stopped row, else unknown; `total`: the
    restored total estimate of a stopped row, when the row has none."""
    state = states.normalise(row.get("state"))
    path = row.get("path") or ""
    size = row.get("size_bytes") or row.get("size") or 0
    estimated = bool(row.get("size_estimated"))
    return vm.RowFacts(
        job_id=int(row.get("id") or 0), state=state,
        name=row.get("name") or row.get("title") or "",
        page_title=row.get("title") or "", live=False, has_link=has_link,
        file_exists=bool(path) and os.path.exists(path), path=path,
        error=row.get("error") or "", reason=row.get("reason") or "",
        note=row.get("not_converted") or "",       # the kept mark
        segments_done=row.get("segments_done") or 0,
        segments_total=row.get("segments_total") or 0,
        size=0 if estimated else size,
        size_estimate=(size if estimated else None) or (total if state != states.DONE else None),
        size_quality=int(row.get("size_estimated") or 0) if estimated else 0,
        bytes_done=bytes_done,
        connected=connected,
        range_text=range_text(row.get("mode"), row.get("start"), row.get("end"),
                              row.get("kind", "hls") or "hls"),
        quality=row.get("quality") or "",
        added=row.get("last_attempt") or row.get("updated") or row.get("created") or 0,
        queue_id=row.get("queue_id"), queue_pos=float(row.get("queue_pos") or 0.0),
        kind=row.get("kind", "hls") or "hls")


class _RowsModel(QAbstractTableModel):
    COLUMNS: tuple = ()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._ids: list[int] = []
        self._facts: dict[int, vm.RowFacts] = {}
        self.data_changes = 0       # test hook: dataChanged emissions
        self.structure_changes = 0  # test hook: rows inserted or removed

    # ---- Qt model API ------------------------------------------------------

    def rowCount(self, parent=QModelIndex()) -> int:  # noqa: N802 - Qt API
        return 0 if parent.isValid() else len(self._ids)

    def columnCount(self, parent=QModelIndex()) -> int:  # noqa: N802 - Qt API
        return 0 if parent.isValid() else len(self.COLUMNS)

    def headerData(self, section, orientation, role=Qt.DisplayRole):  # noqa: N802
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return self.COLUMNS[section]
        return None

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid() or not 0 <= index.row() < len(self._ids):
            return None
        f = self._facts[self._ids[index.row()]]
        column = self.COLUMNS[index.column()]
        if role == JOB_ID_ROLE:
            return f.job_id
        if role == STATE_ROLE:
            return f.state
        if role == PROGRESS_ROLE:
            return vm.progress(f)
        if role == RTL_ROLE:
            return vm.display_name(f)[1]
        if role == Qt.DisplayRole:
            return self._text(f, column)
        if role == Qt.ToolTipRole:
            return self._tip(f, column)
        if role == SORT_ROLE:
            return self._sort(f, column)
        if role == Qt.TextAlignmentRole and column == "Name":
            rtl = vm.display_name(f)[1]
            return int((Qt.AlignRight if rtl else Qt.AlignLeft) | Qt.AlignVCenter)
        if role == Qt.AccessibleTextRole:
            return f"{self._text(f, column)}"
        return None

    # ---- cells ---------------------------------------------------------------

    def _text(self, f: vm.RowFacts, column: str) -> str:
        if column == "Name":
            return vm.display_name(f)[0]
        if column == "Size":
            return vm.size_text(f)
        if column == "Progress":
            return f"{vm.progress(f)}%"
        if column == "Speed":
            return human_speed(f.speed) if f.speed else ""
        if column == "ETA":
            return format_eta(f.eta) if f.eta is not None else ""
        if column == "Status":
            return vm.status_sentence(f)
        if column == "Range":
            return f.range_text
        if column == "Quality":
            return f.quality
        if column == "Queue":
            return vm.queue_column(f)
        if column == "Added":
            return format_last_attempt(f.added) if f.added else ""
        return ""

    def _tip(self, f: vm.RowFacts, column: str) -> str:
        if column == "Name":
            return vm.display_name(f)[2]
        if column == "Status":
            return vm.status_sentence(f)
        if column == "Added":
            return last_attempt_tooltip(f.added) if f.added else ""
        if column == "Size":
            return vm.size_tooltip(f) or self._text(f, column)
        if column == "Speed" and f.connections:
            return f"{self._text(f, column)}\nUses {f.connections} connections".strip()
        return self._text(f, column)

    def _sort(self, f: vm.RowFacts, column: str):
        if column == "Name":
            return vm.display_name(f)[0].casefold()
        if column == "Size":
            # the total; None (unknown) sorts last both ways (JobsProxy)
            return f.size or f.size_estimate or None
        if column == "Progress":
            return vm.progress(f)
        if column == "Speed":
            return f.speed
        if column == "ETA":
            return f.eta if f.eta is not None else float("inf")
        if column == "Status":
            return STATE_ORDER.get(f.state, 99)
        if column == "Added":
            return float(f.added or 0)
        if column == "Queue":         # by queue, then its place (in no queue: last)
            return (f.queue.casefold(), f.queue_place) if f.queue else None
        if column == "Quality":       # by height, never by text ("1080p" < "720p")
            return quality_height(f.quality)
        if column == "Range":         # by its start; the whole video first
            if f.range_text == "Full":
                return -1.0
            try:
                return parse_time(f.range_text.split(" - ")[0]) if f.range_text else None
            except ValueError:      # never an error inside a sort
                return None
        return self._text(f, column)

    # ---- updates (by job id, in place) ------------------------------------------

    def ids(self) -> list[int]:
        return list(self._ids)

    def facts(self, job_id) -> vm.RowFacts | None:
        return self._facts.get(job_id)

    def row_of(self, job_id) -> int | None:
        try:
            return self._ids.index(job_id)
        except ValueError:
            return None

    def upsert(self, f: vm.RowFacts) -> None:
        """Add a new row, or update an existing one in place (dataChanged)."""
        row = self.row_of(f.job_id)
        if row is None:
            self.beginInsertRows(QModelIndex(), len(self._ids), len(self._ids))
            self._ids.append(f.job_id)
            self._facts[f.job_id] = f
            self.endInsertRows()
            self.structure_changes += 1
            return
        if self._facts[f.job_id].queue_id != f.queue_id:
            self.structure_changes += 1    # a queue's filtered view must re-filter
        self._facts[f.job_id] = f
        self.data_changes += 1
        self.dataChanged.emit(self.index(row, 0),
                              self.index(row, len(self.COLUMNS) - 1))

    def remove(self, job_id) -> None:
        row = self.row_of(job_id)
        if row is None:
            return
        self.beginRemoveRows(QModelIndex(), row, row)
        self._ids.pop(row)
        self._facts.pop(job_id, None)
        self.endRemoveRows()
        self.structure_changes += 1

    def sync(self, all_facts: list[vm.RowFacts]) -> None:
        """Make the model hold exactly these rows: rows that went away are
        removed, new ones appended, the others updated in place."""
        keep = {f.job_id for f in all_facts}
        for job_id in [i for i in self._ids if i not in keep]:
            self.remove(job_id)
        for f in all_facts:
            old = self._facts.get(f.job_id)
            if old is None or old != f:
                self.upsert(f)


class JobsModel(_RowsModel):
    COLUMNS = JOB_COLUMNS


class JobsProxy(QSortFilterProxyModel):
    """Sorting (by SORT_ROLE) and the Ctrl+F filter on the name."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSortRole(SORT_ROLE)
        self.setFilterCaseSensitivity(Qt.CaseInsensitive)
        self.setFilterKeyColumn(0)
        self.setDynamicSortFilter(False)   # progress must never re-sort rows
        self.queue_id = None    # None = All downloads

    def show_queue(self, queue_id) -> None:
        """Only the members of one queue (None: every row)."""
        self.queue_id = queue_id
        self.invalidateFilter()

    def filterAcceptsRow(self, row, parent) -> bool:  # noqa: N802 - Qt API
        if self.queue_id is not None:
            src = self.sourceModel()
            facts = src.facts(src.index(row, 0, parent).data(JOB_ID_ROLE))
            if facts is None or facts.queue_id != self.queue_id:
                return False
        return super().filterAcceptsRow(row, parent)

    def lessThan(self, left, right) -> bool:  # noqa: N802 - Qt API
        """An unknown sort value (None, e.g. an unknown total size) is
        placed last in both directions; the rest compare normally."""
        a, b = left.data(SORT_ROLE), right.data(SORT_ROLE)
        if a is None or b is None:
            if (a is None) == (b is None):
                return False
            descending = self.sortOrder() == Qt.DescendingOrder
            return (a is None) == descending
        return a < b

    def job_id_at(self, proxy_row: int) -> int | None:
        idx = self.index(proxy_row, 0)
        return idx.data(JOB_ID_ROLE) if idx.isValid() else None

    def row_of(self, job_id) -> int | None:
        src = self.sourceModel()
        row = src.row_of(job_id)
        if row is None:
            return None
        idx = self.mapFromSource(src.index(row, 0))
        return idx.row() if idx.isValid() else None


class StatusDelegate(QStyledItemDelegate):
    """The Status cell in the state colour, readable on light, dark and
    selected rows (colour is only a second signal: the words say it)."""

    def initStyleOption(self, option, index):  # noqa: N802 - Qt API
        super().initStyleOption(option, index)
        state = index.data(STATE_ROLE) or ""
        dark = is_dark(option.palette)
        option.palette.setColor(QPalette.Text, QColor(state_color(state, dark=dark)))
        option.palette.setColor(QPalette.HighlightedText,
                                QColor(state_color(state, dark=dark, selected=True)))


class ProgressDelegate(QStyledItemDelegate):
    """Paints the Progress cell as a bar with its percent: no widget per
    row, so a progress update never creates or replaces anything.

    The bar is painted here, not by the
    style. Qt 6's progress-bar option has no orientation of its own: the
    style reads `State_Horizontal`, which `initFrom(table)` never sets, so
    the style drew a VERTICAL bar (25 % = a thin strip along the bottom
    with the text above it). Painting it here also makes it the same under
    every desktop style: the fill grows from the left edge (also on a
    right-to-left desktop) over the bar's full inner height, and the
    percent text is in the palette's Text colour over the groove and the
    theme's PROGRESS_FILL text colour over the fill."""

    MARGIN_X, MARGIN_Y = 2, 4

    def paint(self, painter, option, index):
        value = index.data(PROGRESS_ROLE)
        if value is None:
            return super().paint(painter, option, index)
        value = max(0, min(100, int(value)))
        widget = option.widget
        style = widget.style() if widget is not None else QApplication.style()
        # the cell's own background (selection, alternate rows), no text
        cell = QStyleOptionViewItem(option)
        self.initStyleOption(cell, index)
        cell.text = ""
        style.drawControl(QStyle.CE_ItemViewItem, cell, painter, widget)

        palette = option.palette
        bar = option.rect.adjusted(self.MARGIN_X, self.MARGIN_Y,
                                   -self.MARGIN_X, -self.MARGIN_Y)
        inner = bar.adjusted(1, 1, -1, -1)
        filled = QRect(inner.left(), inner.top(),
                       round(inner.width() * value / 100), inner.height())
        rest = QRect(filled.right() + 1, inner.top(),
                     inner.width() - filled.width(), inner.height())
        text = f"{value}%"
        painter.save()
        painter.setLayoutDirection(Qt.LeftToRight)
        painter.setPen(QColor(progress_border(palette)))
        painter.setBrush(palette.color(QPalette.Button))
        painter.drawRect(bar.adjusted(0, 0, -1, -1))
        colors = progress_fill(palette)
        painter.fillRect(filled, QColor(colors["fill"]))
        painter.setFont(option.font)
        for part, pen in ((rest, palette.color(QPalette.Text)), (filled, QColor(colors["text"]))):
            if part.width() <= 0:
                continue
            painter.setClipRect(part)
            painter.setPen(pen)
            painter.drawText(inner, Qt.AlignCenter, text)
        painter.restore()
