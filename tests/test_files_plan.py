"""The pure parts of file jobs: the segment plan with dynamic
halving, Retry-After in both forms capped at 5 minutes,
the versioned resume record and the per-host
connection cap."""

import email.utils
import os
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core import host_limit  # noqa: E402
from app.files import record, segments  # noqa: E402

MIB = 1024 * 1024


class PlanTest(unittest.TestCase):
    def test_small_files_use_one_connection(self):
        self.assertEqual(segments.plan(7 * MIB, 4), [[0, 7 * MIB - 1]])

    def test_large_files_split_but_never_below_four_mib(self):
        parts = segments.plan(40 * MIB, 4)
        self.assertEqual(len(parts), 4)
        self.assertEqual(parts[0][0], 0)
        self.assertEqual(parts[-1][1], 40 * MIB - 1)
        for (a, b), (c, _d) in zip(parts, parts[1:]):
            self.assertEqual(b + 1, c)
        self.assertEqual(len(segments.plan(10 * MIB, 16)), 2)

    def test_no_total_or_no_ranges_is_one_stream(self):
        self.assertEqual(segments.plan(None, 4), [[0, None]])
        self.assertEqual(segments.plan(40 * MIB, 4, ranges=False), [[0, 40 * MIB - 1]])

    def test_a_free_worker_halves_the_largest_remaining_range(self):
        board = segments.Board([[0, 99 * MIB]])
        seg = board.segments[0]
        seg.pos = 9 * MIB              # 10 MiB written of 100
        new = board.steal()
        self.assertIsNotNone(new)
        self.assertEqual(seg.end + 1, new.start)
        self.assertEqual(new.end, 99 * MIB)
        self.assertAlmostEqual(seg.end - seg.pos, new.end - new.start, delta=1)

    def test_nothing_is_stolen_below_the_minimum(self):
        board = segments.Board([[0, 6 * MIB]])
        board.segments[0].pos = MIB
        self.assertIsNone(board.steal())

    def test_the_missing_ranges_of_a_resumed_file(self):
        self.assertEqual(segments.missing([[0, 9], [20, 29]], 40), [[10, 19], [30, 39]])
        self.assertEqual(segments.missing([], 10), [[0, 9]])
        self.assertEqual(segments.missing([[0, 9]], 10), [])


class RetryAfterTest(unittest.TestCase):
    def test_both_forms_and_the_cap(self):
        now = time.time()
        self.assertEqual(segments.retry_after("7", now), 7)
        date = email.utils.formatdate(now + 30, usegmt=True)
        self.assertAlmostEqual(segments.retry_after(date, now), 30, delta=2)
        self.assertEqual(segments.retry_after("99999", now), segments.MAX_WAIT)
        self.assertIsNone(segments.retry_after("soon", now))
        self.assertEqual(segments.retry_after(email.utils.formatdate(now - 50, usegmt=True), now), 0)


class RecordTest(unittest.TestCase):
    def test_round_trip_and_version(self):
        rec = record.FileRecord(total=100, validator_kind="etag", validator='"abc"',
                                url_key="files.example.invalid/dl/x.bin", name="x.bin",
                                done=[[0, 49]])
        text = record.dumps(rec)
        self.assertNotIn("token", text)
        again = record.loads(text)
        self.assertEqual(again, rec)
        self.assertIn('"version": 1', text)

    def test_odd_records_are_refused(self):
        for text in ("", "{}", "[]", '{"version": 2, "kind": "file"}',
                     '{"version": 1, "kind": "hls"}',
                     '{"version": 1, "kind": "file", "total": "x"}',
                     '{"version": 1, "kind": "file", "total": 10, "done": [[5, 2]]}'):
            with self.subTest(text=text):
                self.assertIsNone(record.loads(text))


class HostLimitTest(unittest.TestCase):
    def test_at_most_eight_per_host_across_jobs(self):
        limit = host_limit.HostLimit(per_host=8)
        held, peak, lock = [0], [0], threading.Lock()
        gate = threading.Event()

        def worker():
            with limit.slot("files.example.invalid"):
                with lock:
                    held[0] += 1
                    peak[0] = max(peak[0], held[0])
                gate.wait(2)
                with lock:
                    held[0] -= 1

        threads = [threading.Thread(target=worker) for _ in range(12)]
        for t in threads:
            t.start()
        time.sleep(0.3)
        with lock:
            self.assertEqual(held[0], 8)
        with limit.slot("other.example.invalid"):   # another host is not blocked
            pass
        gate.set()
        for t in threads:
            t.join(5)
        self.assertEqual(peak[0], 8)


if __name__ == "__main__":
    unittest.main()
