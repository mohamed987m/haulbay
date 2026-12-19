"""The shown speed.

Bytes are counted as they arrive (per read chunk, from any download
thread); a read folds them, at most once a second, into two time-constant
moving averages, `alpha = 1 - exp(-dt / tau)`: tau 4 s for the shown speed,
15 s for the time left. The first 2 s show the plain average (no spike, no
0). No bytes for 5 s reads as 0: a real stall is said as one. Pure: the
caller passes the time, so tests use a fake clock.

`TokenBucket` is a speed limit on the same read path: the
engine takes the bytes from every bucket that applies, then meters them.
"""

from __future__ import annotations

import math
import threading

FAST = 4.0          # s, the shown speed
SLOW = 15.0         # s, the time left
START = 2.0         # s of plain average at the start
STEP = 1.0          # s, at most one fold per second
STALL = 5.0         # s without a byte: the speed is 0
# speed limits in KiB/s, 0 = Off; never below one read chunk
MIN_LIMIT_KIB = 64
MAX_LIMIT_KIB = 10_000_000


def clean_limit(value) -> int:
    """A speed limit in KiB/s: 0 (Off) or within MIN..MAX_LIMIT_KIB."""
    try:
        value = int(value)
    except (TypeError, ValueError):
        return 0
    return 0 if value <= 0 else max(MIN_LIMIT_KIB, min(MAX_LIMIT_KIB, value))


class Meter:
    def __init__(self):
        self._lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        """A new start (resume, restart): the pause is never counted."""
        with self._lock:
            self._start = None          # the first byte's time
            self._last = 0.0            # the last fold
            self._seen = 0.0            # the last byte
            self._new = 0               # bytes since the last fold
            self._total = 0             # bytes since the start
            self._fast = self._slow = 0.0
            self._ready = False         # the averages are running

    def add(self, n: int, now: float) -> None:
        """`n` bytes arrived (any thread)."""
        with self._lock:
            if self._start is None:
                self._start = self._last = now
            self._new += n
            self._total += n
            self._seen = now

    def _fold(self, now: float) -> None:
        if self._start is None:
            return
        elapsed = now - self._start
        if elapsed < START:
            return
        if not self._ready:
            self._fast = self._slow = self._total / elapsed
            self._ready, self._last, self._new = True, now, 0
            return
        dt = now - self._last
        if dt < STEP:
            return
        sample = self._new / dt
        self._fast += (1 - math.exp(-dt / FAST)) * (sample - self._fast)
        self._slow += (1 - math.exp(-dt / SLOW)) * (sample - self._slow)
        self._last, self._new = now, 0

    def _read(self, now: float, slow: bool) -> float:
        with self._lock:
            if self._start is None or now - self._seen >= STALL:
                return 0.0
            self._fold(now)
            if not self._ready:
                elapsed = now - self._start
                return self._total / elapsed if elapsed > 0 else 0.0
            return self._slow if slow else self._fast

    def speed(self, now: float) -> float:
        """Bytes per second to show."""
        return self._read(now, slow=False)

    def eta_speed(self, now: float) -> float:
        """The slower average the time left is counted from."""
        return self._read(now, slow=True)


class TokenBucket:
    """A speed limit: `take(n, now)` reserves `n` bytes and
    returns the seconds to wait before using them; the caller sleeps (on its
    cancel flag). One second of burst. A rate of 0 is no limit. Reserving
    beyond the tokens is a debt, so several downloads sharing one bucket are
    each delayed by their turn. Thread-safe."""

    def __init__(self, rate: float = 0.0):
        self._lock = threading.Lock()
        self._rate = float(rate)
        self._tokens = self._rate
        self._at: float | None = None

    @property
    def rate(self) -> float:
        return self._rate

    def set_rate(self, rate: float) -> None:
        with self._lock:
            rate = float(rate)
            if rate != self._rate:
                # a limit switched on starts with its one second of burst
                self._tokens = rate if self._rate <= 0 else min(self._tokens, rate)
                self._rate = rate

    def take(self, n: int, now: float) -> float:
        with self._lock:
            if self._rate <= 0:
                return 0.0
            if self._at is None:
                self._at = now
            self._tokens = min(self._rate, self._tokens + (now - self._at) * self._rate)
            self._at = now
            self._tokens -= n
            return -self._tokens / self._rate if self._tokens < 0 else 0.0
