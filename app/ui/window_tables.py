"""The main window's tables (a MainWindow mixin): views, column layout,
sorting, filter, row facts and rendering of the jobs and the history."""

from __future__ import annotations

import logging
import time

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QMenu, QStyle, QTableView
from ..core import states
from . import view_model as vm
from .jobs_model import ProgressDelegate, StatusDelegate, facts_from_job, facts_from_row
from .fill_table import FillTableView

log = logging.getLogger("haulbay")


DEFAULT_WIDTHS = {"Name": 230, "Size": 120, "Progress": 100, "Speed": 80,
                  "ETA": 70, "Status": 280, "Range": 110, "Added": 130,
                  "Quality": 80, "Queue": 90}


DEFAULT_SORT = ("added", True)


class TablesMixin:
    """MainWindow methods for the two tables."""

    def _make_view(self, proxy, key: str, history: bool) -> QTableView:
        # the columns fill the tab; Name and Status take the
        # extra width (app/ui/fill_table.py has the rule)
        view = FillTableView()
        view.setModel(proxy)
        view.setSelectionBehavior(QAbstractItemView.SelectRows)
        view.setSelectionMode(QAbstractItemView.SingleSelection)
        view.setEditTriggers(QAbstractItemView.NoEditTriggers)
        view.setTextElideMode(Qt.ElideMiddle)
        view.setWordWrap(False)
        view.verticalHeader().hide()
        view.setAlternatingRowColors(True)
        view.setAccessibleName("History" if history else "Downloads")
        model = proxy.sourceModel()
        columns = list(model.COLUMNS)
        if "Progress" in columns:
            view.setItemDelegateForColumn(columns.index("Progress"), ProgressDelegate(view))
        view.setItemDelegateForColumn(columns.index("Status"), StatusDelegate(view))
        # the selected row's colour comes from the theme's palette
        header = view.horizontalHeader()
        header.setSectionsMovable(True)
        header.setSectionsClickable(True)
        header.setSortIndicatorShown(True)
        header.setStretchLastSection(False)
        header.setSectionResizeMode(QHeaderView.Interactive)
        header.sectionClicked.connect(lambda section, v=view: self._header_clicked(v, section))
        header.setContextMenuPolicy(Qt.CustomContextMenu)
        header.customContextMenuRequested.connect(
            lambda pos, h=header: self._make_header_menu().exec(h.mapToGlobal(pos)))
        self._apply_table_layout(view, key)
        view.set_stretch_columns(columns.index("Name"), columns.index("Status"))
        view.setContextMenuPolicy(Qt.CustomContextMenu)
        view.customContextMenuRequested.connect(
            lambda pos, v=view, h=history: self._show_context_menu(v, h, pos))
        view.selectionModel().selectionChanged.connect(lambda *_a: self._update_buttons())
        return view

    @staticmethod
    def _text_width(view, text: str, air: int) -> int:
        """A column's width for `text`, with the cell's text margins and
        `air`, in the table's font."""
        margin = view.style().pixelMetric(QStyle.PM_FocusFrameHMargin, None, view) + 1
        return view.fontMetrics().horizontalAdvance(text) + 2 * margin + air

    @classmethod
    def size_column_min(cls, view) -> int:
        """The Size column's width for its widest text."""
        return cls._text_width(view, vm.SIZE_TEXT_WIDEST, 8)

    @classmethod
    def added_column_min(cls, view) -> int:
        """The Added column fits its widest date (its 130 px
        default was too narrow in Windows' wider font)."""
        dates = (time.strftime("%b 28 23:59", (2000, month, 28, 23, 59, 0, 0, 0, 0))
                 for month in range(1, 13))
        return cls._text_width(view, max(dates, key=view.fontMetrics().horizontalAdvance), 18)

    @staticmethod
    def _valid_layout(value, n: int) -> bool:
        return (isinstance(value, list) and len(value) == n
                and all(isinstance(x, int) and x >= 0 for x in value))

    def _apply_table_layout(self, view, key: str) -> None:
        columns = list(view.model().sourceModel().COLUMNS)
        widths = (getattr(self._app.settings, "column_widths", {}) or {}).get(key)
        order = (getattr(self._app.settings, "column_order", {}) or {}).get(key)
        if not self._valid_layout(widths, len(columns)):
            widths = [DEFAULT_WIDTHS.get(c, 100) for c in columns]
        widths = list(widths)
        floors = {}
        if "Size" in columns:      # "1023 KiB / ~1023 MiB" never clips
            floors[columns.index("Size")] = self.size_column_min(view)
        if "Added" in columns:
            floors[columns.index("Added")] = self.added_column_min(view)
        for i, floor in floors.items():
            widths[i] = max(widths[i], floor)
        share = (getattr(self._app.settings, "column_share", {}) or {}).get(key)
        share = share / 100 if isinstance(share, int) and 0 <= share <= 100 else None
        # the saved widths are the bases; the stretch columns add the extra
        view.set_base_widths(widths, share)
        for i, floor in floors.items():      # never shrunk below the text
            view.set_column_floor(i, floor)
        header = view.horizontalHeader()
        if self._valid_layout(order, len(columns)) and sorted(order) == list(range(len(columns))):
            for visual, logical in enumerate(order):
                header.moveSection(header.visualIndex(logical), visual)

    def _save_table_layout(self) -> None:
        widths = dict(getattr(self._app.settings, "column_widths", {}) or {})
        order = dict(getattr(self._app.settings, "column_order", {}) or {})
        shares = dict(getattr(self._app.settings, "column_share", {}) or {})
        for key, view in (("jobs", self.table),):
            n = view.model().columnCount()
            header = view.horizontalHeader()
            widths[key] = view.base_widths()     # not the stretched widths
            order[key] = [header.logicalIndex(v) for v in range(n)]
            shares[key] = int(round(view.share() * 100))
        self._app.settings.column_widths = widths
        self._app.settings.column_order = order
        self._app.settings.column_share = shares
        self._app.settings.sort_key = self._sort_key
        self._app.settings.sort_desc = self._sort_desc
        try:
            self._app.settings.save(automatic=True)
        except Exception:
            log.exception("could not save the table layout")

    def _header_clicked(self, view, section: int) -> None:
        column = view.model().sourceModel().COLUMNS[section].lower()
        if not column:
            return
        if column == self._sort_key:
            self._sort_desc = not self._sort_desc
        else:
            self._sort_key, self._sort_desc = column, column in ("added", "size", "progress")
        self._apply_sort()
        self._save_table_layout()

    def _apply_sort(self) -> None:
        self._sort_view(self.table)

    def _sort_view(self, view) -> None:
        order = Qt.DescendingOrder if self._sort_desc else Qt.AscendingOrder
        columns = [c.lower() for c in view.model().sourceModel().COLUMNS]
        section = columns.index(self._sort_key) if self._sort_key in columns \
            else columns.index("added")
        if view.model().queue_id is not None:      # a chosen queue: in its order
            section, order = columns.index("queue"), Qt.AscendingOrder
        view.model().sort(section, order)
        view.horizontalHeader().setSortIndicator(section, order)

    def _make_header_menu(self) -> QMenu:
        menu = QMenu(self)
        menu.addAction("Reset sort", self._reset_sort)
        return menu

    def _reset_sort(self) -> None:
        self._sort_key, self._sort_desc = DEFAULT_SORT
        self._apply_sort()
        self._save_table_layout()

    def _apply_filter(self, text: str) -> None:
        self.jobs_proxy.setFilterFixedString(text)

    def _live_facts(self, job) -> vm.RowFacts:
        connected = bool(self._server.has_clients())
        until = getattr(job, "waiting_until", None)
        left = (until - self._app.clock_now()) if until else None
        has_link = bool(self._app.engine.has_capture(job)
                        or self._app.engine.links.exists(job.id))
        facts = facts_from_job(job, has_link=has_link, connected=connected,
                               waiting_left=left, stopping=job.id in self._stopping,
                               runner_alive=self._app.engine.runner_alive(job.id))
        if job.state not in states.RESTING:     # the queue's or Settings' value
            facts.connections = self._app.queues.connections(job)
        facts.converting = job.id in self.__dict__.get("_converting", ())
        return facts

    def _row_facts(self, row: dict) -> vm.RowFacts:
        jid = row.get("id")
        state = states.normalise(row.get("state"))
        has_link = self._app.engine.links.can_continue(jid, state) \
            or self._app.engine.links.exists(jid)
        # a job the engine holds gives its byte count, but only while
        # it does not move (History is not refreshed by progress events)
        job = self._app.engine.job(jid)
        total = None
        if job is None:
            # a stopped row of an earlier session shows its
            # kept bytes and total once the startup scan counted them
            info = self._app.engine.kept_info(jid)
            bytes_done, total = info if info is not None else (None, None)
        else:
            moving = job.state in states.RUNNING
            bytes_done = None if moving else job.bytes_done
            total = None if moving else job.size_estimate
        facts = facts_from_row(row, has_link=has_link,
                               connected=bool(self._server.has_clients()),
                               bytes_done=bytes_done, total=total)
        facts.converting = jid in self.__dict__.get("_converting", ())
        return facts

    def _render_jobs(self) -> None:
        """The one list: the live downloads, then the
        stored rows no live download stands for."""
        self._render_timer.stop()
        self.render_count += 1
        every = self._app.engine.jobs()
        jobs = [j for j in every if j.id not in self._dismissed]
        all_facts = [self._live_facts(j) for j in jobs]
        live = {j.id for j in every}
        all_facts += [self._row_facts(r) for jid, r in self._history_rows.items()
                      if jid not in live and jid not in self._dismissed]
        self._name_queues(all_facts)
        before = self.jobs_model.structure_changes
        self.jobs_model.sync(all_facts)
        # a new place in a queue (a pause, a move) re-sorts when the
        # list is in queue order; plain progress never does
        places = {f.job_id: f.queue_pos for f in all_facts}
        moved, self._places = places != self._places, places
        in_queue_order = self.jobs_proxy.queue_id is not None or self._sort_key == "queue"
        if self.jobs_model.structure_changes != before or (moved and in_queue_order):
            # dataChanged never re-filters (dynamic filter off): a row moved
            # into or out of the shown queue needs this
            self.jobs_proxy.show_queue(self.jobs_proxy.queue_id)
            self._sort_view(self.table)     # new rows take their place; progress never re-sorts
        self._update_queue_panel()
        self.empty_label.setVisible(not all_facts)
        self.table.setVisible(bool(all_facts))
        self._update_status()
        self._update_buttons()

    def _name_queues(self, all_facts) -> None:
        """Each row's queue name and place number ("Main queue #2")."""
        names = {q.id: q.name for q in self._app.queues.all()}
        members: dict = {}
        for f in all_facts:
            if f.queue_id not in names:
                f.queue_id = None       # a deleted queue: shown in none
                continue
            f.queue = names[f.queue_id]
            members.setdefault(f.queue_id, []).append(f)
        for rows in members.values():
            for place, f in enumerate(sorted(rows, key=lambda f: (f.queue_pos, f.job_id)), 1):
                f.queue_place = place

    def _refresh_history(self) -> None:
        # every row: finished ones are already pruned to keep_success, and a
        # stopped one must never drop out of sight
        rows = self._app.history.recent(1_000_000)
        self._history_rows = {r["id"]: r for r in rows if r.get("id") is not None}
        self._render_jobs()
