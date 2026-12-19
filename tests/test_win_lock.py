"""The single-instance mutex on Windows, with the Win32
door faked: first launch holds it, a second is refused and closes its
handle, release gives it back, and no mutex at all leaves the channel check
to decide."""

import unittest
from unittest import mock

from app.platform.windows import lock, paths, winapi


class WindowsLockTest(unittest.TestCase):
    def setUp(self):
        self.closed = []
        for p in (mock.patch.object(winapi, "close_handle", side_effect=self.closed.append),
                  mock.patch.object(paths, "is_sandboxed", return_value=False)):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(lock.release_instance_lock)

    def test_first_holds_second_is_refused_release_gives_back(self):
        with mock.patch.object(winapi, "create_mutex", return_value=(11, False)) as made:
            self.assertTrue(lock.take_instance_lock())
        self.assertEqual(made.call_args.args[0], r"Local\Haulbay-instance")
        with mock.patch.object(winapi, "create_mutex", return_value=(12, True)):
            self.assertFalse(lock.take_instance_lock())
        self.assertEqual(self.closed, [12], "the refused launch closes its own handle")
        lock.release_instance_lock()
        self.assertEqual(self.closed, [12, 11])
        lock.release_instance_lock()
        self.assertEqual(self.closed, [12, 11], "release twice is harmless")

    def test_a_sandboxed_run_has_a_mutex_of_its_own(self):
        """Review fix: a test or sandbox run never holds off the real app or
        the installer (which checks the real name)."""
        self.assertEqual(lock.mutex_name(), r"Local\Haulbay-instance")
        paths.is_sandboxed.return_value = True
        sandboxed = lock.mutex_name()
        self.assertTrue(sandboxed.startswith("Local\\Haulbay-instance-"), sandboxed)
        self.assertNotEqual(sandboxed, lock.MUTEX_NAME)

    def test_no_mutex_at_all_lets_the_channel_check_decide(self):
        with mock.patch.object(winapi, "create_mutex", return_value=(None, False)):
            self.assertTrue(lock.take_instance_lock())


if __name__ == "__main__":
    unittest.main()
