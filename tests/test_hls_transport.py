"""The hls transport contract.

- a cancel during a slow (trickling) segment returns within a second, in
  the transport and through the engine;
- cancel always wins over a worker error;
- an expired signature raises the typed ExpiredError at the source (the
  engine no longer guesses from the message text);
- segments are streamed with a size cap (MAX_SEGMENT_BYTES);
- AES-128 is decrypted chunk by chunk with the same result as before;
- one planner: a kept "range-full" download is judged by the same segment
  choice the plan used;
- Capture never shows header values in its repr.
"""

import http.server
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import make_engine  # noqa: E402

from app.core import engine as dl  # noqa: E402
from app.context import App  # noqa: E402
from app.hls import aes, fetch, planner, segments  # noqa: E402
from app.hls.cancel import CancelToken, Cancelled  # noqa: E402
from app.hls.capture import Capture  # noqa: E402
from app.hls.playlist import HlsError, parse_playlist  # noqa: E402
from fixtures.signed_hls import SignedHlsSite, build_content  # noqa: E402
from test_pipeline import (GOOD_HEADERS, HAVE_FFMPEG, fresh_capture,  # noqa: E402
                           make_site, start_server, wait_for)

TRICKLE = b"\x47" * 188          # one TS packet per write


class TrickleHandler(http.server.BaseHTTPRequestHandler):
    """seg*.ts trickle 188 bytes every 50 ms (a 2 MB segment would take
    minutes); /bad*.ts answer 403 after `refuse_delay`; v.m3u8 lists them."""

    segments = 4
    refuse_delay = 0.0
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def do_GET(self):
        name = self.path.split("?")[0].lstrip("/")
        if name == "v.m3u8":
            prefix = "bad" if getattr(self.server, "refuse", False) else "seg"
            body = ["#EXTM3U", "#EXT-X-VERSION:3", "#EXT-X-TARGETDURATION:4",
                    "#EXT-X-MEDIA-SEQUENCE:0"]
            for i in range(self.segments):
                body += ["#EXTINF:4.0,", f"{prefix}{i}.ts"]
            body.append("#EXT-X-ENDLIST")
            data = ("\n".join(body) + "\n").encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/vnd.apple.mpegurl")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if name.startswith("bad"):
            time.sleep(self.refuse_delay)
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "video/mp2t")
        self.send_header("Content-Length", str(len(TRICKLE) * 10_000))
        self.end_headers()
        try:
            for _ in range(10_000):
                self.wfile.write(TRICKLE)
                self.wfile.flush()
                time.sleep(0.05)
        except (BrokenPipeError, ConnectionResetError):
            pass


def _serve(handler):
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    httpd.daemon_threads = True
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}"


class CancelTokenTest(unittest.TestCase):
    def test_token_checks_and_sleeps(self):
        token = CancelToken()
        token.check()
        self.assertFalse(token.is_set())
        start = time.monotonic()
        threading.Timer(0.1, token.cancel).start()
        self.assertTrue(token.sleep(5.0))
        self.assertLess(time.monotonic() - start, 1.0)
        with self.assertRaises(Cancelled):
            token.check()

    def test_token_shares_the_jobs_event(self):
        event = threading.Event()
        token = CancelToken(event)
        event.set()
        self.assertTrue(token.is_cancelled())


class SlowSegmentTest(unittest.TestCase):
    def setUp(self):
        self.httpd, self.base = _serve(TrickleHandler)
        self.addCleanup(self.httpd.shutdown)
        self.work = tempfile.mkdtemp(prefix="sg-trickle-")
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))

    def test_cancel_during_a_slow_segment_returns_within_a_second(self):
        token = CancelToken()
        out = os.path.join(self.work, "s.seg")
        result = {}

        def run():
            try:
                segments.download_segment(self.base + "/seg0.ts", {}, out, cancel=token)
            except BaseException as e:   # noqa: BLE001 - recorded for the assert
                result["error"] = e

        t = threading.Thread(target=run, daemon=True)
        t.start()
        time.sleep(0.5)
        start = time.monotonic()
        token.cancel()
        t.join(5)
        took = time.monotonic() - start
        self.assertFalse(t.is_alive(), "the segment download did not stop")
        self.assertLess(took, 1.0, f"cancel took {took:.2f}s")
        self.assertIsInstance(result.get("error"), Cancelled)
        self.assertEqual(os.listdir(self.work), [], "a .part file was left")

    def test_engine_cancel_during_slow_segments(self):
        engine, _s = make_engine(self, self.work)
        job = App.__new__(App).create_job(
            stream_url=self.base + "/v.m3u8", capture=fresh_capture(), mode="full",
            start=None, end=None, exact=False, quality="", title="Slow",
            filename_base="Slow", out_dir=os.path.join(self.work, "out"),
            page_url="https://page.test/x", is_master=False)
        engine.submit(job)
        self.assertTrue(wait_for(lambda: job.state == "downloading", 30), job.error)
        time.sleep(0.5)
        start = time.monotonic()
        engine.request_cancel(job.id)
        self.assertTrue(wait_for(lambda: job.state == "cancelled", 10, 0.02),
                        f"state={job.state} {job.error}")
        took = time.monotonic() - start
        self.assertLess(took, 1.5, f"the job took {took:.2f}s to stop")


class SpeedWhileAPartArrivesTest(unittest.TestCase):
    """The speed counts bytes as they arrive, so a part that is
    still coming in shows a speed (it read 0 until a whole part finished)."""

    setUp = SlowSegmentTest.setUp

    def test_every_chunk_is_counted(self):
        seen = []
        token = CancelToken()
        out = os.path.join(self.work, "s.seg")
        t = threading.Thread(target=lambda: self.assertRaises(
            Cancelled, segments.download_segment, self.base + "/seg0.ts", {}, out,
            cancel=token, on_chunk=seen.append), daemon=True)
        t.start()
        self.assertTrue(wait_for(lambda: sum(seen) >= 3 * len(TRICKLE), 10))
        token.cancel()
        t.join(5)

    def test_the_engine_shows_a_speed_before_any_part_is_done(self):
        engine, _s = make_engine(self, self.work)
        job = App.__new__(App).create_job(
            stream_url=self.base + "/v.m3u8", capture=fresh_capture(), mode="full",
            start=None, end=None, exact=False, quality="", title="Slow",
            filename_base="Slow", out_dir=os.path.join(self.work, "out"),
            page_url="https://page.test/x", is_master=False)
        engine.submit(job)
        self.addCleanup(engine.request_cancel, job.id)
        self.assertTrue(wait_for(lambda: job.state == "downloading", 30), job.error)
        self.assertTrue(wait_for(lambda: job.speed_bps() > 0, 10), "no speed while parts arrive")
        self.assertEqual(job.segments_done, 0, "no part finished: the speed is from the bytes")


class CancelWinsTest(unittest.TestCase):
    def test_cancel_beats_a_refusal_that_arrives_after_it(self):
        work = tempfile.mkdtemp(prefix="sg-cancel-wins-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        handler = type("H", (TrickleHandler,), {"refuse_delay": 0.8})
        httpd, base = _serve(handler)
        httpd.refuse = True
        self.addCleanup(httpd.shutdown)
        engine, _s = make_engine(self, work)
        job = App.__new__(App).create_job(
            stream_url=base + "/v.m3u8", capture=fresh_capture(), mode="full",
            start=None, end=None, exact=False, quality="", title="R",
            filename_base="R", out_dir=os.path.join(work, "out"),
            page_url="https://page.test/x", is_master=False)
        # this site refuses every part; The planning sends no
        # size probe any more, so the refusal meets the worker pool (the race)
        engine.submit(job)
        self.assertTrue(wait_for(lambda: job.state == "downloading", 30), job.error)
        time.sleep(0.2)            # the workers wait for their 403 now
        engine.request_cancel(job.id)
        self.assertTrue(wait_for(lambda: job.state in ("cancelled", "failed",
                                                       "waiting"), 20))
        self.assertEqual(job.state, "cancelled", f"a worker error beat cancel: {job.error}")


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class TypedExpiryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.work = tempfile.mkdtemp(prefix="sg-expiry-")
        cls.content = build_content(cls.work, seconds=10, seg=5)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.work, ignore_errors=True)

    def _media_url(self, site):
        headers = site.capture_headers()
        master = parse_playlist(fetch.fetch_playlist(site.master_url, headers),
                                site.master_url)
        return master.variants[0].uri, headers

    def test_expired_signature_raises_the_typed_error(self):
        for mode in ("403", "html"):
            with self.subTest(mode=mode):
                site = SignedHlsSite(self.content, ttl=30, expiry=mode).start()
                self.addCleanup(site.stop)
                url, headers = self._media_url(site)
                site.clock.advance(31)
                with self.assertRaises(fetch.ExpiredError):
                    fetch.fetch_playlist(url, headers)

    def test_the_engine_decides_by_type_not_by_text(self):
        self.assertTrue(dl.is_link_expired(fetch.ExpiredError("anything")))
        self.assertFalse(dl.is_link_expired(
            HlsError("this text says probably expired but is not a refusal")))
        self.assertTrue(issubclass(fetch.ExpiredError, HlsError))


class SizeCapTest(unittest.TestCase):
    def setUp(self):
        self.httpd, self.base = _serve(TrickleHandler)
        self.addCleanup(self.httpd.shutdown)
        self.work = tempfile.mkdtemp(prefix="sg-cap-")
        self.addCleanup(lambda: shutil.rmtree(self.work, ignore_errors=True))

    def test_the_cap_is_a_named_sane_constant(self):
        self.assertGreaterEqual(segments.MAX_SEGMENT_BYTES, 64 * 1024 * 1024)
        self.assertLessEqual(segments.MAX_SEGMENT_BYTES, 4 * 1024 * 1024 * 1024)

    def test_an_announced_absurd_length_is_refused_before_reading(self):
        out = os.path.join(self.work, "a.seg")
        start = time.monotonic()
        with self.assertRaises(segments.SegmentTooLarge):
            segments.download_segment(self.base + "/seg0.ts", {}, out, max_bytes=1000)
        self.assertLess(time.monotonic() - start, 1.0)
        self.assertEqual(os.listdir(self.work), [])

    def test_a_stream_growing_past_the_cap_is_stopped(self):
        class NoLength(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "video/mp2t")
                self.end_headers()
                try:
                    for _ in range(100):
                        self.wfile.write(b"\x00" * 4096)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        httpd, base = _serve(NoLength)
        self.addCleanup(httpd.shutdown)
        with self.assertRaises(segments.SegmentTooLarge):
            segments.download_segment(base + "/x.ts", {},
                                      os.path.join(self.work, "b.seg"), max_bytes=20_000)
        self.assertEqual(os.listdir(self.work), [])


class StreamDecryptTest(unittest.TestCase):
    def test_chunked_decryption_equals_the_whole_segment_decryption(self):
        from cryptography.hazmat.primitives import padding
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

        key, iv = os.urandom(16), os.urandom(16)
        plain = os.urandom(10_007)
        padder = padding.PKCS7(128).padder()
        padded = padder.update(plain) + padder.finalize()
        enc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
        data = enc.update(padded) + enc.finalize()
        for size in (1, 15, 16, 17, 4096, len(data)):
            with self.subTest(chunk=size):
                dec = aes.StreamDecryptor(key, iv)
                out = b"".join(dec.update(data[i:i + size])
                               for i in range(0, len(data), size)) + dec.finish()
                self.assertEqual(out, plain)


class CaptureReprTest(unittest.TestCase):
    def test_repr_and_str_show_header_names_only(self):
        cap = Capture(headers={"Cookie": "session=SECRETVALUE", "Referer": "https://p.example.invalid/x",
                               "Authorization": "Bearer TOKEN123"},
                      user_agent="UA-VALUE", captured_at=5.0, origin_host="203.0.113.9")
        for text in (repr(cap), str(cap), f"{cap}"):
            for secret in ("SECRETVALUE", "TOKEN123", "UA-VALUE", "p.example.invalid",
                           "203.0.113.9"):
                self.assertNotIn(secret, text)
            self.assertIn("Cookie", text)
            self.assertIn("Referer", text)


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class SharedPlannerTest(unittest.TestCase):
    """The plan and the resume inspection use one segment choice."""

    @classmethod
    def setUpClass(cls):
        cls.site_work = tempfile.mkdtemp(prefix="sg-planner-")
        cls.site, cls.dur = make_site(cls.site_work, seconds=24)
        cls.httpd, cls.base = start_server(cls.site)

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        shutil.rmtree(cls.site_work, ignore_errors=True)

    def test_planner_ranges(self):
        text = Path(self.site, "out.m3u8").read_text()
        pl = parse_playlist(text, self.base + "/out.m3u8")
        d = pl.duration
        self.assertEqual(planner.resolve_range(d, True, 3, 9), (None, None))
        self.assertEqual(planner.segment_span(pl, None, None, d, False),
                         (0, len(pl.segments) - 1))
        t0, t1 = planner.resolve_range(d, False, 5.0, 9.0)
        span = planner.segment_span(pl, t0, t1, d, False)
        self.assertEqual(span, (pl.index_at(5.0), pl.index_at(9.0)))
        self.assertEqual(planner.segment_span(pl, t0, t1, d, True),
                         (0, len(pl.segments) - 1))
        with self.assertRaises(planner.RangeError):
            planner.resolve_range(d, False, 9.0, 5.0)
        with self.assertRaises(planner.RangeError):
            planner.resolve_range(d, False, d + 1, None)

    def test_a_kept_range_full_download_matches_its_own_link(self):
        work = tempfile.mkdtemp(prefix="sg-planner-run-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        engine, _s = make_engine(self, work)
        os.environ["SG_TEST_DELAY"] = "0.4"
        self.addCleanup(os.environ.pop, "SG_TEST_DELAY", None)
        job = App.__new__(App).create_job(
            stream_url=self.base + "/out.m3u8", capture=fresh_capture(),
            mode="range", start=5.0, end=9.0, exact=False, quality="",
            title="RF", filename_base="RF", out_dir=os.path.join(work, "out"),
            page_url="https://page.test/x", is_master=False)
        job.mode = "range-full"        # what the full-video fallback runs
        engine.submit(job)
        self.assertTrue(wait_for(lambda: job.segments_done >= 1, 60), job.error)
        engine.cancel(job.id)
        self.assertTrue(wait_for(lambda: job.state == "cancelled", 30), job.state)
        os.environ.pop("SG_TEST_DELAY", None)
        cap = Capture(headers=dict(GOOD_HEADERS), user_agent="FF",
                      captured_at=1, origin_host="127.0.0.1")
        inspection = engine.inspect_resume(job, cap, self.base + "/out.m3u8")
        self.assertTrue(inspection.matches, inspection.reasons)



class IgnoredRangeTest(unittest.TestCase):
    """A part asked by byte range that comes back
    whole (200) was written as the part; the file transport refuses it."""

    def test_a_whole_file_answer_to_a_range_is_refused(self):
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from fixtures.file_site import FileSite
        from app.hls import playlist, segments
        site = FileSite().start()
        self.addCleanup(site.stop)
        work = tempfile.mkdtemp(prefix="hb-range200-")
        self.addCleanup(shutil.rmtree, work, True)
        out = os.path.join(work, "p.ts")
        with self.assertRaises(playlist.HlsError) as ctx:
            segments.download_segment(site.url("/norange/data.bin"), {}, out,
                                      byte_range=(1000, 4000))
        self.assertIn("in parts", str(ctx.exception))
        self.assertFalse(os.path.exists(out))

if __name__ == "__main__":
    unittest.main()
