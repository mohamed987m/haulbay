"""The size model: a pure, seeded
simulation of HLS part sizes, rebuilt from RESEARCH_size_estimation.md
section 5 (its script `sim_size_error.py` was never committed) and pinned by
tests/test_size_model.py to that section's tables before it tunes the
estimator with it.

The model is an ASSUMPTION about real streams, not a measurement (the size
record measures them): PARTS parts; the log of each part's bit rate
is an AR(1) walk with PERSISTENCE 0.95 whose rate CV is about 0.47, so
neighbouring parts resemble each other like scenes. Scenarios:
"stationary" (equal 6 s parts), "start" (the first 10 % of the parts at
1.6 x the rate), "varied" (part durations uniform 2-10 s).

Errors are relative to the true parts total. A "drop" is a shown total at
least 5 % below the previous one, the totals being looked at every 5 % of
the download (SHOWN_AT); the research's own drop definition is unknown, so
its "runs with 2+ drops" column is matched only loosely (stated in the
tests). Pure Python, no app imports."""

from __future__ import annotations

import bisect
import math
import random

PARTS = 300
PERSISTENCE = 0.95
CV = 0.47
PART_SECONDS = 6.0
START_FACTOR = 1.6
START_SHARE = 0.10
VARIED = (2.0, 10.0)
SCENARIOS = ("stationary", "start", "varied")
CHECKPOINTS = (0.05, 0.10, 0.25, 0.50, 0.75)
SHOWN_AT = tuple(c / 100 for c in range(5, 100, 5))   # 5 %, 10 %, ... 95 %
DROP = 0.05


# ---- streams --------------------------------------------------------------

def make_stream(rng: random.Random, scenario: str, parts: int = PARTS):
    """(sizes, durations) of one stream; sizes in arbitrary byte units."""
    if scenario not in SCENARIOS:
        raise ValueError(scenario)
    sd = math.sqrt(math.log(1 + CV * CV))          # log-rate spread for CV
    step = sd * math.sqrt(1 - PERSISTENCE ** 2)    # keeps that spread stationary
    x = rng.gauss(0.0, sd)
    sizes, durations = [], []
    for i in range(parts):
        if i:
            x = PERSISTENCE * x + rng.gauss(0.0, step)
        seconds = rng.uniform(*VARIED) if scenario == "varied" else PART_SECONDS
        rate = math.exp(x)
        if scenario == "start" and i < int(parts * START_SHARE):
            rate *= START_FACTOR
        sizes.append(rate * seconds)
        durations.append(seconds)
    return sizes, durations


# ---- which parts are sampled ----------------------------------------------

def first_n(n: int, parts: int = PARTS) -> list[int]:
    return list(range(min(n, parts)))


def random_n(rng: random.Random, n: int, parts: int = PARTS) -> list[int]:
    return sorted(rng.sample(range(parts), min(n, parts)))


def spread_centre(n: int, parts: int = PARTS) -> list[int]:
    """The centre of n equal slices (the research's "spread evenly")."""
    return [int((i + 0.5) * parts / n) for i in range(n)] if n < parts else list(range(parts))


def spread_ends(n: int, parts: int = PARTS) -> list[int]:
    """Today's choice (app/hls/size.py sample_indices): first, last, evenly between."""
    if parts <= n:
        return list(range(parts))
    return sorted({round(i * (parts - 1) / (n - 1)) for i in range(n)})


# ---- estimates -------------------------------------------------------------

def count_mean(sizes, known) -> float:
    """Mean known part size x part count."""
    known = list(known)
    return sum(sizes[i] for i in known) / len(known) * len(sizes)


def rate_total(sizes, durations, known) -> float:
    """Known bytes + their bytes per second x the unknown seconds."""
    known = set(known)
    kb = sum(sizes[i] for i in known)
    ks = sum(durations[i] for i in known)
    return kb + kb / ks * (sum(durations) - ks)


def nearest_total(sizes, durations, known) -> float:
    """Known bytes + each unknown part from the rate of its nearest known
    part on each side (the mean of the two), x its duration."""
    ks = sorted(set(known))
    have = set(ks)
    total = 0.0
    for i, size in enumerate(sizes):
        if i in have:
            total += size
            continue
        j = bisect.bisect_left(ks, i)
        rates = []
        if j > 0:
            rates.append(sizes[ks[j - 1]] / durations[ks[j - 1]])
        if j < len(ks):
            rates.append(sizes[ks[j]] / durations[ks[j]])
        total += sum(rates) / len(rates) * durations[i]
    return total


def prefix_total(sizes, done: int) -> float:
    """Mean of the downloaded parts so far x part count (method B)."""
    return sum(sizes[:done]) / done * len(sizes)


def today_total(sizes, done: int, samples) -> float:
    """Today's running total (app/hls/size.py running_total, one track):
    downloaded bytes + the remaining parts x the pooled count mean of the
    downloaded parts and the samples."""
    pool = sizes[:done] + [sizes[i] for i in samples]
    mean = sum(pool) / len(pool)
    return sum(sizes[:done]) + mean * (len(sizes) - done)


# ---- statistics ------------------------------------------------------------

def quantile(values, q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(q * len(ordered)))]


def drops(totals, threshold: float = DROP) -> int:
    """Shown totals at least `threshold` below the one before."""
    return sum(1 for a, b in zip(totals, totals[1:]) if b < a * (1 - threshold))


def _done(share: float, parts: int) -> int:
    return max(1, round(share * parts))


def sample_table(scenario: str, method: str, n: int, *, trials: int = 2000,
                 seed: int = 1) -> tuple[float, float]:
    """Table A: (median, p90) of the absolute error of n sampled parts.
    method: first, random, spread (centre, count mean), spread_rate (centre,
    bytes per second x seconds), today (ends, count mean)."""
    rng = random.Random(f"A/{scenario}/{method}/{n}/{seed}")
    errors = []
    for _ in range(trials):
        sizes, durations = make_stream(rng, scenario)
        true = sum(sizes)
        if method == "first":
            est = count_mean(sizes, first_n(n))
        elif method == "random":
            est = count_mean(sizes, random_n(rng, n))
        elif method == "spread":
            est = count_mean(sizes, spread_centre(n))
        elif method == "spread_rate":
            est = rate_total(sizes, durations, spread_centre(n))
        elif method == "today":
            est = count_mean(sizes, spread_ends(n))
        else:
            raise ValueError(method)
        errors.append(abs(est / true - 1))
    return quantile(errors, 0.5), quantile(errors, 0.9)


def running_table(scenario: str, method: str, *, samples: int = 20,
                  trials: int = 500, seed: int = 1) -> dict:
    """Tables B and C: p90 of the absolute error before the download (0) and
    at each CHECKPOINT, and the share of runs with 2+ drops among the totals
    shown at SHOWN_AT. method: prefix (B), pooled (C, rate of all known
    parts), nearest (C, nearest known parts), today (5 spread-ends samples +
    the pooled count mean, i.e. app/hls/size.py today)."""
    rng = random.Random(f"BC/{scenario}/{method}/{samples}/{seed}")
    points = sorted(set(CHECKPOINTS) | set(SHOWN_AT))
    errors = {share: [] for share in (0.0,) + CHECKPOINTS}
    many_drops = 0
    for _ in range(trials):
        sizes, durations = make_stream(rng, scenario)
        true = sum(sizes)
        picks = spread_ends(5) if method == "today" else spread_centre(samples)
        shown = {}
        for share in ((0.0,) if method != "prefix" else ()) + tuple(points):
            done = _done(share, len(sizes)) if share else 0
            if method == "prefix":
                est = prefix_total(sizes, done)
            elif method == "today":
                est = today_total(sizes, done, picks)
            else:
                known = set(picks) | set(range(done))
                est = (rate_total(sizes, durations, known) if method == "pooled"
                       else nearest_total(sizes, durations, known))
            shown[share] = est
            if share in errors:
                errors[share].append(abs(est / true - 1))
        if drops([shown[s] for s in SHOWN_AT]) >= 2:
            many_drops += 1
    out = {share: quantile(v, 0.9) for share, v in errors.items() if v}
    out["drops2"] = many_drops / trials
    return out
