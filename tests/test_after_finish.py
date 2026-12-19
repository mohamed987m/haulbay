"""What happens when a queue finishes, pure.
The summary words, the action
(nothing quits or shuts down without a window), the wait for other
downloads, back to Notify me after it ran."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core import after_finish as af  # noqa: E402
from app.core.queues import Queue  # noqa: E402


class AfterFinishTest(unittest.TestCase):
    def test_the_summary_bubble(self):
        self.assertEqual(af.summary("Main queue", 5, 1), "Main queue finished: 5 saved, 1 failed.")
        self.assertEqual(af.summary("Night", 2, 0), "Night finished: 2 saved.")
        self.assertEqual(af.summary("Night", 0, 0), "Night finished.")

    def test_without_a_window_nothing_quits_or_shuts_down(self):
        for choice in (af.NOTIFY, af.QUIT, af.SHUTDOWN):
            self.assertEqual(af.action(choice, headless=True), af.NOTIFY)
            self.assertEqual(af.action(choice, headless=False), choice)
        self.assertEqual(af.action("something else", headless=False), af.NOTIFY)

    def test_it_waits_while_another_download_runs(self):
        self.assertTrue(af.must_wait(af.QUIT, running=1))
        self.assertTrue(af.must_wait(af.SHUTDOWN, running=2))
        self.assertFalse(af.must_wait(af.SHUTDOWN, running=0))
        self.assertFalse(af.must_wait(af.NOTIFY, running=3))
        self.assertIn("close", af.waiting_note("Night", af.QUIT))
        self.assertIn("shut down", af.waiting_note("Night", af.SHUTDOWN))

    def test_back_to_notify_me_after_it_ran(self):
        q = Queue(2, "Night", after=af.SHUTDOWN)
        self.assertEqual(af.reset(q).after, af.NOTIFY)
        self.assertEqual(q.after, af.SHUTDOWN)        # a new value, the old one untouched


if __name__ == "__main__":
    unittest.main()
