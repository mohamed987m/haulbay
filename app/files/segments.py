"""The segment plan of a file job and Retry-After.
One connection under 8 MiB; else up to `concurrency`
segments of at least 4 MiB; a free worker halves the largest remaining
range (`Board.steal`)."""

from __future__ import annotations

import email.utils
import threading
from dataclasses import dataclass

MIB = 1024 * 1024
ONE_CONNECTION_BELOW = 8 * MIB
MIN_SEGMENT = 4 * MIB
MAX_WAIT = 300           # seconds: Retry-After is capped at 5 minutes
TRIES = 5                # per range


def plan(total: int | None, concurrency: int, ranges: bool = True) -> list[list]:
    """[[first byte, last byte], ...]; the last byte is None when the total
    is unknown (one stream from zero)."""
    if not total:
        return [[0, None]]
    if not ranges or total < ONE_CONNECTION_BELOW:
        return [[0, total - 1]]
    n = max(1, min(int(concurrency or 1), total // MIN_SEGMENT))
    size = total // n
    out = [[i * size, (i + 1) * size - 1] for i in range(n)]
    out[-1][1] = total - 1
    return out


def merge(ranges: list) -> list[list]:
    """Sorted, touching or overlapping ranges joined."""
    out: list[list] = []
    for a, b in sorted(r for r in ranges if r[1] >= r[0]):
        if out and a <= out[-1][1] + 1:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def missing(done: list, total: int) -> list[list]:
    """The byte ranges of [0, total) not covered by `done` (sorted, merged)."""
    out, pos = [], 0
    for a, b in sorted(done):
        if a > pos:
            out.append([pos, a - 1])
        pos = max(pos, b + 1)
    if pos < total:
        out.append([pos, total - 1])
    return out


@dataclass
class Segment:
    start: int
    end: int | None      # last byte, inclusive; may shrink when halved
    pos: int = -1        # last byte written (start - 1 before the first)

    def __post_init__(self):
        if self.pos < 0:
            self.pos = self.start - 1

    @property
    def left(self) -> int:
        return 0 if self.end is None else self.end - self.pos


class Board:
    """The segments of one job; shared by its workers under one lock."""

    def __init__(self, ranges: list):
        self.lock = threading.Lock()
        self.segments = [Segment(a, b) for a, b in ranges]

    def steal(self) -> Segment | None:
        """Halve the largest remaining range for a free worker; None when
        no range has two minimum segments left."""
        with self.lock:
            active = [s for s in self.segments if s.end is not None]
            if not active:
                return None
            big = max(active, key=lambda s: s.left)
            if big.left < 2 * MIN_SEGMENT:
                return None
            mid = big.pos + 1 + big.left // 2
            new = Segment(mid, big.end)
            big.end = mid - 1
            self.segments.append(new)
            return new

    def done_ranges(self) -> list[list]:
        with self.lock:
            return [[s.start, s.pos] for s in self.segments if s.pos >= s.start]


def retry_after(value: str | None, now: float) -> int | None:
    """Seconds to wait from a Retry-After value (delta-seconds or an HTTP
    date), capped at MAX_WAIT; None when it cannot be read."""
    value = (value or "").strip()
    if value.isdigit():
        return min(int(value), MAX_WAIT)
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when is None:
        return None
    return max(0, min(int(when.timestamp() - now + 0.5), MAX_WAIT))
