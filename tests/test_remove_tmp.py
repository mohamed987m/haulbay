"""_remove_tmp only deletes this app's own job
folders, never a path that merely ended up in job.tmp_dir."""

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.context import App
from test_pipeline import fresh_capture
from helpers import make_engine


class RemoveTmpOwnOnlyTest(unittest.TestCase):
    def test_remove_tmp_never_deletes_a_foreign_folder(self):
        work = tempfile.mkdtemp(prefix="sg-own-tmp-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        engine, _s = make_engine(self, work)
        foreign = Path(tempfile.mkdtemp(prefix="sg-foreign-"))
        self.addCleanup(lambda: shutil.rmtree(foreign, ignore_errors=True))
        (foreign / "keep.txt").write_text("user data")
        job = App.__new__(App).create_job(
            stream_url="http://127.0.0.1:9/v.m3u8", capture=fresh_capture(),
            mode="full", start=None, end=None, exact=False, quality="",
            title="T", filename_base="T", out_dir=work,
            page_url="", is_master=False)
        job.tmp_dir = str(foreign)
        engine.remove_work_folder(job)
        self.assertTrue((foreign / "keep.txt").is_file(),
                        "_remove_tmp deleted a folder outside jobs/")

    def test_remove_tmp_deletes_its_own_job_folder(self):
        work = tempfile.mkdtemp(prefix="sg-own-tmp-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        engine, _s = make_engine(self, work)
        own = Path(work, "jobs", "5-abc")
        own.mkdir(parents=True)
        job = App.__new__(App).create_job(
            stream_url="http://127.0.0.1:9/v.m3u8", capture=fresh_capture(),
            mode="full", start=None, end=None, exact=False, quality="",
            title="T", filename_base="T", out_dir=work,
            page_url="", is_master=False)
        job.tmp_dir = str(own)
        engine.remove_work_folder(job)
        self.assertFalse(own.exists())


if __name__ == "__main__":
    unittest.main()
