"""Probe, transport and fetcher of file jobs against the
file fixture (localhost only, invented names). Every fixture behaviour
ends in the right bytes or a plain error; a cookie never reaches a second
host; the per-host cap and the If-Range validator are used."""

import hashlib
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.core.host_limit import HostLimit  # noqa: E402
from app.files import fetcher, probe as fprobe, segments  # noqa: E402
from app.files.probe import LinkExpired, ProbeError  # noqa: E402
from app.hls.capture import Capture  # noqa: E402
from fixtures.file_site import FileSite  # noqa: E402

MIB = 1024 * 1024


class Case(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.site = FileSite({"big.bin": 20 * MIB, "small.bin": 300_000}).start()

    @classmethod
    def tearDownClass(cls):
        cls.site.stop()

    def setUp(self):
        self.site.requests.clear()
        self.dir = tempfile.mkdtemp(prefix="hb-files-")
        self.addCleanup(lambda: __import__("shutil").rmtree(self.dir, True))
        cap = Capture(headers={"Cookie": "session=invented", "Referer": "http://127.0.0.1/"},
                      user_agent="test-agent", origin_host="127.0.0.1")
        self.headers_for = cap.replay

    def get(self, path, name, concurrency=4, **kw):
        info = fprobe.probe(self.site.url(path), self.headers_for, sleep=lambda s: None)
        part = os.path.join(self.dir, "x.part")
        with open(part, "wb") as f:
            if info.total:
                f.truncate(info.total)
        counted = []
        ranges = fetcher.download(info, self.headers_for, part, concurrency=concurrency,
                                  on_bytes=counted.append, on_reset=counted.clear,
                                  sleep=lambda s: None, **kw)
        with open(part, "rb") as f:
            data = f.read()
        if not info.total:
            end = max(b for _a, b in ranges) + 1
            data = data[:end]
        return info, data, sum(counted)

    def same(self, data, name, version=1):
        self.assertEqual(hashlib.sha256(data).hexdigest(),
                         hashlib.sha256(self.site.content(name, version)).hexdigest())


class BackoffTest(unittest.TestCase):
    def test_the_real_waits_between_tries_are_1_2_4_8_seconds(self):
        # the slow tests patch BACKOFF; the real values stay pinned here
        self.assertEqual(fetcher.BACKOFF, (1, 2, 4, 8))


class ManifestSniffTest(unittest.TestCase):
    def test_an_mpd_after_a_long_prolog_is_still_a_manifest(self):
        # Add link looked at 512 bytes, the playlist
        # reader at 1024: one rule now (dash.mpd.looks_like_mpd)
        body = b'<?xml version="1.0"?>\n<!-- ' + b"c" * 600 + b' -->\n<MPD xmlns="x">'
        self.assertEqual(fprobe.manifest_kind(body), "DASH manifest")
        self.assertEqual(fprobe.manifest_kind(b"\xef\xbb\xbf #EXTM3U\n"), "HLS playlist")
        self.assertEqual(fprobe.manifest_kind(b"\x00\x00\x00 ftypisom"), "")


class ProbeTest(Case):
    def test_a_normal_file(self):
        info = fprobe.probe(self.site.url("/f/big.bin"), self.headers_for)
        self.assertEqual((info.total, info.ranges, info.strong), (20 * MIB, True, True))
        self.assertTrue(info.last_modified)
        self.assertEqual(info.manifest, "")
        r = self.site.requests[-1]
        self.assertEqual((r.method, r.accept_encoding), ("GET", "identity"))

    def test_a_manifest_named_like_a_video_is_refused_later(self):
        self.assertEqual(fprobe.probe(self.site.url("/fake/video.mp4"), self.headers_for).manifest,
                         "HLS playlist")
        self.assertEqual(fprobe.probe(self.site.url("/fake/movie.mp4"), self.headers_for).manifest,
                         "DASH manifest")

    def test_no_ranges_and_no_length(self):
        info = fprobe.probe(self.site.url("/norange/big.bin"), self.headers_for)
        self.assertEqual((info.total, info.ranges), (20 * MIB, False))
        info = fprobe.probe(self.site.url("/chunked/small.bin"), self.headers_for)
        self.assertEqual((info.total, info.ranges), (None, False))

    def test_a_redirect_to_another_host_drops_the_cookie(self):
        info = fprobe.probe(self.site.url("/redirect/small.bin"), self.headers_for)
        self.assertIn("localhost", info.url)
        a, b = self.site.requests[-2], self.site.requests[-1]
        self.assertEqual((a.origin, a.has_cookie), ("a", True))
        self.assertEqual((b.origin, b.has_cookie, b.has_referer), ("b", False, True))

    def test_a_non_web_redirect_is_refused_plainly(self):
        with self.assertRaises(ProbeError) as e:
            fprobe.probe(self.site.url("/redirect-scheme/small.bin"), self.headers_for)
        self.assertIn("http and https", str(e.exception))

    def test_a_one_time_link_used_up_needs_a_new_link(self):
        self.site.reset_once()
        fprobe.probe(self.site.url("/once/small.bin"), self.headers_for)
        with self.assertRaises(LinkExpired):
            fprobe.probe(self.site.url("/once/small.bin"), self.headers_for)


class DownloadTest(Case):
    def test_segmented_download_is_exact_and_uses_several_connections(self):
        info, data, counted = self.get("/f/big.bin", "big.bin")
        self.same(data, "big.bin")
        self.assertEqual(counted, 20 * MIB)
        ranged = [r for r in self.site.requests if r.byte_range and r.status == 206]
        self.assertGreaterEqual(len(ranged), 1 + 4)

    def test_a_site_ignoring_ranges_is_one_stream(self):
        _info, data, counted = self.get("/norange/big.bin", "big.bin")
        self.same(data, "big.bin")
        self.assertEqual(counted, 20 * MIB)

    def test_chunked_without_length(self):
        _info, data, _c = self.get("/chunked/small.bin", "small.bin")
        self.same(data, "small.bin")

    def test_gzip_offsets_are_raw_bytes(self):
        info, data, _c = self.get("/gzip/big.bin", "big.bin")
        self.assertEqual(info.encoding, "")      # identity was honoured
        self.same(data, "big.bin")

    def test_a_dropped_connection_is_retried(self):
        self.site.drops = 1
        _info, data, _c = self.get("/drop/small.bin", "small.bin", concurrency=1)
        self.same(data, "small.bin")

    def test_busy_waits_for_retry_after(self):
        for form in ("seconds", "date"):
            with self.subTest(form=form):
                self.site.busy = 1
                _i, data, _c = self.get(f"/busy/429/{form}/small.bin", "small.bin",
                                        concurrency=1)
                self.same(data, "small.bin")

    def test_resume_sends_if_range_with_the_strong_etag(self):
        info = fprobe.probe(self.site.url("/f/big.bin"), self.headers_for)
        part = os.path.join(self.dir, "r.part")
        with open(part, "wb") as f:
            f.write(self.site.content("big.bin")[:8 * MIB])
            f.truncate(info.total)
        self.site.requests.clear()
        fetcher.download(info, self.headers_for, part, concurrency=2,
                         done=[[0, 8 * MIB - 1]], sleep=lambda s: None)
        with open(part, "rb") as f:
            self.same(f.read(), "big.bin")
        self.assertTrue(all(r.if_range == info.etag for r in self.site.requests))
        self.assertFalse(any(r.byte_range.startswith("bytes=0-") for r in self.site.requests))

    def test_a_changed_file_on_resume_starts_from_zero(self):
        info = fprobe.probe(self.site.url("/etagchange/small.bin"), self.headers_for)
        part = os.path.join(self.dir, "c.part")
        with open(part, "wb") as f:
            f.write(b"\0" * info.total)
        fetcher.download(info, self.headers_for, part, concurrency=1,
                         done=[[0, 99_999]], sleep=lambda s: None)
        with open(part, "rb") as f:
            data = f.read()
        self.assertEqual(data, self.site.content("small.bin", self.site.version("small.bin")))

    def test_the_host_cap_is_used(self):
        used = []

        class Spy(HostLimit):
            def slot(self, host, **kw):
                used.append(host)
                return super().slot(host, **kw)

        self.get("/f/big.bin", "big.bin", limit=Spy(per_host=2))
        self.assertTrue(used and set(used) == {"127.0.0.1"})

    def test_a_refused_range_needs_a_new_link(self):
        self.site.reset_once()
        info = fprobe.probe(self.site.url("/once/small.bin"), self.headers_for)
        part = os.path.join(self.dir, "o.part")
        open(part, "wb").close()
        with self.assertRaises(LinkExpired):
            fetcher.download(info, self.headers_for, part, sleep=lambda s: None)


class ForgedAnswerTest(unittest.TestCase):
    """A 206 for other bytes than asked is never written."""

    def test_a_wrong_content_range_is_refused(self):
        from app.files import transport

        class Raw:
            def stream(self, n, decode_content=False):
                yield b"x" * 10

        class Answer:
            status_code = 206
            headers = {"Content-Range": "bytes 5-14/100"}
            raw = Raw()

            def close(self):
                pass

        part = os.path.join(tempfile.mkdtemp(prefix="hb-forged-"), "f.part")
        self.addCleanup(lambda: __import__("shutil").rmtree(os.path.dirname(part), True))
        with open(part, "wb") as f:
            f.truncate(100)
        board = segments.Board([[0, 99]])
        with self.assertRaises(transport.RangeMismatch):
            transport.fetch("http://files.example.invalid/f.bin", lambda u: {}, part,
                            board.segments[0], board, total=100, get=lambda *a, **k: Answer())
        with open(part, "rb") as f:
            self.assertEqual(f.read(), b"\0" * 100, "forged bytes were written")
        self.assertEqual(board.segments[0].pos, -1)


class HopHeadersTest(unittest.TestCase):
    def test_own_range_headers_and_a_downgrade(self):
        from app.files.probe import hop_headers
        captured = {"Cookie": "a=b", "Range": "bytes=5-", "If-None-Match": '"x"',
                    "If-Modified-Since": "y", "Referer": "r"}
        same = hop_headers(captured, "https", "https://files.example.invalid/x")
        self.assertEqual(set(same), {"Cookie", "Referer"})
        down = hop_headers(captured, "https", "http://files.example.invalid/x")
        self.assertEqual(set(down), {"Referer"}, "a cookie went over plain http")


class DowngradeEveryRangeTest(unittest.TestCase):
    """After an https link redirected to plain http, the
    ranged fetches (which start from the final address) send no cookie
    either; only the probe's own hop dropped it."""

    def test_no_credentials_on_the_ranges_after_https_to_http(self):
        from app.files import transport
        sent = []

        class Raw:
            def read(self, n, decode_content=False):
                return b"x" * 10

            def stream(self, n, decode_content=False):
                yield b"x" * 10

        class Answer:
            def __init__(self, status, headers):
                self.status_code, self.headers, self.raw = status, headers, Raw()

            def close(self):
                pass

        def get(url, headers=None, **kw):
            sent.append((url, dict(headers)))
            if url.startswith("https:"):
                return Answer(302, {"Location": "http://files.example.invalid/f.bin"})
            first = int(headers["Range"].split("=")[1].split("-")[0])
            return Answer(206, {"Content-Range": f"bytes {first}-{first + 9}/100"})

        captured = {"Cookie": "a=b", "Authorization": "Bearer t", "Referer": "r"}
        info = fprobe.probe("https://files.example.invalid/f.bin", lambda u: captured, get=get)
        self.assertEqual(info.url, "http://files.example.invalid/f.bin")
        part = os.path.join(tempfile.mkdtemp(prefix="hb-down-"), "f.part")
        self.addCleanup(lambda: __import__("shutil").rmtree(os.path.dirname(part), True))
        with open(part, "wb") as f:
            f.truncate(100)
        board = segments.Board([[0, 9]])
        sent.clear()
        transport.fetch(info.url, lambda u: captured, part, board.segments[0], board,
                        total=100, get=get, first_scheme=info.first_scheme)
        self.assertTrue(sent)
        for url, headers in sent:
            self.assertNotIn("Cookie", headers, url)
            self.assertNotIn("Authorization", headers, url)
            self.assertIn("Referer", headers)


class OneRange:
    """The `get` of the tests below: opens of the range that starts at
    `at` fail with a connection error `times` times (None: always), or go
    to `to` instead; every other open reaches the fixture."""

    def __init__(self, at, times=None, to=None, busy_for=None):
        self.at, self.left, self.to, self.busy_for = at, times, to, busy_for
        self.refused = 0
        self.fifth = threading.Event()
        self.lock = threading.Lock()

    def __call__(self, url, headers=None, **kw):
        if (headers or {}).get("Range", "").startswith(f"bytes={self.at}-"):
            if self.busy_for is not None:
                return Busy429(self.busy_for)
            if self.to:
                url = self.to
            else:
                with self.lock:
                    refuse = self.left is None or self.left > 0
                    if refuse:
                        self.left = None if self.left is None else self.left - 1
                        self.refused += 1
                        if self.refused == segments.TRIES:
                            self.fifth.set()
                if refuse:
                    raise requests.exceptions.ConnectionError("refused")
        return requests.get(url, headers=headers, **kw)


class Busy429:
    """A 429 answer asking for a long wait (the fixture's own says 1 s)."""
    status_code = 429

    def __init__(self, seconds):
        self.headers = {"Retry-After": str(seconds)}

    def close(self):
        pass


class OneRangeInTroubleTest(Case):
    """Pause turned a download into Failed: one range
    ran out of its tries while the others kept going, and the stored
    error failed the job at the next Pause (or at the end). Ranges of
    /slow/big.bin: 4 of 5 MiB; the third starts at 10 MiB."""

    THIRD = 10 * MIB

    def setUp(self):
        super().setUp()
        delay, self.site.slow_delay = self.site.slow_delay, 0.02
        self.addCleanup(setattr, self.site, "slow_delay", delay)
        backoff = mock.patch.object(fetcher, "BACKOFF", (0.2,) * 4)   # _wait counts real time
        backoff.start()
        self.addCleanup(backoff.stop)
        self.info = fprobe.probe(self.site.url("/slow/big.bin"), self.headers_for)
        self.part = os.path.join(self.dir, "t.part")
        with open(self.part, "wb") as f:
            f.truncate(self.info.total)

    def run_download(self, get, pause=None, counted=None):
        """download() in a thread, wired like engine_file; (thread, outcome)."""
        out = {}
        kw = {} if pause is None else {"cancel": pause.wait,
                                       "paused": lambda: not pause.is_set()}

        def go():
            try:
                out["ranges"] = fetcher.download(
                    self.info, self.headers_for, self.part, concurrency=4, get=get,
                    limit=HostLimit(), sleep=time.sleep,
                    on_bytes=None if counted is None else counted.append, **kw)
            except BaseException as e:      # noqa: BLE001 - the test reads it
                out["error"] = e
        t = threading.Thread(target=go, daemon=True)
        t.start()
        return t, out

    def whole(self):
        with open(self.part, "rb") as f:
            self.same(f.read(), "big.bin")

    def test_one_range_that_cannot_connect_for_a_while_does_not_fail_the_job(self):
        get = OneRange(self.THIRD, times=segments.TRIES)
        t, out = self.run_download(get)
        t.join(60)
        self.assertFalse(t.is_alive())
        self.assertNotIn("error", out)
        self.assertEqual(get.refused, segments.TRIES)
        self.whole()

    def test_a_pause_never_turns_into_a_failure(self):
        get = OneRange(self.THIRD, times=segments.TRIES)
        pause = threading.Event()
        pause.set()
        t, out = self.run_download(get, pause)
        self.assertTrue(get.fifth.wait(30))
        pause.clear()                       # the user's Pause, the others mid-range
        t.join(1.0)
        self.assertTrue(t.is_alive(), f"ended while paused: {out}")
        pause.set()                         # Continue
        t.join(60)
        self.assertNotIn("error", out)
        self.whole()

    def test_a_range_that_never_connects_still_ends_plainly(self):
        # the guard of the fix: a range kept trying while the site sends
        # still gives up once nothing arrives any more (never a hang)
        start = time.monotonic()
        t, out = self.run_download(OneRange(self.THIRD))
        t.join(60)
        self.assertFalse(t.is_alive())
        self.assertIsInstance(out.get("error"), ProbeError)
        self.assertIn("The site could not be reached (ConnectionError)", str(out["error"]))
        self.assertLess(time.monotonic() - start, 30)

    def test_a_failure_ends_a_long_busy_wait_of_another_range(self):
        # a range waiting out Retry-After (up to minutes)
        # stops when another range fails, instead of holding the job
        busy = OneRange(5 * MIB, busy_for=60)
        refused = OneRange(self.THIRD, to=self.site.url("/refused/big.bin"))

        def get(url, headers=None, **kw):
            start = (headers or {}).get("Range", "")
            return (busy if start.startswith(f"bytes={5 * MIB}-") else refused)(
                url, headers=headers, **kw)
        start = time.monotonic()
        t, out = self.run_download(get)
        t.join(30)
        self.assertFalse(t.is_alive(), "still waiting out the 60 s Retry-After")
        self.assertIsInstance(out.get("error"), LinkExpired)
        self.assertLess(time.monotonic() - start, 20)

    def test_an_expired_link_stops_the_other_ranges_at_once(self):
        # part B: a real failure shows when it happens, never later at a
        # Pause; the other ranges stop instead of downloading on
        counted = []
        get = OneRange(self.THIRD, to=self.site.url("/refused/big.bin"))
        t, out = self.run_download(get, counted=counted)
        t.join(60)
        self.assertFalse(t.is_alive())
        self.assertIsInstance(out.get("error"), LinkExpired)
        self.assertLess(sum(counted), self.info.total // 2)


class HalvingTest(unittest.TestCase):
    def test_minimums(self):
        self.assertEqual(segments.MIN_SEGMENT, 4 * MIB)
        self.assertEqual(segments.ONE_CONNECTION_BELOW, 8 * MIB)


if __name__ == "__main__":
    unittest.main()
