"""today's engine against the realistic SignedHlsSite.

Only behaviour that works today is pinned here: a full download through a
master whose every fetch mints fresh signatures, browser-first audio through a
302 hop, Cookie only to the playlist origin and Referer to both, and AES-128
with media sequence 7 (implicit and explicit IV). Behaviours that are broken
today (expired links during Continue, quit/recovery) get failing tests in
their FIX slices instead.
"""

import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.media import contents, tools  # noqa: E402
from app.context import App  # noqa: E402
from app.hls.capture import Capture  # noqa: E402
from fixtures.signed_hls import SignedHlsSite, build_content  # noqa: E402
from test_pipeline import wait_for  # noqa: E402
from helpers import make_engine  # noqa: E402

HAVE_FFMPEG = tools.find_tool("ffmpeg") is not None


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class RealisticDownloadTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.work = tempfile.mkdtemp(prefix="sg-realistic-")
        cls.content = build_content(cls.work)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.work, ignore_errors=True)

    def _download(self, **site_kw):
        site = SignedHlsSite(self.content, **site_kw).start()
        self.addCleanup(site.stop)
        run = tempfile.mkdtemp(dir=self.work, prefix="run-")
        self.addCleanup(lambda: shutil.rmtree(run, ignore_errors=True))
        engine, _s = make_engine(self, run)
        headers = site.capture_headers()
        job = App.__new__(App).create_job(
            stream_url=site.master_url,
            capture=Capture(headers=dict(headers), user_agent=headers["User-Agent"],
                            origin_host="127.0.0.1"),
            mode="full", start=None, end=None, exact=False, quality="",
            title="Fixture video", filename_base="Fixture video",
            out_dir=os.path.join(run, "out"), page_url=site.page_url,
            is_master=True,
            # the tab loaded the English original through its 302 hop
            tab_playlists=[(site.playlist_origin + "/hop/a/en", 9)])
        engine.submit(job)
        self.assertTrue(wait_for(lambda: job.state in ("done", "failed"), 120),
                        f"job never ended: {job.state}")
        self.assertEqual(job.state, "done", job.error)
        return site, job

    def test_full_download_with_fresh_signatures(self):
        site, job = self._download()
        kinds = contents.stream_kinds(job.path)
        self.assertEqual(kinds, {"video", "audio"})
        statuses = site.statuses()
        self.assertNotIn(403, statuses)
        self.assertIn(302, statuses, "the English audio playlist came through the hop")

    def test_browser_first_audio_beats_the_default_dub(self):
        _site, job = self._download()
        self.assertEqual(job.audio_name, "English original")

    def test_cookie_only_to_the_playlist_origin_referer_to_both(self):
        site, _job = self._download()
        cdn = [r for r in site.requests if r.origin == "cdn"]
        own = [r for r in site.requests if r.origin == "playlist"]
        self.assertTrue(cdn and own)
        self.assertFalse(any(r.has_cookie for r in cdn), "a cookie reached the CDN")
        self.assertTrue(all(r.has_referer for r in cdn))
        self.assertTrue(any(r.has_cookie and r.path == "/watch/master.m3u8"
                            for r in own))

    def test_aes_128_with_media_sequence_7_implicit_iv(self):
        site, job = self._download(aes="implicit", media_sequence=7)
        self.assertTrue(contents.has_video(job.path))
        self.assertTrue(any(r.path == "/key.bin" and r.status == 200
                            for r in site.requests))

    def test_aes_128_with_an_explicit_iv(self):
        _site, job = self._download(aes="explicit")
        self.assertTrue(contents.has_video(job.path))


if __name__ == "__main__":
    unittest.main()
