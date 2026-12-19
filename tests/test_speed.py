"""The shown speed from
bytes counted as they arrive, folded once a second into a time-constant
moving average; a fake clock throughout."""

import os
import sys
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core import speed  # noqa: E402

KIB = 1024


def feed(meter, start, seconds, rate, step=0.1, reads=None):
    """`rate` B/s in chunks every `step` s; `reads` collects the speed read
    once a second (the window's refresh)."""
    t = start
    n = int(round(seconds / step))
    for i in range(1, n + 1):
        t = start + i * step
        meter.add(int(rate * step), t)
        if reads is not None and i % int(round(1 / step)) == 0:
            reads.append(meter.speed(t))
    return t


class MeterTest(unittest.TestCase):
    def test_a_steady_rate_reads_as_that_rate(self):
        m = speed.Meter()
        t = feed(m, 0.0, 30, 500 * KIB, reads=[])
        self.assertAlmostEqual(m.speed(t), 500 * KIB, delta=5 * KIB)
        self.assertAlmostEqual(m.eta_speed(t), 500 * KIB, delta=5 * KIB)

    def test_the_first_seconds_show_the_plain_average_never_a_spike_or_0(self):
        m = speed.Meter()
        self.assertEqual(m.speed(0.0), 0.0, "nothing yet")
        m.add(64 * KIB, 0.0)
        m.add(64 * KIB, 0.5)
        self.assertAlmostEqual(m.speed(1.0), 128 * KIB, delta=1)
        m.add(128 * KIB, 1.5)
        self.assertAlmostEqual(m.speed(2.0), 128 * KIB, delta=1)

    def test_bursts_give_a_smooth_value(self):
        # parts finishing in bursts: 2 MiB every 4 s (512 KiB/s on average)
        m = speed.Meter()
        reads = []
        t = 0.0
        m.add(1, t)
        for second in range(1, 61):
            t = float(second)
            if second % 4 == 0:
                m.add(2048 * KIB, t)
            reads.append(m.speed(t))
        late = reads[20:]
        self.assertTrue(all(r > 0 for r in late), "never 0 between the bursts")
        self.assertLess(max(late) / min(late), 3.0, late)
        avg = sum(late) / len(late)
        self.assertAlmostEqual(avg, 512 * KIB, delta=128 * KIB)

    def test_a_stall_reads_as_0(self):
        m = speed.Meter()
        t = feed(m, 0.0, 10, 500 * KIB)
        self.assertGreater(m.speed(t + 3), 0.0, "a short gap is no stall")
        self.assertEqual(m.speed(t + speed.STALL), 0.0)
        self.assertEqual(m.eta_speed(t + speed.STALL), 0.0)

    def test_the_average_falls_when_the_rate_falls(self):
        m = speed.Meter()
        t = feed(m, 0.0, 20, 1000 * KIB, reads=[])     # read once a second
        t = feed(m, t, 20, 100 * KIB, reads=[])
        self.assertAlmostEqual(m.speed(t), 100 * KIB, delta=20 * KIB)
        self.assertGreater(m.eta_speed(t), m.speed(t), "the slow one follows later")

    def test_a_pause_is_not_counted_after_a_resume(self):
        m = speed.Meter()
        t = feed(m, 0.0, 10, 500 * KIB)
        m.reset()                       # resume 100 s later
        self.assertEqual(m.speed(t + 100), 0.0)
        t = feed(m, t + 100, 10, 500 * KIB, reads=[])
        self.assertAlmostEqual(m.speed(t), 500 * KIB, delta=10 * KIB)

    def test_parallel_parts_add_up(self):
        m = speed.Meter()
        m.add(1, 0.0)

        def part():
            for i in range(1, 1001):
                m.add(KIB, i * 0.01)    # 100 KiB/s each over 10 s
        threads = [threading.Thread(target=part) for _ in range(4)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        self.assertAlmostEqual(m.speed(10.0), 400 * KIB, delta=5 * KIB)


class TokenBucketTest(unittest.TestCase):
    """A speed limit: one second of burst, then the bytes wait."""

    def test_no_limit_never_waits(self):
        b = speed.TokenBucket(0)
        self.assertEqual(b.take(10 ** 9, 0.0), 0.0)

    def test_a_burst_of_one_second_then_a_wait_for_the_rest(self):
        b = speed.TokenBucket(100 * KIB)
        self.assertEqual(b.take(100 * KIB, 0.0), 0.0)
        self.assertAlmostEqual(b.take(50 * KIB, 0.0), 0.5)
        self.assertAlmostEqual(b.take(50 * KIB, 0.5), 0.5, msg="the debt is paid first")
        self.assertEqual(b.take(10 * KIB, 5.0), 0.0, "refilled, at most one second")
        self.assertAlmostEqual(b.take(100 * KIB, 5.0), 0.1)

    def test_the_rate_holds_over_time(self):
        b = speed.TokenBucket(256 * KIB)
        t, chunk = 0.0, 64 * KIB
        for _ in range(64):                 # 4 MiB, the caller sleeps each wait
            t += b.take(chunk, t)
        self.assertAlmostEqual(4096 * KIB / t, 256 * KIB, delta=256 * KIB * 0.3)

    def test_a_new_rate_applies_at_once(self):
        b = speed.TokenBucket(100 * KIB)
        b.take(100 * KIB, 0.0)
        b.set_rate(0)
        self.assertEqual(b.take(10 ** 9, 0.0), 0.0)
        b.set_rate(10 * KIB)            # switched on: its one second of burst
        self.assertEqual(b.take(10 * KIB, 0.0), 0.0)
        self.assertAlmostEqual(b.take(10 * KIB, 0.0), 1.0, delta=0.01)


if __name__ == "__main__":
    unittest.main()
