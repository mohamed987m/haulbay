"""The Size column shows "downloaded / total" while a
download is unfinished ("20.3 / ~105 MiB", the unit once when both parts
share it), only the real size when done, an explanation of the estimated
total on hover, the engine's real byte count updated in place, and Size
sorting by the total with known sizes first in both directions."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.ui import jobs_model as jm  # noqa: E402
from app.ui import view_model as vm  # noqa: E402

KIB, MIB = 1024, 1024 * 1024
TOTAL = 105 * MIB


def facts(state="downloading", job_id=1, **kw):
    base = dict(job_id=job_id, state=state, name=f"Clip {job_id}", page_title="Page",
                live=True, has_link=True, segments_total=100)
    base.update(kw)
    return vm.RowFacts(**base)


class FormatMatrixTest(unittest.TestCase):
    def test_the_format_matrix(self):
        cases = [
            # (state, bytes_done, size, size_estimate) -> text
            (("downloading", int(20.3 * MIB), 0, TOTAL), "20.3 / ~105 MiB"),
            (("downloading", 850 * KIB, 0, TOTAL), "850 KiB / ~105 MiB"),
            (("downloading", 0, 0, TOTAL), "0 / ~105 MiB"),
            (("downloading", int(20.3 * MIB), 0, None), "20.3 MiB / ?"),
            (("downloading", 0, 0, None), "0 B / ?"),
            (("paused", 5 * MIB, 0, TOTAL), "5 / ~105 MiB"),
            (("cancelled", int(1.5 * MIB), 0, 2 * 1024 * MIB), "1.5 MiB / ~2 GiB"),
            (("failed", 300, 0, TOTAL), "300 B / ~105 MiB"),
            (("needs_link", 0, 0, TOTAL), "0 / ~105 MiB"),
            (("done", 10 * MIB, 96 * MIB, TOTAL), "96.0 MiB"),
        ]
        for (state, done, size, est), want in cases:
            with self.subTest(state=state, done=done, est=est):
                got = vm.size_text(facts(state, bytes_done=done, size=size,
                                         size_estimate=est))
                self.assertEqual(got, want)

    def test_unknown_downloaded_amount_keeps_the_estimate(self):
        # an earlier session's row that the engine does not hold: nothing
        # is known about its parts, so only the estimated total is shown
        self.assertEqual(vm.size_text(facts("cancelled", bytes_done=None,
                                            size_estimate=TOTAL)), "~105 MiB")
        self.assertEqual(vm.size_text(facts("failed", bytes_done=None,
                                            size_estimate=None)), "unknown")

    def test_tooltip_on_an_unfinished_total_only(self):
        # the hover says how the total was estimated (no quality = rough)
        tip = vm.SIZE_TOOLTIPS[1]
        self.assertEqual(vm.size_tooltip(facts(bytes_done=MIB, size_estimate=TOTAL)), tip)
        self.assertEqual(vm.size_tooltip(facts(bytes_done=MIB, size_estimate=None)), "")
        self.assertEqual(vm.size_tooltip(facts("done", size=TOTAL, size_estimate=TOTAL)), "")


class StatedRangeTest(unittest.TestCase):
    def test_the_hover_states_the_range_of_an_estimated_total(self):
        # the total's error bar is stated, so the user sees how
        # sure it is ("~105 MiB" alone looked firm when it was 50 % off)
        tip = vm.size_tooltip(facts(bytes_done=MIB, size_estimate=TOTAL, size_quality=2,
                                    size_error=30 * MIB))
        self.assertIn("Likely between 75 and 135 MiB", tip)
        # never below what is already on disk
        tip = vm.size_tooltip(facts(bytes_done=90 * MIB, size_estimate=TOTAL, size_quality=2,
                                    size_error=30 * MIB))
        self.assertIn("between 90 and 135 MiB", tip)
        # review 16I: a bar as large as the total says nothing: the plain hover
        self.assertEqual(vm.size_tooltip(facts(bytes_done=MIB, size_estimate=TOTAL, size_quality=2,
                                               size_error=TOTAL)), vm.SIZE_TOOLTIPS[2])
        tip = vm.size_tooltip(facts(bytes_done=140 * MIB, size_estimate=TOTAL, size_quality=2,
                                    size_error=30 * MIB))
        self.assertNotIn("between 140 and 135", tip)
        # no error known: the plain hover
        self.assertEqual(vm.size_tooltip(facts(bytes_done=MIB, size_estimate=TOTAL, size_quality=2)),
                         vm.SIZE_TOOLTIPS[2])

    def test_the_job_row_carries_the_error(self):
        from app import file_jobs
        from app.ui import jobs_model
        url = "http://127.0.0.1:9/v.m3u8"
        job = file_jobs.new_file_job(url, capture=file_jobs.capture_for(url), out_dir="/nonexistent")
        job.id, job.size_error = 1, 30 * MIB
        facts = jobs_model.facts_from_job(job, has_link=True, connected=True)
        self.assertEqual(facts.size_error, 30 * MIB)


class ModelTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.model = jm.JobsModel()
        self.proxy = jm.JobsProxy()
        self.proxy.setSourceModel(self.model)
        self.size = jm.JOB_COLUMNS.index("Size")

    def text(self, jid, role=Qt.DisplayRole):
        return self.proxy.index(self.proxy.row_of(jid), self.size).data(role)

    def test_downloaded_bytes_update_in_place(self):
        self.model.sync([facts(job_id=1, bytes_done=MIB, size_estimate=TOTAL)])
        changes = self.model.structure_changes
        self.model.sync([facts(job_id=1, bytes_done=int(20.3 * MIB), size_estimate=TOTAL)])
        self.assertEqual(self.text(1), "20.3 / ~105 MiB")
        self.assertEqual(self.model.structure_changes, changes, "no row was rebuilt")
        self.assertIn("exact size is known", self.text(1, Qt.ToolTipRole))

    def test_sort_by_total_with_known_sizes_first(self):
        rows = [facts(job_id=1, bytes_done=90 * MIB, size_estimate=None),
                facts(job_id=2, bytes_done=MIB, size_estimate=200 * MIB),
                facts("done", job_id=3, size=50 * MIB),
                facts(job_id=4, bytes_done=0, size_estimate=100 * MIB)]
        self.model.sync(rows)
        order = lambda: [self.proxy.job_id_at(r) for r in range(self.proxy.rowCount())]  # noqa: E731
        self.proxy.sort(self.size, Qt.AscendingOrder)
        self.assertEqual(order(), [3, 4, 2, 1])
        self.proxy.sort(self.size, Qt.DescendingOrder)
        self.assertEqual(order(), [2, 4, 3, 1], "the unknown total stays last")

    def test_history_rows(self):
        done = jm.facts_from_row({"id": 7, "state": "done", "size_bytes": 96 * MIB,
                                  "size_estimated": 0}, has_link=False, connected=True)
        self.assertEqual(vm.size_text(done), "96.0 MiB")
        old = jm.facts_from_row({"id": 8, "state": "cancelled", "size_bytes": TOTAL,
                                 "size_estimated": 1}, has_link=True, connected=True)
        self.assertIsNone(old.bytes_done, "an earlier session's parts are not counted")
        self.assertEqual(vm.size_text(old), "~105 MiB")
        held = jm.facts_from_row({"id": 9, "state": "cancelled", "size_bytes": TOTAL,
                                  "size_estimated": 1}, has_link=True, connected=True,
                                 bytes_done=int(20.3 * MIB))
        self.assertEqual(vm.size_text(held), "20.3 / ~105 MiB")


if __name__ == "__main__":
    unittest.main()
