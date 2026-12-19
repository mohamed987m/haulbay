import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.core.naming import default_filename, ensure_unique_path, sanitize_filename
from app.util import (
    TimeParseError, format_hms, format_time, parse_time,
)


class TimeParsing(unittest.TestCase):
    def test_colon_forms(self):
        self.assertEqual(parse_time("1:02:03"), 3723)
        self.assertEqual(parse_time("02:03"), 123)
        self.assertEqual(parse_time("0:00"), 0)
        self.assertEqual(parse_time("10:00:00"), 36000)

    def test_seconds_and_units(self):
        self.assertEqual(parse_time("90"), 90)
        self.assertEqual(parse_time("95m"), 5700)
        self.assertEqual(parse_time("1h30m"), 5400)
        self.assertEqual(parse_time("45s"), 45)
        self.assertEqual(parse_time("1h"), 3600)

    def test_blank_is_none(self):
        self.assertIsNone(parse_time(""))
        self.assertIsNone(parse_time("   "))
        self.assertIsNone(parse_time(None))

    def test_bad_input(self):
        for bad in ["abc", "1:2:3:4", "-5", "5min", "::"]:
            with self.assertRaises(TimeParseError, msg=bad):
                parse_time(bad)

    def test_formats(self):
        self.assertEqual(format_time(3723), "1:02:03")
        self.assertEqual(format_time(123), "02:03")
        self.assertEqual(format_time(0), "00:00")
        self.assertEqual(format_hms(3723), "01:02:03")


class Filenames(unittest.TestCase):
    def test_sanitize(self):
        self.assertEqual(sanitize_filename('a/b\\c:d*e?f"g<h>i|j'), "a b c d e f g h i j")
        self.assertEqual(sanitize_filename("/"), "video")
        self.assertLessEqual(len(sanitize_filename("x" * 500)), 120)

    def test_defaults(self):
        self.assertEqual(default_filename("My Show", None, None), "My Show")
        # dots, not colons (Windows forbids them in a name)
        self.assertEqual(default_filename("My Show", 90, None), "My Show [00.01.30-]")
        self.assertEqual(default_filename("My Show", None, 600), "My Show [00.00.00-00.10.00]")
        self.assertEqual(default_filename("My Show", 90, 600), "My Show [00.01.30-00.10.00]")

    def test_unique(self):
        import tempfile

        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "v.mp4")
            open(p, "w").close()
            self.assertEqual(ensure_unique_path(p), os.path.join(d, "v (1).mp4"))
            open(os.path.join(d, "v (1).mp4"), "w").close()
            self.assertEqual(ensure_unique_path(p), os.path.join(d, "v (2).mp4"))

    def test_unique_claims_the_name(self):
        """Two jobs finishing at once must never get the same
        name; the second move would silently replace the first file."""
        import tempfile

        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "v.mp4")
            first, second = ensure_unique_path(p), ensure_unique_path(p)
            self.assertEqual(first, p)
            self.assertNotEqual(first, second)
            self.assertTrue(os.path.exists(first))


if __name__ == "__main__":
    unittest.main()
