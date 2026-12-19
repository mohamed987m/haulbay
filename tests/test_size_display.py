"""What the user sees of a size.

- the bar is the share of MEDIA TIME done (exact, monotone), not the share
  of parts;
- "~" only while the error bar is above 2 % (MEASURED means within 2 %);
- before measurement the dialog shows a range from the declared rates
  (AVERAGE-BANDWIDTH guess to BANDWIDTH upper end) or only the upper end,
  never BANDWIDTH x duration as one "about" number."""

import os
import sys
import unittest
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app.core import size_estimate  # noqa: E402
from app.core.job import SegTask  # noqa: E402
from app.hls import size as hls_size  # noqa: E402
from app.ui import view_model as vm  # noqa: E402

MIB = 1024 * 1024


def facts(**kw):
    base = dict(job_id=1, state="downloading", name="v", page_title="")
    base.update(kw)
    return vm.RowFacts(**base)


class MediaTimeProgressTest(unittest.TestCase):
    def job(self, durations):
        tasks = [SegTask("v", 10 + i, f"u{i}", f"/nonexistent/v{i}.seg", None)
                 for i in range(len(durations))]
        job = SimpleNamespace(size_progress={}, size_sampler=None, size_sample=None)
        size_estimate.start(job, tasks, [], {"v": durations})
        return job, tasks

    def test_the_share_is_media_time_not_parts(self):
        job, tasks = self.job([30.0, 2.0, 2.0, 2.0, 4.0])
        self.assertEqual(size_estimate.media_share(job), 0.0)
        size_estimate.count_part(job, tasks[0], 100)
        self.assertAlmostEqual(size_estimate.media_share(job), 30 / 40)
        size_estimate.count_part(job, tasks[4], 100)
        self.assertAlmostEqual(size_estimate.media_share(job), 34 / 40)

    def test_no_plan_has_no_share(self):
        job = SimpleNamespace(size_progress={}, size_sampler=None, size_sample=None)
        self.assertIsNone(size_estimate.media_share(job))

    def test_the_bar_uses_the_media_share(self):
        self.assertEqual(vm.progress(facts(segments_done=1, segments_total=5, media_share=0.75)), 75)
        self.assertEqual(vm.progress(facts(segments_done=1, segments_total=5)), 20)
        self.assertEqual(vm.progress(facts(state="done", media_share=0.5)), 100)


class TildeTest(unittest.TestCase):
    def test_a_total_within_two_percent_has_no_tilde(self):
        within = facts(bytes_done=10 * MIB, size_estimate=100 * MIB,
                       size_quality=hls_size.MEASURED)
        self.assertEqual(vm.size_text(within), "10 / 100 MiB")
        sampled = facts(bytes_done=10 * MIB, size_estimate=100 * MIB,
                        size_quality=hls_size.SAMPLED)
        self.assertEqual(vm.size_text(sampled), "10 / ~100 MiB")

    def test_the_measured_tooltip_says_within_two_percent(self):
        self.assertIn("2 %", vm.SIZE_TOOLTIPS[hls_size.MEASURED])


class MeasuredTextTest(unittest.TestCase):
    """The declared range is gone (a declared rate is
    never shown); the form shows the measured download size and, for TS
    parts, the file range of E5 re-decided."""

    def answer(self, total, quality=2, why=""):
        from types import SimpleNamespace
        return SimpleNamespace(total=total, quality=quality, why=why)

    def test_a_measured_answer_or_unknown_with_its_reason(self):
        self.assertEqual(vm.measured_size_text(self.answer(100 * MIB))[0], "~100 MiB")
        self.assertEqual(vm.measured_size_text(self.answer(100 * MIB, 3))[0], "100.0 MiB")
        self.assertEqual(vm.measured_size_text(self.answer(0, 1, "refused")),
                         (vm.SIZE_UNKNOWN, "refused"))
        self.assertEqual(vm.measured_size_text(None)[0], vm.SIZE_UNKNOWN)

    def test_ts_parts_also_name_the_file_range(self):
        from types import SimpleNamespace
        ts = {"v": SimpleNamespace(init_map=None)}
        self.assertEqual(vm.form_size_text(100 * MIB, 2, ts),
                         "~100 MiB to download (file about 83 to 97 MiB)")

    def test_fmp4_parts_show_the_download_size_only(self):
        from types import SimpleNamespace
        fmp4 = {"v": SimpleNamespace(init_map=("init.mp4", None))}
        self.assertEqual(vm.form_size_text(100 * MIB, 2, fmp4), "~100 MiB")


if __name__ == "__main__":
    unittest.main()
