"""The
retry rules, pure. Waits 30 s, 60 s, 120 s ... (at most 10 min); refusals
by design, a full disk and a missing link are not retried; after the last
try it gives up; 0 means never; a success or the user's Continue resets."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core import retry  # noqa: E402

NET = "Network error while reaching the stream (ConnectionError). Check the connection, then retry."


class WaitTest(unittest.TestCase):
    def test_ten_seconds_after_each_failure(self):
        # a fixed 10 s counted from the failure (was 30 s doubling)
        self.assertEqual(retry.WAIT, 10.0)


class AfterFailureTest(unittest.TestCase):
    """The pure table (tries done, limit, error, at the end)."""

    def test_the_table(self):
        f = retry.after_failure
        for tries in range(3):        # failures 1..3 of 3 retries: try again in place
            self.assertEqual(f(tries, 3, NET, at_end=False), "retry")
            self.assertEqual(f(tries, 3, NET, at_end=True), "retry")
        self.assertEqual(f(3, 3, NET, at_end=False), "to_end")     # the slot goes on
        self.assertEqual(f(3, 3, NET, at_end=True), "give_up")     # done for the queue
        self.assertIsNone(f(0, 0, NET, at_end=False), "0 retries: none at all")
        self.assertIsNone(f(0, 3, "Not enough disk space for this file.", at_end=False))
        self.assertIsNone(f(0, 3, "", at_end=False), "no kept link: nothing to retry")


class RetryableTest(unittest.TestCase):
    def test_what_a_second_try_cannot_fix_is_not_retried(self):
        for error in ("This video is copy-protected. Haulbay can't download it.",
                      "This looks like a live stream (no end marker). Recording live "
                      "streams is not supported yet - this will be added in a later version.",
                      "This stream is live (it has no end marker). Recording live streams "
                      "is not supported in this version yet.",
                      "This playlist only points to other playlists - not supported.",
                      "Not enough disk space to save the file. Free up about 2 GB.",
                      "No saved link is left for this download. Open the video page and "
                      "press play: it continues with the fresh link.",
                      # an expired link needs the browser, never a retry
                      "The stream link was refused (403). It has probably expired or the "
                      "session ended.",
                      ""):
            self.assertFalse(retry.retryable(error), error)

    def test_a_one_time_link_is_not_retried(self):
        # its own message says the link is spent
        self.assertFalse(retry.retryable(
            "The site refused Haulbay's own request for this link (it may work only "
            "once). Firefox keeps its own download."))

    def test_network_and_server_errors_are_retried(self):
        for error in (NET, "The connection dropped (ProtocolError).",
                      "The server answered 503 (busy). Try again later.",
                      "The server answered 500."):
            self.assertTrue(retry.retryable(error), error)


class RetriesTest(unittest.TestCase):
    def test_three_tries_10_s_apart_then_it_gives_up(self):
        r = retry.Retries()
        self.assertEqual(r.failed(7, NET, limit=3, now=0.0), "retry")
        self.assertEqual(r.take_due(9.0), [])
        self.assertEqual(r.take_due(10.0), [7])
        self.assertTrue(r.ours(7))           # the coming Continue is the retry's own
        self.assertEqual(r.failed(7, NET, limit=3, now=100.0), "retry")
        self.assertEqual(r.take_due(109.0), [])
        self.assertEqual(r.take_due(110.0), [7])
        self.assertEqual(r.failed(7, NET, limit=3, now=200.0), "retry")
        self.assertEqual(r.take_due(210.0), [7])
        self.assertEqual(r.tries(7), 3)
        self.assertEqual(r.failed(7, NET, limit=3, now=400.0), "give_up")
        self.assertFalse(r.pending(7))
        self.assertEqual(r.take_due(10_000.0), [])

    def test_the_last_failure_moves_it_to_the_end_with_a_fresh_count(self):
        r = retry.Retries()
        r.failed(4, NET, limit=1, now=0.0)
        r.take_due(10.0)
        self.assertEqual(r.failed(4, NET, limit=1, now=20.0, at_end=False), "to_end")
        self.assertEqual(r.tries(4), 0)
        self.assertFalse(r.pending(4))

    def test_zero_means_never_and_a_refusal_is_not_retried(self):
        r = retry.Retries()
        self.assertIsNone(r.failed(1, NET, limit=0, now=0.0))
        self.assertIsNone(r.failed(2, "Not enough disk space for this file.", limit=3, now=0.0))
        self.assertEqual(r.take_due(10_000.0), [])

    def test_a_success_or_the_users_continue_resets_the_count(self):
        r = retry.Retries()
        r.failed(5, NET, limit=1, now=0.0)
        r.take_due(10.0)
        r.reset(5)
        self.assertEqual(r.tries(5), 0)
        self.assertEqual(r.failed(5, NET, limit=1, now=50.0), "retry")
        self.assertTrue(r.pending(5))

    def test_the_gave_up_words(self):
        self.assertEqual(retry.gave_up(3, NET), "Gave up after 3 retries: " + NET)
        self.assertEqual(retry.gave_up(1, NET), "Gave up after 1 retry: " + NET)


if __name__ == "__main__":
    unittest.main()
