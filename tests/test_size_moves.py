"""The row's size on streams of unlike
parts, shaped like the user's three records (numbers only):

    r1:  117 parts, 115 KiB-5311 KiB, median 1403 KiB, neighbours alike 0.53
    r2:  116 parts,  27 KiB-4569 KiB, median 1448 KiB, neighbours alike 0.38
    062: 113 parts,  92 KiB-5749 KiB, median 1524 KiB, neighbours alike 0.30

(the log-size spread of each, 0.65 / 0.47 / 0.32, follows from its mean
part over its median part). The first total is the Download window's
2-part total (the user pressed Download before the refinement ran: the
records say "samples: video 2"; 0.6.3 showed it 56 % and 19 % off for half
the download). The download must fetch a spread sample of its own parts
first, the total's error bar must be honest, and the total moves whenever
it leaves the new value's bar.

Seeded and pure (no network): the real `engine_fetch.interleaved` decides
the order, the real `core/size_estimate` decides what the row shows."""

import math
import random
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.core import size_estimate  # noqa: E402
from app.core.engine_fetch import interleaved  # noqa: E402
from app.hls import size as hls_size  # noqa: E402

KIB = 1024
SECONDS = 8.3
SHAPES = {  # parts, neighbour likeness, smallest, largest, median, log spread
    "r1": (117, 0.5, 115 * KIB, 5311 * KIB, 1403 * KIB, 0.65),
    "r2": (116, 0.4, 27 * KIB, 4569 * KIB, 1448 * KIB, 0.47),
    "062": (113, 0.3, 92 * KIB, 5749 * KIB, 1524 * KIB, 0.32),
}
SEEDS = 40


def stream(shape: str, seed: int) -> list[int]:
    n, rho, lo, hi, med, sigma = SHAPES[shape]
    rng, x, out = random.Random(f"{shape}/{seed}"), 0.0, []
    for _ in range(n):
        x = rho * x + math.sqrt(1 - rho * rho) * rng.gauss(0, sigma)
        out.append(int(min(hi, max(lo, med * math.exp(x)))))
    return out


def window_total(parts: list[int]) -> int:
    """The Download window's quick answer: 2 parts (F1-2 positions)."""
    pos = hls_size.measure_positions(len(parts))
    sample = {"v": hls_size.TrackSizes(len(parts), [parts[p] for p in pos], 0, pos,
                                       [SECONDS] * len(parts))}
    return hls_size.estimate({}, sample)[0]


def download(parts: list[int]):
    """Every part in the engine's order; returns per part done: (shown
    total, its stated error bar), and the visible moves over 5 %."""
    tasks = [SimpleNamespace(track="v", index=i, skip=False, out_path=f"v{i}") for i in range(len(parts))]
    job = SimpleNamespace(size_estimate=window_total(parts), size_quality=hls_size.SAMPLED,
                          size_progress={})
    size_estimate.start(job, tasks, [], {"v": [SECONDS] * len(parts)})
    shown_err = job.size_estimate          # 2 parts: no bar to trust (100 %)
    trace, moves, drops = [], 0, 0
    for task in interleaved(tasks, []):
        size_estimate.count_part(job, task, parts[task.index])
        better, total, quality = size_estimate.update(job)
        if better:
            if abs(total / job.size_estimate - 1) > 0.05:
                moves += 1
                drops += total < job.size_estimate
            job.size_estimate, job.size_quality = total, quality
            shown_err = size_estimate.error(job)
        trace.append((job.size_estimate, shown_err))
    return trace, moves, drops


def p90(values):
    values = sorted(values)
    return values[int(0.9 * (len(values) - 1))]


class SpreadFirstTest(unittest.TestCase):
    def test_the_download_fetches_a_spread_sample_first(self):
        tasks = [SimpleNamespace(track="v", index=i, skip=False) for i in range(100)]
        first = [t.index for t in interleaved(tasks, [])[:hls_size.SAMPLES_PER_TRACK]]
        self.assertEqual(first[:2], [0, 99], "the first and the last part first")
        self.assertGreater(max(first), 90)
        self.assertGreaterEqual(len({p // 10 for p in first}), 9, "spread over the whole video")


class OrderTest(unittest.TestCase):
    def test_init_first_then_both_tracks_spread_then_media_order(self):
        # review 16I: video and audio together, init parts, a short track
        init = [SimpleNamespace(track="i", index=0, out_path="init-v"),
                SimpleNamespace(track="i", index=0, out_path="init-a")]
        video = [SimpleNamespace(track="v", index=i) for i in range(60)]
        audio = [SimpleNamespace(track="a", index=i) for i in range(4)]
        order = interleaved(init[:1] + video, init[1:] + audio)
        self.assertEqual(len(order), 66)
        self.assertEqual({id(t) for t in order}, {id(t) for t in init + video + audio})
        self.assertEqual([t.track for t in order[:2]], ["i", "i"])
        self.assertEqual([(t.track, t.index) for t in order[2:4]], [("v", 0), ("a", 0)])
        rest = [t.index for t in order if t.track == "v"][hls_size.SAMPLES_PER_TRACK:]
        self.assertEqual(rest, sorted(rest), "after the sample: media order")


class ReviewTest(unittest.TestCase):
    def test_no_known_part_inside_the_track_does_not_raise(self):
        self.assertEqual(len(hls_size.part_estimates([1.0] * 3, 3, {7: 100})), 3)
        self.assertEqual(hls_size.part_estimates([], 0, {1: 100}), [])

    def test_the_error_never_raises(self):
        from unittest import mock
        job = SimpleNamespace(size_progress={"v": [1, 10, 3, 0, {0: 10}, [1.0] * 3, 0]})
        with mock.patch.object(hls_size, "estimate", side_effect=IndexError("bug")):
            self.assertEqual(size_estimate.error(job), 0)

    def test_a_surer_window_answer_replaces_a_rough_one(self):
        from app.core.stream_size import StreamSize
        rough = StreamSize(total=100, quality=hls_size.SAMPLED, error=100)
        surer = StreamSize(total=110, quality=hls_size.SAMPLED, error=20)
        self.assertTrue(surer.replaces(rough))
        self.assertFalse(StreamSize(total=110, quality=2, error=20).replaces(
            StreamSize(total=100, quality=2, error=15)), "equally sure: no wobble")


class HonestSizeTest(unittest.TestCase):
    def runs(self, shape):
        out = []
        for seed in range(SEEDS):
            parts = stream(shape, seed)
            trace, moves, drops = download(parts)
            out.append((sum(parts), trace, moves, drops))
        return out

    def test_accurate_early_honest_and_few_moves(self):
        for shape in SHAPES:
            runs = self.runs(shape)
            with self.subTest(shape=shape):
                self.assertTrue(all(t[-1][0] == truth for truth, t, _m, _d in runs), "ends exact")
                # the user's 0.6.2 record: 14 drops over 5 % in one download
                drops = [d for *_x, d in runs]
                moves = [m for _t, _x, m, _d in runs]
                self.assertLessEqual(sum(drops) / len(drops), 1.5, "drops over 5 %, on average")
                self.assertLessEqual(max(drops), 4, "drops over 5 % in one download")
                self.assertLessEqual(sum(moves) / len(moves), 3.0, "moves over 5 %, on average")
                for share, limit in ((0.25, 0.30), (0.5, 0.20), (0.75, 0.15)):
                    errs = [abs(t[round(share * len(t)) - 1][0] / truth - 1) for truth, t, _m, _d in runs]
                    self.assertLessEqual(p90(errs), limit, f"p90 error at {share:.0%}")
                inside = [sum(abs(s - truth) <= e for s, e in t[:-1]) / (len(t) - 1)
                          for truth, t, _m, _d in runs]
                self.assertGreaterEqual(sum(inside) / len(inside), 0.90,
                                        "the shown total outside its own stated range too often")


class PartEstimatesTest(unittest.TestCase):
    """Review 16H: the estimator itself. Between two known parts their mean
    rate; before the first or past the last known part the mean rate
    of all known parts; a zero duration counts as one second."""

    def test_head_tail_and_middle(self):
        secs = [2.0] * 6
        got = hls_size.part_estimates(secs, 6, {1: 100, 3: 300})
        mean = (100 + 300) / 4.0
        self.assertEqual(got[1], 100)
        self.assertEqual(got[3], 300)
        self.assertEqual(got[2], (50 + 150) / 2 * 2)
        for p in (0, 4, 5):
            self.assertEqual(got[p], mean * 2)

    def test_a_short_last_part_gives_no_rate(self):
        # the spread sample fetches the last part early; a stream's
        # last part is often a sliver (0.02 s of audio) whose bytes per second
        # are far above the rest: it must not set the rate of other parts
        secs = [2.0] * 30 + [0.02]
        known = {0: 40_000, 15: 40_000, 30: 600}
        total, err = hls_size.estimate({"a": (3, 80_600, 31, 0, known, secs)}, None)
        self.assertLess(abs(total - 30 * 40_000) / (30 * 40_000), 0.05, total)

    def test_a_zero_duration_part_is_not_zero_bytes(self):
        got = hls_size.part_estimates([1.0, 0.0, 1.0], 3, {0: 100})
        self.assertGreater(got[1], 0)


class FirstTotalTest(unittest.TestCase):
    def test_without_a_window_total_none_is_shown_from_too_few_parts(self):
        parts = stream("062", 1)
        tasks = [SimpleNamespace(track="v", index=i, skip=False, out_path="x") for i in range(len(parts))]
        job = SimpleNamespace(size_estimate=None, size_quality=0, size_progress={})
        size_estimate.start(job, tasks, [], {"v": [SECONDS] * len(parts)})
        for n, task in enumerate(interleaved(tasks, []), 1):
            size_estimate.count_part(job, task, parts[task.index])
            better, total, _q = size_estimate.update(job)
            if better:
                self.assertGreaterEqual(n, hls_size.MIN_FOR_ERROR, "a total from too few parts")
                break


if __name__ == "__main__":
    unittest.main()
