"""The size model (tests/size_model.py) reproduces the tables
of RESEARCH_size_estimation.md section 5, and its "today" method is the
app's estimator, before the model is used to tune a new one.

Tolerance for an error figure: within 3 points or 20 % of the research
value, whichever is larger (the research ran 4,000 trials per row; this
runs fewer to stay fast, and its script was never committed). The "runs
with 2+ drops" column is matched loosely (within 20 points, and on the
right side: common for prefix methods, none for nearest parts), because
the research does not say how often it looked at the shown total."""

import os
import random
import statistics
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import size_model as m  # noqa: E402
from app.hls import size as hls_size  # noqa: E402

# research section 5, table A: (median, p90) in %
TABLE_A = {
    ("stationary", "first"): {5: (29, 65), 8: (27, 61), 20: (24, 58)},
    ("stationary", "random"): {5: (13, 31), 8: (10, 25), 20: (6, 15)},
    ("stationary", "spread"): {5: (10, 24), 8: (6, 15), 20: (3, 6)},
    ("start", "first"): {5: (43, 140), 8: (41, 135), 20: (44, 124)},
    ("start", "spread"): {5: (10, 24), 8: (7, 16), 20: (3, 6)},
    ("varied", "spread"): {5: (16, 39), 8: (12, 28), 20: (7, 17)},
    ("varied", "spread_rate"): {5: (10, 26), 8: (7, 18), 20: (4, 9)},
}
# tables B and C: p90 in % before the download (0) and at 5/10/25/50/75 %,
# then the % of runs with 2+ drops of 5 % or more
TABLE_B = {
    "stationary": ({0.05: 59, 0.10: 52, 0.25: 39, 0.50: 24, 0.75: 13}, 49),
    "start": ({0.05: 125, 0.10: 114, 0.25: 52, 0.50: 25, 0.75: 13}, 80),
    "varied": ({0.05: 61, 0.10: 53, 0.25: 39, 0.50: 24, 0.75: 13}, 47),
}
TABLE_C = {
    ("stationary", "pooled"): ({0.0: 6, 0.10: 31, 0.25: 30, 0.50: 21, 0.75: 12}, 49),
    ("stationary", "nearest"): ({0.0: 6, 0.10: 6, 0.25: 5, 0.50: 4, 0.75: 3}, 0),
    ("start", "pooled"): ({0.0: 6, 0.10: 67, 0.25: 42, 0.50: 23, 0.75: 12}, 68),
    ("start", "nearest"): ({0.0: 6, 0.10: 6, 0.25: 5, 0.50: 4, 0.75: 3}, 0),
    ("varied", "pooled"): ({0.0: 9, 0.10: 31, 0.25: 30, 0.50: 21, 0.75: 12}, 49),
    ("varied", "nearest"): ({0.0: 7, 0.10: 6, 0.25: 6, 0.50: 5, 0.75: 3}, 0),
}
TRIALS_A = 1000
TRIALS_RUN = 400
_cache: dict = {}


def running(scenario, method):
    key = (scenario, method)
    if key not in _cache:
        _cache[key] = m.running_table(scenario, method, trials=TRIALS_RUN)
    return _cache[key]


class Close:
    def assert_close(self, got_fraction, research_percent, label):
        got = got_fraction * 100
        allowed = max(3.0, 0.2 * research_percent)
        self.assertLessEqual(abs(got - research_percent), allowed,
                             f"{label}: model {got:.1f} % vs research {research_percent} %")

    def assert_drops(self, got_fraction, research_percent, label):
        got = got_fraction * 100
        self.assertLessEqual(abs(got - research_percent), 20.0,
                             f"{label} 2+ drops: model {got:.0f} % vs research {research_percent} %")
        if research_percent == 0:
            self.assertLessEqual(got, 2.0, label)
        else:
            self.assertGreaterEqual(got, 35.0, f"{label}: drops must be common")


class StreamTest(unittest.TestCase):
    def test_the_same_seed_gives_the_same_stream(self):
        a = m.make_stream(random.Random(5), "varied")
        b = m.make_stream(random.Random(5), "varied")
        self.assertEqual(a, b)
        self.assertNotEqual(a, m.make_stream(random.Random(6), "varied"))

    def test_rate_spread_and_persistence(self):
        rng = random.Random(11)
        cvs, lags = [], []
        for _ in range(200):
            sizes, durations = m.make_stream(rng, "stationary", parts=600)
            rates = [s / d for s, d in zip(sizes, durations)]
            cvs.append(statistics.pstdev(rates) / statistics.fmean(rates))
            logs = [__import__("math").log(r) for r in rates]
            mean = statistics.fmean(logs)
            num = sum((a - mean) * (b - mean) for a, b in zip(logs, logs[1:]))
            lags.append(num / sum((x - mean) ** 2 for x in logs))
        # one stream's CV is below the population's (persistence): about 0.4
        self.assertAlmostEqual(statistics.fmean(cvs), 0.40, delta=0.08)
        self.assertAlmostEqual(statistics.fmean(lags), m.PERSISTENCE, delta=0.03)

    def test_scenarios(self):
        sizes, durations = m.make_stream(random.Random(1), "start")
        self.assertEqual(len(sizes), m.PARTS)
        self.assertEqual(set(durations), {m.PART_SECONDS})
        _s, varied = m.make_stream(random.Random(1), "varied")
        self.assertTrue(all(2.0 <= d <= 10.0 for d in varied))
        self.assertGreater(len(set(varied)), 250)
        with self.assertRaises(ValueError):
            m.make_stream(random.Random(1), "live")

    def test_sample_choices(self):
        self.assertEqual(m.spread_centre(5, 300), [30, 90, 150, 210, 270])
        self.assertEqual(m.spread_ends(5, 300), [0, 75, 150, 224, 299])
        self.assertEqual(m.first_n(3), [0, 1, 2])
        self.assertEqual(len(set(m.random_n(random.Random(1), 20))), 20)

    def test_drops_count_falls_of_five_percent(self):
        self.assertEqual(m.drops([100, 96, 90, 91, 80]), 2)
        self.assertEqual(m.drops([100, 101, 102]), 0)


class TableATest(Close, unittest.TestCase):
    def test_sampling_rows(self):
        for (scenario, method), row in TABLE_A.items():
            for n, (median, p90) in row.items():
                with self.subTest(scenario=scenario, method=method, n=n):
                    got_median, got_p90 = m.sample_table(scenario, method, n,
                                                         trials=TRIALS_A)
                    label = f"A {scenario} {method} n={n}"
                    self.assert_close(got_median, median, label + " median")
                    self.assert_close(got_p90, p90, label + " p90")


class TableBTest(Close, unittest.TestCase):
    def test_prefix_rows(self):
        for scenario, (row, drops) in TABLE_B.items():
            got = running(scenario, "prefix")
            for share, p90 in row.items():
                with self.subTest(scenario=scenario, at=share):
                    self.assert_close(got[share], p90, f"B {scenario} at {share:.0%}")
            self.assert_drops(got["drops2"], drops, f"B {scenario}")


class TableCTest(Close, unittest.TestCase):
    def test_combined_rows(self):
        for (scenario, method), (row, drops) in TABLE_C.items():
            got = running(scenario, method)
            for share, p90 in row.items():
                with self.subTest(scenario=scenario, method=method, at=share):
                    self.assert_close(got[share], p90, f"C {scenario} {method} at {share:.0%}")
            self.assert_drops(got["drops2"], drops, f"C {scenario} {method}")


class TodayTest(Close, unittest.TestCase):
    """Today's estimator (5 spread samples, count mean, pooled with the
    downloaded prefix): the model's version IS the app's, and it shows what
    the user saw (an error near the 5-spread row before the start, worse
    early on, and 2+ visible drops in about half the runs or more)."""

    def test_the_model_matches_the_app_estimator(self):
        """The app's estimator is now the model's nearest-parts
        method (it was `today_total` at first; that method stays in the
        model as the baseline)."""
        rng = random.Random(21)
        for _ in range(20):
            sizes, durations = m.make_stream(rng, "varied")
            sizes = [max(1, round(s * 1000)) for s in sizes]
            picks = hls_size.sample_order(len(sizes))
            sample = {"v": hls_size.TrackSizes(count=len(sizes),
                                               samples=[sizes[i] for i in picks],
                                               init=0, positions=picks,
                                               durations=durations)}
            for done in (0, 1, 7, 30, 150, 299, 300):
                progress = {"v": (done, sum(sizes[:done]), len(sizes), 0,
                                  {i: sizes[i] for i in range(done)}, durations)}
                app_total, _q = hls_size.running_total(progress, sample)
                model = m.nearest_total(sizes, durations, set(picks) | set(range(done)))
                self.assertLessEqual(abs(app_total - model), 1, (done, app_total, model))

    def test_before_the_start_it_is_the_five_spread_row(self):
        _median, p90 = m.sample_table("stationary", "today", 5, trials=TRIALS_A)
        self.assert_close(p90, 24, "today stationary before the start")

    def test_it_gets_worse_early_and_drops_often(self):
        for scenario in m.SCENARIOS:
            got = running(scenario, "today")
            with self.subTest(scenario=scenario):
                self.assertGreater(got[0.10], got[0.0], "the prefix pulls it away")
                self.assertGreaterEqual(got["drops2"], 0.40)
                self.assert_close(got[0.75], TABLE_B[scenario][0][0.75],
                                  f"today {scenario} at 75 %")
                # what a new estimator must beat: the nearest-parts method at 10 %
                self.assertGreater(got[0.10], 3 * running(scenario, "nearest")[0.10])


if __name__ == "__main__":
    unittest.main()
