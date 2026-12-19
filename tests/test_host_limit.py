"""The per-host cap: cancel-aware,
size measuring served first, no slot lost when the holder fails."""

import os
import sys
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core.host_limit import HostLimit  # noqa: E402
from app.hls.cancel import Cancelled, CancelToken  # noqa: E402

HOST = "files.example.invalid"


class CancelWhileWaitingTest(unittest.TestCase):
    def test_a_cancelled_waiter_stops_within_a_second(self):
        limit = HostLimit(per_host=1)
        release = threading.Event()
        def hold():
            with limit.slot(HOST):
                release.wait(5)

        holder = threading.Thread(target=hold)
        holder.start()
        time.sleep(0.05)
        token = CancelToken()
        outcome = []

        def waiter():
            try:
                with limit.slot(HOST, cancel=token.check):
                    outcome.append("got a slot")
            except Cancelled:
                outcome.append("cancelled")

        t = threading.Thread(target=waiter)
        t.start()
        time.sleep(0.1)
        started = time.monotonic()
        token.cancel()
        t.join(2)
        self.assertEqual(outcome, ["cancelled"])
        self.assertLess(time.monotonic() - started, 1.0)
        release.set()
        holder.join(2)


class MeasuringFirstTest(unittest.TestCase):
    def test_a_size_request_gets_the_next_free_slot(self):
        limit = HostLimit(per_host=1)
        order, gate = [], threading.Event()

        def hold():
            with limit.slot(HOST):
                gate.wait(5)

        def take(name, first):
            with limit.slot(HOST, first=first):
                order.append(name)

        holder = threading.Thread(target=hold)
        holder.start()
        time.sleep(0.05)
        waiters = [threading.Thread(target=take, args=(f"download {n}", False))
                   for n in range(3)]
        for w in waiters:
            w.start()
        time.sleep(0.1)
        size = threading.Thread(target=take, args=("size", True))
        size.start()
        time.sleep(0.1)
        gate.set()
        for t in waiters + [size, holder]:
            t.join(5)
        self.assertEqual(order[0], "size", order)


class NoLostSlotTest(unittest.TestCase):
    def test_an_error_inside_the_slot_gives_it_back(self):
        limit = HostLimit(per_host=1)
        with self.assertRaises(RuntimeError):
            with limit.slot(HOST):
                raise RuntimeError("boom")
        got = threading.Event()

        def again():
            with limit.slot(HOST):
                got.set()

        t = threading.Thread(target=again)
        t.start()
        t.join(1)
        self.assertTrue(got.is_set())


class FirstWaiterTest(unittest.TestCase):
    def test_a_cancelled_size_waiter_leaves_nothing_behind(self):
        limit = HostLimit(per_host=1)
        gate, token = threading.Event(), CancelToken()

        def hold():
            with limit.slot(HOST):
                gate.wait(5)

        def size_waiter():
            try:
                with limit.slot(HOST, cancel=token.check, first=True):
                    pass
            except Cancelled:
                pass

        holder = threading.Thread(target=hold)
        holder.start()
        time.sleep(0.05)
        w = threading.Thread(target=size_waiter)
        w.start()
        time.sleep(0.1)
        token.cancel()
        w.join(2)
        gate.set()
        holder.join(2)
        got = threading.Event()

        def ordinary():
            with limit.slot(HOST):
                got.set()

        t = threading.Thread(target=ordinary)
        t.start()
        t.join(1)
        self.assertTrue(got.is_set(), "an ordinary waiter must get the slot")

    def test_size_requests_never_take_more_than_half_while_downloads_wait(self):
        limit = HostLimit(per_host=4)
        held = {"size": 0, "download": 0}
        peak = {"size": 0}
        grants = []          # (time, kind) of every slot given
        lock, stop = threading.Lock(), threading.Event()

        def run(kind, first):
            while not stop.is_set():
                with limit.slot(HOST, first=first):
                    with lock:
                        held[kind] += 1
                        grants.append((time.monotonic(), kind))
                        if kind == "size":
                            peak["size"] = max(peak["size"], held["size"])
                    time.sleep(0.01)
                    with lock:
                        held[kind] -= 1
                time.sleep(0.002)    # a real worker writes its part between requests

        threads = ([threading.Thread(target=run, args=("size", True)) for _ in range(12)]
                   + [threading.Thread(target=run, args=("download", False)) for _ in range(6)])
        for t in threads:
            t.start()
        time.sleep(0.2)
        settled = time.monotonic()
        time.sleep(0.5)
        stop.set()
        for t in threads:
            t.join(5)
        later = [k for at, k in grants if at > settled]
        self.assertLessEqual(peak["size"], 4)
        self.assertGreater(later.count("download"), 10,
                           "downloads were starved by size requests")

if __name__ == "__main__":
    unittest.main()
