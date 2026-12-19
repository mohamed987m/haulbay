"""0.6.1 (the user's hand test of 0.6.0): a plain file download is one piece,
not video parts. Its row shows progress by bytes (it stayed at 0 % until the
end), an ETA, no "N of M parts", and its exact size without "~"."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from app import file_jobs  # noqa: E402
from app.core import states  # noqa: E402
from app.ui import jobs_model as jm  # noqa: E402
from app.ui import view_model as vm  # noqa: E402

MIB = 1024 * 1024
URL = "http://127.0.0.1:9/big.bin"


def file_job(**kw):
    job = file_jobs.new_file_job(URL, capture=file_jobs.capture_for(URL), out_dir="/tmp/x")
    job.id = 1
    job.segments_total = 1          # as the file engine sets it
    for k, v in kw.items():
        setattr(job, k, v)
    return job


def row_facts(job):
    return jm.facts_from_job(job, has_link=True, connected=True)


class FileRowTest(unittest.TestCase):
    def test_progress_follows_the_bytes(self):
        f = row_facts(file_job(state=states.DOWNLOADING, size_estimate=16 * MIB,
                               bytes_done=int(9.8 * MIB)))
        self.assertEqual(vm.progress(f), 61)

    def test_downloading_says_no_parts(self):
        f = row_facts(file_job(state=states.DOWNLOADING, size_estimate=16 * MIB,
                               bytes_done=int(9.8 * MIB)))
        self.assertNotIn("parts", vm.status_sentence(f))

    def test_paused_and_stopped_say_no_parts(self):
        for state in (states.PAUSED, states.CANCELLED):
            f = row_facts(file_job(state=state, size_estimate=16 * MIB, bytes_done=MIB))
            self.assertNotIn("parts", vm.status_sentence(f), state)

    def test_the_known_size_is_exact(self):
        f = row_facts(file_job(state=states.DOWNLOADING, size_estimate=16 * MIB,
                               bytes_done=int(9.8 * MIB)))
        self.assertEqual(vm.size_text(f), "9.8 / 16 MiB")

    def test_eta_from_the_bytes_left(self):
        t = [100.0]
        job = file_job(state=states.DOWNLOADING, size_estimate=16 * MIB, bytes_done=6 * MIB)
        job.clock = lambda: t[0]
        for i in range(31):                     # 2 MiB/s as it arrives
            job.meter.add(MIB // 5, 97.0 + i * 0.1)
        self.assertAlmostEqual(job.eta_seconds(), 5.0, delta=0.3)

    def test_a_long_download_keeps_no_list(self):
        # the meter keeps two numbers, not
        # one point per chunk, and reads the rate the chunks arrive at
        job = file_job(state=states.DOWNLOADING, size_estimate=10 ** 12)
        t = [0.0]
        job.clock = lambda: t[0]
        for i in range(100_000):
            t[0] = i * 0.01
            job.meter.add(65536, t[0])
            if i % 100 == 0:
                job.speed_bps()             # the window reads once a second
        self.assertFalse(hasattr(job, "speed_window"))
        self.assertAlmostEqual(job.speed_bps(), 65536 / 0.01, delta=65536)

    def test_a_history_row_knows_it_is_a_file(self):
        f = jm.facts_from_row({"id": 3, "state": "paused", "kind": "file", "mode": "full",
                               "segments_total": 1}, has_link=True, connected=True,
                              bytes_done=MIB, total=16 * MIB)
        self.assertNotIn("parts", vm.status_sentence(f))

    def test_a_whole_file_has_no_range(self):
        self.assertEqual(row_facts(file_job(state=states.DOWNLOADING)).range_text, "")
        f = jm.facts_from_row({"id": 4, "state": "done", "kind": "file", "mode": "full"},
                              has_link=False, connected=True)
        self.assertEqual(f.range_text, "")

    def test_an_older_part_of_a_video_file_keeps_its_range(self):
        f = jm.facts_from_row({"id": 5, "state": "done", "kind": "file", "mode": "range-full",
                               "start": 60.0, "end": 90.0}, has_link=False, connected=True)
        self.assertNotEqual(f.range_text, "")

    def test_a_video_row_is_unchanged(self):
        f = vm.RowFacts(job_id=2, state=states.DOWNLOADING, segments_done=25,
                        segments_total=100, bytes_done=MIB, size_estimate=4 * MIB,
                        size_quality=1)
        self.assertEqual(vm.progress(f), 25)
        self.assertIn("25 of 100 parts", vm.status_sentence(f))
        self.assertEqual(vm.size_text(f), "1 / ~4 MiB")
        self.assertEqual(f.range_text, "Full")


if __name__ == "__main__":
    unittest.main()
