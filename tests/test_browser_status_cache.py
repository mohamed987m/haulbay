"""The GUI thread refreshes the browser status line
every 2 s; the /proc scan and the extensions.json read are cached for 10 s,
while the connection part always reflects the current state."""

import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.browser_info import BrowserInfo


class StatusCacheTest(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.info = BrowserInfo(home=tempfile.mkdtemp(prefix="sg-binfo-"),
                                proc_root=tempfile.mkdtemp(prefix="sg-proc-"))
        self.info._clock = lambda: self.now
        self.scans = {"proc": 0, "addon": 0}

        def running():
            self.scans["proc"] += 1
            return False

        def addon():
            self.scans["addon"] += 1
            return "not found"

        for name, fake in (("firefox_running", running), ("addon_state", addon)):
            p = mock.patch.object(self.info, name, side_effect=fake)
            p.start()
            self.addCleanup(p.stop)

    def test_scans_are_cached_for_ten_seconds(self):
        for step in range(5):  # five refreshes, 2 s apart
            self.info.status_text(False)
            self.now += 2.0
        self.assertEqual(self.scans, {"proc": 1, "addon": 1})
        self.now += 0.1  # 10.1 s after the first scan
        self.info.status_text(False)
        self.assertEqual(self.scans, {"proc": 2, "addon": 2})

    def test_connection_part_is_never_cached(self):
        self.assertIn("Connection: not connected", self.info.status_text(False))
        self.assertIn("Connection: connected", self.info.status_text(True))
        self.assertEqual(self.scans["proc"], 1)


if __name__ == "__main__":
    unittest.main()
