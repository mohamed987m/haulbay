"""Download size from the parts themselves.

A site's BANDWIDTH attribute is a PEAK rate: times the duration it was
about 2.5 times the real size, so a declared rate is never shown as a size.
Instead:

1. As soon as the quality list opens, every quality's track gets 2 real
   parts with plain GETs at the same two positions (`measure_positions`:
   one early but not the first, one in the middle); the chosen quality
   then refines in anytime order (`sample_order`) up to REFINE_PARTS parts
   per track or REFINE_BYTES (core/stream_size does the fetching);
2. Every unknown part from its nearest known parts (downloaded
   or measured) by duration, with an error bar (`estimate`); the shown
   total moves only beyond that bar or when exact (E15, `worth_showing`).
   The bar is a 95 % prediction interval for the unknown
   parts (`_track`), and the download fetches a spread sample first.
   With every part of a track known it is that track's exact raw size.

Byte-range parts are exact from the playlist. The quality
of a total is stored in the history column `size_estimated` (0 = the real
file size, ROUGH, SAMPLED, MEASURED). All of it counts RAW part bytes, the
unit of the downloaded counter; the assembled file can be smaller
 and replaces both when it is done."""

from __future__ import annotations

from dataclasses import dataclass, field


REAL, ROUGH, SAMPLED, MEASURED = 0, 1, 2, 3
SAMPLES_PER_TRACK = 20       # twenty spread parts
REFINE_PARTS = SAMPLES_PER_TRACK   # the chosen quality, per track ...
REFINE_BYTES = 10 * 1024 * 1024    # ... or this many bytes in all, first reached
MIN_FOR_ERROR = 5            # samples before the standard error is trusted
SHOWN_EXACT = 0.02           # "~" only while the error bar is above this


def measure_positions(count: int) -> list[int]:
    """The two parts every quality is measured by, the same places in
    every quality: one early but not the first (a quarter in; first parts
    are often unlike the rest, size research table A "start"), one in the
    middle. Fewer parts: what there is."""
    if count <= 0:
        return []
    if count == 1:
        return [0]
    return sorted({max(1, count // 4), max(1, count // 2)})


def sample_order(count: int, k: int = SAMPLES_PER_TRACK) -> list[int]:
    """Up to k part positions in "anytime" order: the first, the last,
    then the bit-reversal fractions 1/2, 1/4, 3/4, 1/8 ... of the track, so
    every prefix of the list is itself spread along the whole track."""
    want = min(k, max(count, 0))
    out: list[int] = []
    n = 0
    while len(out) < want:
        if n < 2:
            pos = 0 if n == 0 else count - 1
        else:
            f, scale, m = 0.0, 0.5, n - 1
            while m:
                f += (m & 1) * scale
                scale /= 2
                m >>= 1
            pos = round(f * (count - 1))
        if pos not in out:
            out.append(pos)
        n += 1
    return out


@dataclass
class TrackSizes:
    """One track (video "v" or audio "a"): its part count, the sampled part
    sizes and the init part's size (None when unknown)."""
    count: int
    samples: list = field(default_factory=list)
    init: int | None = 0
    positions: list = field(default_factory=list)  # part position of each sample
    durations: list = field(default_factory=list)  # seconds of every part (empty: 1 each)


def rated(known: dict, sec: list) -> dict:
    """position -> bytes per second of the known parts that tell a rate.
    A part under a quarter of the typical part's length (a
    stream's last part is often a sliver: 0.02 s of audio) is known bytes
    but no rate; the spread sample fetches it early. All of them when none
    is that long."""
    inside = {p: b for p, b in known.items() if 0 <= p < len(sec)}
    if not inside:
        return {}
    typical = sorted(sec)[len(sec) // 2]
    full = {p: b for p, b in inside.items() if sec[p] >= typical / 4} or inside
    return {p: b / sec[p] for p, b in full.items()}


def part_estimates(durations: list, count: int, known: dict) -> list[float]:
    """Every part's bytes: a known part's size; an unknown one between two
    known parts from their rates x its duration;
    An unknown one with a known part on ONE side only (past
    the last known part, before the first) from the mean rate of all known
    parts, the estimator the error bar describes; one part's rate made the
    total swing with every part on a stream of unlike parts. `known`:
    position -> bytes, at least one."""
    secs = durations if len(durations) == count else [1.0] * count
    sec = [secs[p] if secs[p] > 0 else 1.0 for p in range(count)]
    rates = rated(known, sec)
    ks = sorted(rates)
    if not ks:                         # review 16I: no known part inside the track
        return [0.0] * count
    mean = sum(known[p] for p in ks) / sum(sec[p] for p in ks)
    out, j = [], 0
    for p in range(count):
        if p in known:
            out.append(float(known[p]))
            continue
        while j < len(ks) and ks[j] < p:
            j += 1
        if 0 < j < len(ks):
            out.append((rates[ks[j - 1]] + rates[ks[j]]) / 2 * sec[p])
        else:
            out.append(mean * sec[p])
    return out


# two-sided 95 % Student-t quantiles by degrees of freedom
T_975 = {4: 2.78, 5: 2.57, 6: 2.45, 7: 2.36, 8: 2.31, 9: 2.26, 10: 2.23, 15: 2.13,
         20: 2.09, 30: 2.04, 60: 2.00}


def _t(df: int) -> float:
    return T_975[max((k for k in T_975 if k <= df), default=4)]


def _alike(rates: dict) -> float:
    """How alike neighbouring known parts are (the correlation of their
    rates, 0 to 0.9); 0.5 with fewer than MIN_FOR_ERROR neighbour pairs
    (the spread sample has few: the bar then uses that fixed value)."""
    pairs = [(r, rates[p + 1]) for p, r in rates.items() if p + 1 in rates]
    if len(pairs) < MIN_FOR_ERROR:
        return 0.5
    a, b = [x for x, _ in pairs], [y for _, y in pairs]
    ma, mb = sum(a) / len(a), sum(b) / len(b)
    va, vb = sum((x - ma) ** 2 for x in a), sum((y - mb) ** 2 for y in b)
    if not va or not vb:
        return 0.5
    cov = sum((x - ma) * (y - mb) for x, y in pairs)
    return min(0.9, max(0.0, cov / (va * vb) ** 0.5))


def _track(durations: list, count: int, known: dict) -> tuple[float, float]:
    """(bytes, error bar) of one track. The error bar is a
    95 % prediction interval for the UNKNOWN parts' bytes: the mean rate's
    own error plus the parts' spread, which counts more when neighbouring
    parts are alike (the unknown parts are mostly one stretch of video):
    t x sd x sqrt(D^2 / n + k x sum d^2), D the unknown seconds, d each
    unknown part's seconds, k = (1 + r) / (1 - r) for neighbour likeness r.
    The old bar (twice the mean's standard error) held only for a random
    sample: on the user's streams the truth was outside it 40 % of the time.
    Fewer than MIN_FOR_ERROR known parts: the whole unknown part (100 %)."""
    parts = part_estimates(durations, count, known)
    unknown_at = [p for p in range(count) if p not in known]
    if not unknown_at:
        return sum(parts), 0.0
    secs = durations if len(durations) == count else [1.0] * count
    sec = [s if s > 0 else 1.0 for s in secs]
    rates = rated(known, sec)
    n = len(rates)
    if n < MIN_FOR_ERROR:
        return sum(parts), sum(parts[p] for p in unknown_at)
    mean = sum(rates.values()) / n
    sd = (sum((r - mean) ** 2 for r in rates.values()) / (n - 1)) ** 0.5
    r = _alike(rates)
    span = sum(sec[p] for p in unknown_at)
    spread = sum(sec[p] ** 2 for p in unknown_at)
    return sum(parts), _t(n - 1) * sd * (span * span / n + (1 + r) / (1 - r) * spread) ** 0.5


def estimate(progress: dict, sizes: dict | None) -> tuple[int | None, int]:
    """(total, error bar) in bytes. `progress`: track -> [parts done, their
    bytes, part count, init bytes on disk, {position: bytes} downloaded,
    durations]; `sizes` the sample (or None). None when a track has no known
    part at all."""
    names = set(progress) | set(sizes or {})
    total, err2 = 0.0, 0.0
    for name in names:
        row = list(progress.get(name) or ())
        sample = (sizes or {}).get(name)
        count = row[2] if row else (sample.count if sample else 0)
        known = dict(zip(sample.positions, sample.samples)) if sample else {}
        known.update(row[4] if len(row) > 4 else {})
        durations = (row[5] if len(row) > 5 else []) or (sample.durations if sample else [])
        if count and not known:
            return None, 0
        part_bytes, err = _track(durations, count, known) if count else (0.0, 0.0)
        total += part_bytes + ((row[3] if row else 0) or ((sample.init or 0) if sample else 0))
        err2 += err * err
    return round(total), round(err2 ** 0.5)


def running_total(progress: dict, sizes: dict | None) -> tuple[int | None, int]:
    """(total, quality): MEASURED when the error bar is at most 2 % (or
    every part is known), else SAMPLED; ROUGH with no total."""
    total, err = estimate(progress, sizes)
    if not total:
        return None, ROUGH
    return total, (MEASURED if err <= total * SHOWN_EXACT else SAMPLED)


def worth_showing(shown: int | None, new: int | None, error: int) -> bool:
    """The shown total changes only by more than the new value's error
    bar, or when the new value is exact."""
    if not new:
        return False
    if not shown:
        return True
    return new != shown and (error == 0 or abs(new - shown) > error)
