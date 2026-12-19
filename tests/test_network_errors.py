"""What the site does mid-download must end failed with a
plain message (never a traceback); a failure keeps the partial folder so a
failed job can resume - 403/410 expiry with the re-detect path, 5xx retried
then failed, connection reset, a 200 carrying an HTML error page, a
zero-length segment, and AES-128 key fetch failure.
"""

import http.server
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import requests as rq

from app.store import settings as cfg
from app.media import tools
from app.context import App
from app.hls.capture import Capture
from app.core import engine as dl
from test_pipeline import HAVE_FFMPEG, GOOD_HEADERS, SiteHandler, fresh_capture, make_site, wait_for
from helpers import make_engine


class FakeResponse:
    def __init__(self, status, content=b""):
        self.status_code = status
        self.content = content
        # an error page says what it is (the stub once had
        # no headers at all and the engine failed on that, not on the page)
        self.headers = ({"Content-Type": "text/html"}
                        if content.lstrip().startswith(b"<") else {})

    def iter_content(self, chunk_size=None):
        yield self.content

    def close(self):
        pass

    def raise_for_status(self):
        if self.status_code >= 400:
            raise rq.HTTPError(f"{self.status_code} error")


def segment_name(url):
    return url.rsplit("/", 1)[-1].split("?")[0]


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class NetworkErrorsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.work = tempfile.mkdtemp(prefix="sg-net-")
        cls.site, cls.dur = make_site(cls.work, seconds=12)
        handler = type("H", (SiteHandler,), {"site_dir": cls.site})
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()
        import re as _re

        text = open(os.path.join(cls.site, "out.m3u8")).read()
        cls.seg_names = sorted(set(_re.findall(r"(seg\d+\.m4s)", text)))
        cls.init_name = "init.mp4"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        shutil.rmtree(cls.work, ignore_errors=True)

    def _engine(self):
        work = tempfile.mkdtemp(dir=self.work, prefix="run-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        return make_engine(self, work)

    def _submit_full(self, engine, work):
        from app.context import App as _App

        out = os.path.join(work, "out")
        os.makedirs(out, exist_ok=True)
        job = _App.__new__(_App).create_job(
            stream_url=self.base + "/out.m3u8", capture=fresh_capture(),
            mode="full", start=None, end=None, exact=False, quality="",
            title="Net", filename_base="Net", out_dir=out,
            page_url="https://page.test/watch/42", is_master=False)
        engine.submit(job)
        return job

    def _wait_end(self, job, timeout=300):
        self.assertTrue(wait_for(
            lambda: job.state in ("done", "failed", "cancelled"), timeout),
            f"job never ended (state={job.state})")

    def _assert_clean_failure(self, job, *needles):
        self.assertEqual(job.state, "failed", f"state={job.state}: {job.error}")
        self.assertTrue(job.error, "a failure needs a message")
        self.assertNotIn("Traceback", job.error)
        for needle in needles:
            self.assertIn(needle, job.error)
        self.assertTrue(job.tmp_dir and os.path.isdir(job.tmp_dir),
                        "failed partials are kept for resume")
        self.assertEqual(list(Path(job.tmp_dir).glob("*.part")), [],
                         "torn .part files must not be left behind")

    def test_mid_download_403_is_expired_with_redetect(self):
        """Two segments succeed, then the site refuses: expired link."""
        engine, _s = self._engine()
        original = dl.requests.get
        served = {"n": 0}

        def flaky(url, **kwargs):
            name = segment_name(url)
            if name.endswith(".m3u8") or name == self.init_name:
                return original(url, **kwargs)
            served["n"] += 1
            if served["n"] > 2:
                return FakeResponse(403)
            return original(url, **kwargs)

        dl.requests.get = flaky
        try:
            job = self._submit_full(engine, engine.settings.output_dir + "/..")
            self._wait_end(job)
        finally:
            dl.requests.get = original
        self._assert_clean_failure(job, "expired", "Re-detect")

    def test_500_retries_then_fails_cleanly(self):
        engine, _s = self._engine()
        original = dl.requests.get
        calls = {"n": 0}

        def broken(url, **kwargs):
            name = segment_name(url)
            if name.endswith(".m3u8") or name == self.init_name:
                return original(url, **kwargs)
            if name == self.seg_names[0]:
                calls["n"] += 1
                raise rq.ConnectionError("simulated reset by peer")
            return original(url, **kwargs)

        dl.requests.get = broken
        try:
            job = self._submit_full(engine, engine.settings.output_dir + "/..")
            self._wait_end(job, timeout=400)
        finally:
            dl.requests.get = original
        self.assertGreaterEqual(calls["n"], 2, "the worker gave up without retrying")
        self._assert_clean_failure(job)

    def test_html_error_page_in_a_200_segment(self):
        engine, _s = self._engine()
        original = dl.requests.get
        poisoned = {self.seg_names[0]}

        def poison(url, **kwargs):
            name = segment_name(url)
            if name in poisoned:
                return FakeResponse(200, b"<html><body>error page</body></html>")
            return original(url, **kwargs)

        dl.requests.get = poison
        try:
            job = self._submit_full(engine, engine.settings.output_dir + "/..")
            self._wait_end(job)
        finally:
            dl.requests.get = original
        self._assert_clean_failure(job)

    def test_zero_length_segment(self):
        engine, _s = self._engine()
        original = dl.requests.get
        empty = {self.seg_names[0]}

        def hollow(url, **kwargs):
            name = segment_name(url)
            if name in empty:
                return FakeResponse(200, b"")
            return original(url, **kwargs)

        dl.requests.get = hollow
        try:
            job = self._submit_full(engine, engine.settings.output_dir + "/..")
            self._wait_end(job)
        finally:
            dl.requests.get = original
        self._assert_clean_failure(job)


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class EncryptedStreamTest(unittest.TestCase):
    """AES-128 end to end: the happy path works, a refused key fails plainly."""

    @classmethod
    def setUpClass(cls):
        cls.work = tempfile.mkdtemp(prefix="sg-enc-")
        cls.site = os.path.join(cls.work, "site")
        os.makedirs(cls.site, exist_ok=True)
        key = os.urandom(16)
        with open(os.path.join(cls.site, "key.bin"), "wb") as f:
            f.write(key)
        with open(os.path.join(cls.site, "keyinfo.txt"), "w") as f:
            f.write("key.bin\n%s\n" % os.path.join(cls.site, "key.bin"))
        tools.run(["-y", "-f", "lavfi", "-i",
                   "testsrc2=size=320x240:rate=15:duration=12",
                   "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=12",
                   "-c:v", "libx264", "-preset", "ultrafast",
                   "-g", "60", "-keyint_min", "60", "-sc_threshold", "0",
                   "-c:a", "aac", "-f", "hls", "-hls_time", "4",
                   "-hls_segment_filename", "seg%d.ts",
                   "-hls_key_info_file", "keyinfo.txt", "out.m3u8"],
                  timeout=240, cwd=cls.site)
        handler = type("H", (SiteHandler,), {"site_dir": cls.site})
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        shutil.rmtree(cls.work, ignore_errors=True)

    def _run(self, key_ok=True, key_fails_once=False):
        from app.context import App as _App

        work = tempfile.mkdtemp(dir=self.work, prefix="run-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        engine, _s = make_engine(self, work)
        out = os.path.join(work, "out")
        os.makedirs(out, exist_ok=True)
        original = dl.requests.get

        failed = []

        def gate(url, **kwargs):
            if not key_ok and segment_name(url) == "key.bin":
                return FakeResponse(403)
            if key_fails_once and segment_name(url) == "key.bin" and not failed:
                failed.append(url)
                raise dl.requests.exceptions.ConnectionError("reset")
            return original(url, **kwargs)

        dl.requests.get = gate
        try:
            job = _App.__new__(_App).create_job(
                stream_url=self.base + "/out.m3u8", capture=fresh_capture(),
                mode="full", start=None, end=None, exact=False, quality="",
                title="Enc", filename_base="Enc", out_dir=out,
                page_url="https://page.test/watch/42", is_master=False)
            engine.submit(job)
            self.assertTrue(wait_for(
                lambda: job.state in ("done", "failed", "cancelled"), 300),
                f"state={job.state}")
        finally:
            dl.requests.get = original
        return job

    def test_encrypted_download_decrypts(self):
        job = self._run(key_ok=True)
        self.assertEqual(job.state, "done", job.error)
        self.assertTrue(os.path.isfile(job.path))
        out = __import__("subprocess").run(
            [tools.find_tool("ffmpeg"), "-hide_banner", "-i", job.path],
            capture_output=True, text=True, timeout=120).stderr
        self.assertIn("Video:", out)
        self.assertIn("Audio:", out)

    def test_a_key_that_fails_once_is_tried_again(self):
        # one key timeout failed the job
        job = self._run(key_fails_once=True)
        self.assertEqual(job.state, "done", job.error)

    def test_refused_key_fails_plainly(self):
        job = self._run(key_ok=False)
        self.assertEqual(job.state, "failed", job.state)
        self.assertTrue(job.error)
        self.assertNotIn("Traceback", job.error)
        self.assertIn("key", job.error.lower())
        self.assertTrue(job.tmp_dir and os.path.isdir(job.tmp_dir),
                        "failed partials are kept for resume")


if __name__ == "__main__":
    unittest.main()
