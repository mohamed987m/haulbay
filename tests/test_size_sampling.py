"""The size estimator (the HEAD-first sampler
was removed: it got nothing on real sites; the parts are
now measured whole, tests/test_size_measure.py).

- anytime order: first, last, then bit-reversal; every prefix spread
  (the chosen quality refines in this order);
- model acceptance with the APP's functions (size research D9, tuned and
  as set): p90 error before the start <= 8 %, at 25 %
  downloaded <= 7 % (the proposal was 6 %; measured 5.5-6.3 % with 1000
  trials), at most one downward revision above 5 % per run."""

import os
import random
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import size_model as m  # noqa: E402
from app.hls import size as hls_size  # noqa: E402

TRIALS = 600
BEFORE_P90 = 0.08
AT_25_P90 = 0.07


def parts(n, track="v"):
    return [(f"{track}{i}", {}, None) for i in range(n)]


class OrderTest(unittest.TestCase):
    def test_every_prefix_is_spread(self):
        count = 300
        order = hls_size.sample_order(count)
        self.assertEqual(order[:2], [0, count - 1])
        for k in (3, 5, 9, 17):
            gaps = [b - a for a, b in zip(sorted(order[:k]), sorted(order[:k])[1:])]
            self.assertLessEqual(max(gaps), 2 * count / (k - 1), k)

    def test_short_tracks_are_asked_whole(self):
        self.assertEqual(sorted(hls_size.sample_order(7)), list(range(7)))
        self.assertEqual(hls_size.sample_order(1), [0])
        self.assertEqual(hls_size.sample_order(0), [])


class ReviewFixTest(unittest.TestCase):
    """A size bug never fails a download."""

    def jobish(self, n=60):
        from types import SimpleNamespace
        from app.core.job import SegTask
        from app.hls.capture import Capture
        tasks = [SegTask("v", i, f"v{i}", f"/nonexistent/v{i}.seg", None) for i in range(n)]
        asked = []

        class Cap(Capture):
            def replay(self, url=None):
                asked.append(url)
                return {}

        job = SimpleNamespace(size_progress={},
                              size_estimate=None, capture=Cap())
        return job, tasks, asked

    def test_a_size_bug_never_fails_the_download(self):
        from app.core import size_estimate
        from unittest import mock
        job, tasks, _asked = self.jobish(10)
        size_estimate.start(job, tasks, [], {"v": [4.0] * 10})
        # a first total needs MIN_FOR_ERROR parts on disk
        for task in tasks[:hls_size.MIN_FOR_ERROR]:
            size_estimate.count_part(job, task, 100)
        with mock.patch.object(hls_size, "estimate", side_effect=IndexError("bug")):
            self.assertEqual(size_estimate.update(job)[0], False)
        better, total, _q = size_estimate.update(job)
        self.assertTrue(better)
        self.assertEqual(total, 1000)

    def test_durations_shorter_than_the_parts_do_not_raise(self):
        sample = {"v": hls_size.TrackSizes(30, [100, 120], 0, [5, 15], [2.0])}
        total, _err = hls_size.estimate({}, sample)
        self.assertGreater(total, 0)


class ChangeRuleTest(unittest.TestCase):
    def test_a_change_inside_the_error_bar_is_not_shown(self):
        self.assertTrue(hls_size.worth_showing(None, 100, 50))
        self.assertFalse(hls_size.worth_showing(100, 140, 50))
        self.assertTrue(hls_size.worth_showing(100, 160, 50))
        self.assertTrue(hls_size.worth_showing(100, 101, 0), "an exact total is always shown")
        self.assertFalse(hls_size.worth_showing(100, None, 0))


class ModelAcceptanceTest(unittest.TestCase):
    def run_scenario(self, scenario):
        rng = random.Random(f"S1/{scenario}")
        before, at25, worst = [], [], 0
        for _ in range(TRIALS):
            sizes, durations = m.make_stream(rng, scenario)
            sizes = [max(1, round(s * 1000)) for s in sizes]
            true, n = sum(sizes), len(sizes)
            picks = hls_size.sample_order(n)
            sample = {"v": hls_size.TrackSizes(n, [sizes[i] for i in picks], 0, picks, durations)}
            shown, downs = None, 0
            for share in (0.0,) + m.SHOWN_AT + (1.0,):
                done = round(share * n)
                progress = {"v": (done, sum(sizes[:done]), n, 0,
                                  {i: sizes[i] for i in range(done)}, durations)}
                total, err = hls_size.estimate(progress, sample)
                if share == 0.0:
                    before.append(abs(total / true - 1))
                if share == 0.25:
                    at25.append(abs(total / true - 1))
                if hls_size.worth_showing(shown, total, err):
                    downs += bool(shown) and total < shown * (1 - m.DROP)
                    shown = total
            self.assertEqual(shown, true, "the last total is exact")
            worst = max(worst, downs)
        return m.quantile(before, 0.9), m.quantile(at25, 0.9), worst

    def test_targets(self):
        for scenario in m.SCENARIOS:
            with self.subTest(scenario=scenario):
                before, at25, worst = self.run_scenario(scenario)
                self.assertLessEqual(before, BEFORE_P90, f"before the start {before:.3f}")
                self.assertLessEqual(at25, AT_25_P90, f"at 25 % {at25:.3f}")
                self.assertLessEqual(worst, 1, "more than one visible drop")


if __name__ == "__main__":
    unittest.main()
