"""The privacy group.

- 14: the error a row shows is scrubbed like the history copy (no site host,
  no token); a cut while the file check reads is a plain ProbeError;
- 15: a job that got a fresh link mid-run still loses its cookies at "done";
- 16: X-Api-Key, X-Auth-Token, X-CSRF-Token are secret like Cookie: only to
  the playlist's own host and never in a link file without the opt-in;
- 17: resume.json is private (0600).
"""

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import make_engine  # noqa: E402
from tests.platform_skips import assert_mode  # noqa: E402
from app.context import App  # noqa: E402
from app.core import states  # noqa: E402
from app.files import probe as fprobe  # noqa: E402
from app.hls.capture import Capture  # noqa: E402
from app.media import assemble  # noqa: E402
from app.store.links import LinkStore  # noqa: E402
from app.store.workdir import WorkDir  # noqa: E402
from test_pipeline import (HAVE_FFMPEG, fresh_capture, make_site,  # noqa: E402
                           start_server, wait_for)


def _job(work, **kw):
    return App.__new__(App).create_job(
        stream_url="https://cdn.example.invalid/v.m3u8", capture=fresh_capture(),
        mode="full", start=None, end=None, exact=False, quality="", title="P",
        filename_base="P", out_dir=work, page_url="https://page.test/watch/42",
        is_master=False, **kw)


class ScrubbedErrorTest(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-priv-")
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))
        self.engine, _s = make_engine(self, self.work)

    def test_the_rows_error_has_no_host_and_no_token(self):
        from app.core import engine_run
        job = _job(self.work)
        with mock.patch.object(engine_run.EngineRun, "_prepare", side_effect=RuntimeError(
                "HTTPSConnectionPool(host='cdn.example.invalid', port=443): Read timed out. "
                "(https://cdn.example.invalid/a.ts?token=SECRET123)")):
            self.engine.submit(job)
            self.assertTrue(wait_for(lambda: job.state == states.FAILED, 20), job.state)
        self.assertNotIn("cdn.example.invalid", job.error)
        self.assertNotIn("SECRET123", job.error)

    def test_a_cut_while_the_file_is_checked_is_a_probe_error(self):
        from urllib3.exceptions import ProtocolError

        class Raw:
            def read(self, *a, **k):
                raise ProtocolError("Connection broken: IncompleteRead")

        class Answer:
            status_code, headers, raw = 206, {"Content-Range": "bytes 0-9/100"}, Raw()

            def close(self):
                pass

        with self.assertRaises(fprobe.ProbeError):
            fprobe.probe("https://files.example.invalid/f.bin", lambda u: {},
                         get=lambda *a, **k: Answer())


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class ScrubAtDoneTest(unittest.TestCase):
    def test_a_fresh_link_mid_run_still_scrubs_at_done(self):
        work = tempfile.mkdtemp(prefix="sg-priv-done-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        site, _dur = make_site(work, seconds=6)
        httpd, base = start_server(site)
        self.addCleanup(httpd.shutdown)
        engine, _s = make_engine(self, work)
        job = App.__new__(App).create_job(
            stream_url=base + "/out.m3u8", capture=fresh_capture(), mode="full",
            start=None, end=None, exact=False, quality="", title="D", filename_base="D",
            out_dir=os.path.join(work, "out"), page_url="https://page.test/watch/42",
            is_master=False)
        real = assemble.assemble

        def fresh_link_arrives(*a, **k):
            job.pending_restart = True         # a re-detect landed during the run
            return real(*a, **k)

        with mock.patch.object(assemble, "assemble", fresh_link_arrives):
            engine.submit(job)
            self.assertTrue(wait_for(lambda: job.state in ("done", "failed"), 60))
        self.assertEqual(job.state, "done", job.error)
        self.assertTrue(wait_for(lambda: not job.capture.headers, 5),
                        sorted(job.capture.headers))


class SecretHeadersTest(unittest.TestCase):
    HEADERS = {"Cookie": "c", "X-Api-Key": "k", "X-Auth-Token": "t", "X-CSRF-Token": "x",
               "Referer": "https://page.test/", "Origin": "https://page.test"}

    def test_only_the_playlists_own_host_gets_them(self):
        cap = Capture(headers=dict(self.HEADERS), origin_host="cdn.example.invalid")
        self.assertEqual(set(cap.replay("https://other.example.invalid/seg.ts")),
                         {"Referer", "Origin"})
        self.assertEqual(set(cap.replay("https://cdn.example.invalid/seg.ts")),
                         set(self.HEADERS))

    def test_other_headers_still_go_to_every_host(self):
        cap = Capture(headers={"Accept-Language": "en", "X-Requested-With": "x",
                               "Sec-Fetch-Mode": "cors", "X-Api-Key": "k"},
                      origin_host="cdn.example.invalid")
        self.assertEqual(set(cap.replay("https://other.example.invalid/seg.ts")),
                         {"Accept-Language", "X-Requested-With", "Sec-Fetch-Mode"})

    def test_an_oserror_shows_no_path(self):
        work = tempfile.mkdtemp(prefix="sg-priv-os-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        engine, _s = make_engine(self, work)
        job = _job(work)
        engine.register(job)
        from app.core import engine_run
        with mock.patch.object(engine_run.EngineRun, "_prepare",
                               side_effect=PermissionError(13, "Permission denied",
                                                           "/srv/someone/secret/part")):
            engine.submit(job)
            self.assertTrue(wait_for(lambda: job.state == "failed", 20), job.state)
        self.assertNotIn("/srv/someone", job.error)

    def test_a_link_file_keeps_them_only_with_the_opt_in(self):
        work = tempfile.mkdtemp(prefix="sg-priv-links-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        store = LinkStore(Path(work, "links"), capture_factory=Capture)
        job = _job(work)
        job.id = 5
        job.capture.headers = dict(self.HEADERS)
        store.save(job, remember=False)
        import json
        saved = json.loads(store.path(5).read_text())["headers"]
        self.assertEqual(set(saved), {"Referer", "Origin"})


class ResumeFileModeTest(unittest.TestCase):
    def test_resume_json_is_private(self):
        work = tempfile.mkdtemp(prefix="sg-priv-resume-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        folder = WorkDir(os.path.join(work, "jobs", "1-x"))
        folder.ensure()
        self.assertTrue(folder.write_resume({"segments": 1}))
        assert_mode(self, Path(folder.path, "resume.json"), 0o600)


if __name__ == "__main__":
    unittest.main()
