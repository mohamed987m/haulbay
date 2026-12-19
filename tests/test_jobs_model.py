"""The Downloads/History table models update rows IN PLACE
(dataChanged; no row inserted, removed or rebuilt by progress), the proxy
keeps the selection by job id across sorting and updates, History follows
every state change, names show the typed name with the page title as
tooltip and right-to-left alignment, and no cell holds a widget."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication, QTableView  # noqa: E402

from app.ui import jobs_model as jm  # noqa: E402
from app.ui import view_model as vm  # noqa: E402


def f(job_id, state="downloading", **kw):
    base = dict(job_id=job_id, state=state, name=f"Clip {job_id}", page_title=f"Page {job_id}",
                live=True, has_link=True, segments_total=100)
    base.update(kw)
    return vm.RowFacts(**base)


class ModelCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.model = jm.JobsModel()
        self.proxy = jm.JobsProxy()
        self.proxy.setSourceModel(self.model)
        self.view = QTableView()
        self.view.setModel(self.proxy)
        self.view.setItemDelegateForColumn(jm.JOB_COLUMNS.index("Progress"),
                                           jm.ProgressDelegate(self.view))
        self.addCleanup(self.view.deleteLater)
        self.model.sync([f(1), f(2), f(3)])
        self.events = {"inserted": 0, "removed": 0, "reset": 0, "changed": 0}
        self.model.rowsInserted.connect(lambda *a: self._count("inserted"))
        self.model.rowsRemoved.connect(lambda *a: self._count("removed"))
        self.model.modelReset.connect(lambda *a: self._count("reset"))
        self.model.dataChanged.connect(lambda *a: self._count("changed"))

    def _count(self, key):
        self.events[key] += 1

    def selected_id(self):
        rows = self.view.selectionModel().selectedRows()
        return self.proxy.job_id_at(rows[0].row()) if rows else None


class InPlaceTest(ModelCase):
    def test_100_progress_updates_change_data_only(self):
        self.view.selectRow(self.proxy.row_of(2))
        for n in range(100):
            self.model.sync([f(1, segments_done=n), f(2, segments_done=n // 2), f(3)])
        self.assertEqual((self.events["inserted"], self.events["removed"],
                          self.events["reset"]), (0, 0, 0))
        self.assertGreater(self.events["changed"], 0)
        self.assertEqual(self.selected_id(), 2)
        self.assertEqual(self.model.facts(1).segments_done, 99)

    def test_an_unchanged_row_emits_nothing(self):
        self.model.sync([f(1), f(2), f(3)])
        self.assertEqual(self.events["changed"], 0)

    def test_a_new_job_inserts_one_row_and_a_gone_job_removes_one(self):
        self.model.sync([f(1), f(2), f(3), f(4)])
        self.model.sync([f(2), f(3), f(4)])
        self.assertEqual((self.events["inserted"], self.events["removed"]), (1, 1))

    def test_no_cell_holds_a_widget(self):
        for r in range(self.proxy.rowCount()):
            for c in range(self.proxy.columnCount()):
                self.assertIsNone(self.view.indexWidget(self.proxy.index(r, c)))


class SortAndSelectionTest(ModelCase):
    def test_selection_follows_the_job_across_sort_and_updates(self):
        self.view.selectRow(self.proxy.row_of(1))
        self.proxy.sort(0, Qt.DescendingOrder)
        self.assertEqual(self.proxy.job_id_at(0), 3)
        self.assertEqual(self.selected_id(), 1)
        self.model.sync([f(1, segments_done=50), f(2), f(3)])
        self.assertEqual(self.selected_id(), 1)
        self.proxy.sort(jm.JOB_COLUMNS.index("Progress"), Qt.DescendingOrder)
        self.assertEqual(self.proxy.job_id_at(0), 1)
        self.assertEqual(self.selected_id(), 1)

    def test_progress_does_not_resort_rows(self):
        self.proxy.sort(jm.JOB_COLUMNS.index("Progress"), Qt.DescendingOrder)
        order = [self.proxy.job_id_at(r) for r in range(3)]
        self.model.sync([f(1), f(2), f(3, segments_done=90)])
        self.assertEqual([self.proxy.job_id_at(r) for r in range(3)], order)

    def test_filter_by_name(self):
        self.proxy.setFilterFixedString("clip 2")
        self.assertEqual(self.proxy.rowCount(), 1)
        self.assertEqual(self.proxy.job_id_at(0), 2)


class CellsTest(ModelCase):
    def test_name_is_the_typed_name_with_the_page_title_as_tooltip(self):
        idx = self.proxy.index(self.proxy.row_of(1), 0)
        self.assertEqual(idx.data(Qt.DisplayRole), "Clip 1")
        self.assertEqual(idx.data(Qt.ToolTipRole), "Page 1")

    def test_rtl_name_is_right_aligned(self):
        self.model.sync([f(1, name="رحلة إلى البحر"), f(2), f(3)])
        idx = self.proxy.index(self.proxy.row_of(1), 0)
        self.assertTrue(idx.data(jm.RTL_ROLE))
        self.assertTrue(idx.data(Qt.TextAlignmentRole) & int(Qt.AlignRight))

    def test_columns_and_size(self):
        self.assertEqual(jm.JOB_COLUMNS, ("Name", "Size", "Progress", "Speed", "ETA",
                                          "Status", "Queue", "Range", "Quality", "Added"))
        self.model.sync([f(1, size_estimate=None), f(2), f(3)])
        idx = self.proxy.index(self.proxy.row_of(1), jm.JOB_COLUMNS.index("Size"))
        self.assertEqual(idx.data(), "unknown")


class HistoryFollowsStatesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def test_every_state_change_updates_the_row(self):
        model = jm.JobsModel()          # the one list's model
        model.sync([f(7, "queued")])
        changed = []
        model.dataChanged.connect(lambda *a: changed.append(1))
        for state in ("preparing", "downloading", "paused", "cancelled"):
            model.sync([f(7, state)])
        self.assertEqual(len(changed), 4)
        self.assertEqual(model.facts(7).state, "cancelled")

    def test_history_row_facts(self):
        row = {"id": 3, "state": "waiting", "title": "Page", "name": "Typed",
               "mode": "range", "start": 5.0, "end": 9.0, "size_bytes": 2048,
               "size_estimated": 1}
        facts = jm.facts_from_row(row, has_link=True, connected=False)
        self.assertEqual((facts.state, facts.name, facts.page_title), ("needs_link", "Typed", "Page"))
        self.assertEqual((facts.size, facts.size_estimate), (0, 2048))
        self.assertTrue(facts.range_text.startswith("00:00:05") or "05" in facts.range_text)


if __name__ == "__main__":
    unittest.main()
