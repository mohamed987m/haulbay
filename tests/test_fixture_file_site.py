"""The file fixture server (tests/fixtures/file_site.py) does
what the file jobs need, tested on its own before any file job uses it.

Raw http.client requests (no automatic decoding, redirects or retries), so
each behaviour is seen exactly as a download engine would see it."""

import email.utils
import gzip
import http.client
import os
import sys
import time
import unittest
from urllib.parse import urlsplit

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from fixtures.file_site import FileSite  # noqa: E402

MIB = 1024 * 1024


class Reply:
    def __init__(self, status, headers, body, error=None):
        self.status, self.headers, self.body, self.error = status, headers, body, error

    def h(self, name):
        return self.headers.get(name.lower())


def ask(url, method="GET", headers=None, timeout=10.0):
    """One raw request; a body cut short is returned with `error` set."""
    parts = urlsplit(url)
    conn = http.client.HTTPConnection(parts.hostname, parts.port, timeout=timeout)
    try:
        conn.request(method, parts.path + (f"?{parts.query}" if parts.query else ""),
                     headers=headers or {})
        resp = conn.getresponse()
        heads = {k.lower(): v for k, v in resp.getheaders()}
        try:
            body = resp.read() if method != "HEAD" else b""
            error = None
        except http.client.IncompleteRead as e:
            body, error = e.partial, e
        return Reply(resp.status, heads, body, error)
    finally:
        conn.close()


class FileSiteCase(unittest.TestCase):
    def setUp(self):
        self.site = FileSite().start()
        self.addCleanup(self.site.stop)
        self.data = self.site.content("data.bin")

    def url(self, path, origin="a"):
        return self.site.url(path, origin)


class BasicTest(FileSiteCase):
    def test_full_get_with_validators(self):
        r = ask(self.url("/f/data.bin"))
        self.assertEqual(r.status, 200)
        self.assertEqual(r.body, self.data)
        self.assertEqual(int(r.h("Content-Length")), len(self.data))
        self.assertEqual(r.h("Accept-Ranges"), "bytes")
        self.assertTrue(r.h("ETag").startswith('"'))
        self.assertTrue(email.utils.parsedate_to_datetime(r.h("Last-Modified")))
        self.assertEqual(r.h("Content-Type"), "application/octet-stream")

    def test_content_is_deterministic_and_sized(self):
        self.assertEqual(len(self.data), MIB)
        self.assertEqual(FileSite().content("data.bin"), self.data)
        self.site.add_file("big.bin", 20 * MIB)
        self.assertEqual(len(self.site.content("big.bin")), 20 * MIB)

    def test_head_gives_the_length_and_no_body(self):
        r = ask(self.url("/f/data.bin"), "HEAD")
        self.assertEqual((r.status, r.body), (200, b""))
        self.assertEqual(int(r.h("Content-Length")), len(self.data))

    def test_range_answers_206_with_content_range(self):
        r = ask(self.url("/f/data.bin"), headers={"Range": "bytes=100-199"})
        self.assertEqual(r.status, 206)
        self.assertEqual(r.body, self.data[100:200])
        self.assertEqual(r.h("Content-Range"), f"bytes 100-199/{len(self.data)}")
        tail = ask(self.url("/f/data.bin"), headers={"Range": "bytes=1048000-"})
        self.assertEqual(tail.body, self.data[1048000:])

    def test_a_range_past_the_end_is_416(self):
        r = ask(self.url("/f/data.bin"), headers={"Range": f"bytes={MIB}-"})
        self.assertEqual(r.status, 416)
        self.assertEqual(r.h("Content-Range"), f"bytes */{MIB}")

    def test_a_missing_file_is_404(self):
        self.assertEqual(ask(self.url("/f/nothing.bin")).status, 404)

    def test_every_request_is_logged(self):
        ask(self.url("/f/data.bin"), headers={"Range": "bytes=0-0", "Cookie": "s=1",
                                              "Accept-Encoding": "identity",
                                              "If-Range": '"x"'})
        ask(self.url("/f/data.bin", "b"), "HEAD", headers={"Referer": "p"})
        first, second = self.site.requests
        self.assertEqual((first.origin, first.method, first.path), ("a", "GET", "/f/data.bin"))
        self.assertEqual((first.status, first.byte_range), (200, "bytes=0-0"),
                         "If-Range did not match: the whole file")
        self.assertTrue(first.has_cookie)
        self.assertEqual((first.if_range, first.accept_encoding), ('"x"', "identity"))
        self.assertEqual((second.origin, second.method, second.has_referer),
                         ("b", "HEAD", True))


class RangeQuirksTest(FileSiteCase):
    def test_range_ignored_answers_200_with_everything(self):
        r = ask(self.url("/norange/data.bin"), headers={"Range": "bytes=10-19"})
        self.assertEqual(r.status, 200)
        self.assertEqual(r.body, self.data)
        self.assertIsNone(r.h("Accept-Ranges"))

    def test_head_refused(self):
        self.assertEqual(ask(self.url("/nohead/data.bin"), "HEAD").status, 405)
        self.assertEqual(ask(self.url("/nohead/data.bin")).status, 200)

    def test_head_with_a_wrong_length(self):
        r = ask(self.url("/badhead/data.bin"), "HEAD")
        self.assertNotEqual(int(r.h("Content-Length")), len(self.data))
        g = ask(self.url("/badhead/data.bin"), headers={"Range": "bytes=0-0"})
        self.assertEqual(g.h("Content-Range"), f"bytes 0-0/{len(self.data)}")

    def test_the_etag_changes_mid_download(self):
        url = self.url("/etagchange/data.bin")
        first = ask(url, headers={"Range": "bytes=0-99"})
        etag = first.h("ETag")
        second = ask(url, headers={"Range": "bytes=100-199", "If-Range": etag})
        self.assertNotEqual(second.h("ETag"), etag)
        self.assertEqual(second.status, 200, "If-Range with the old ETag: whole new file")
        self.assertNotEqual(second.body[:100], first.body)
        plain = ask(url, headers={"Range": "bytes=100-199"})
        self.assertEqual(plain.status, 206, "without If-Range: a range of the new file")

    def test_if_range_with_a_matching_etag_or_date_gives_the_range(self):
        url = self.url("/f/data.bin")
        head = ask(url, "HEAD")
        for validator in (head.h("ETag"), head.h("Last-Modified")):
            r = ask(url, headers={"Range": "bytes=5-9", "If-Range": validator})
            self.assertEqual((r.status, r.body), (206, self.data[5:10]))

    def test_weak_etag_only(self):
        r = ask(self.url("/weak/data.bin"), "HEAD")
        self.assertTrue(r.h("ETag").startswith('W/"'))
        self.assertIsNone(r.h("Last-Modified"))
        g = ask(self.url("/weak/data.bin"),
                headers={"Range": "bytes=0-9", "If-Range": r.h("ETag")})
        self.assertEqual(g.status, 200, "a weak ETag never satisfies If-Range")

    def test_no_length_is_sent_chunked(self):
        h = ask(self.url("/chunked/data.bin"), "HEAD")
        self.assertIsNone(h.h("Content-Length"))
        r = ask(self.url("/chunked/data.bin"), headers={"Range": "bytes=0-9"})
        self.assertEqual(r.status, 200)
        self.assertEqual(r.h("Transfer-Encoding"), "chunked")
        self.assertIsNone(r.h("Content-Length"))
        self.assertEqual(r.body, self.data)

    def test_gzip_unless_identity(self):
        url = self.url("/gzip/data.bin")
        coded = ask(url, headers={"Accept-Encoding": "gzip, deflate"})
        self.assertEqual(coded.h("Content-Encoding"), "gzip")
        self.assertEqual(gzip.decompress(coded.body), self.data)
        part = ask(url, headers={"Accept-Encoding": "gzip", "Range": "bytes=0-9"})
        self.assertEqual(part.status, 206)
        self.assertEqual(part.body, coded.body[:10], "the range counts coded bytes")
        plain = ask(url, headers={"Accept-Encoding": "identity", "Range": "bytes=0-9"})
        self.assertIsNone(plain.h("Content-Encoding"))
        self.assertEqual(plain.body, self.data[:10])


class NameTest(FileSiteCase):
    def cd(self, variant):
        return ask(self.url(f"/cd/{variant}"), "HEAD").h("Content-Disposition")

    def test_content_disposition_variants(self):
        self.assertEqual(self.cd("ext"), "attachment; filename*=UTF-8''%E2%82%AC%20rates.bin")
        self.assertEqual(self.cd("quoted"), 'attachment; filename="my report.pdf"')
        self.assertIn("../", self.cd("traversal"))
        self.assertGreater(len(self.cd("long")), 300)
        for ch in ':*?<>|':
            self.assertIn(ch, self.cd("reserved"))
        both = self.cd("both")
        self.assertIn("filename=", both)
        self.assertIn("filename*=", both)

    def test_raw_unicode_name_bytes(self):
        raw = ask(self.url("/cd/unicode"), "HEAD").h("Content-Disposition")
        # http.client decodes header bytes as latin-1: the UTF-8 bytes survive
        self.assertIn("vidéo", raw.encode("latin-1").decode("utf-8"))

    def test_the_body_is_the_file(self):
        self.assertEqual(ask(self.url("/cd/quoted")).body, self.data)


class RedirectTest(FileSiteCase):
    def test_redirect_to_the_second_host(self):
        r = ask(self.url("/redirect/data.bin"))
        self.assertEqual(r.status, 302)
        loc = r.h("Location")
        self.assertEqual(urlsplit(loc).hostname, "localhost")
        self.assertEqual(ask(loc).body, self.data)
        self.assertEqual([q.origin for q in self.site.requests], ["a", "b"])

    def test_redirect_to_a_non_http_scheme(self):
        r = ask(self.url("/redirect-scheme/data.bin"))
        self.assertEqual(r.status, 302)
        self.assertFalse(r.h("Location").startswith("http"))


class OneTimeTest(FileSiteCase):
    def test_the_first_get_works_then_gone(self):
        url = self.url("/once/data.bin")
        self.assertEqual(ask(url, "HEAD").status, 200, "HEAD does not use it up")
        self.assertEqual(ask(url, headers={"Range": "bytes=0-9"}).status, 206)
        self.assertEqual(ask(url).status, 410)
        self.site.reset_once()
        self.assertEqual(ask(url).status, 200)



class LoopbackTest(unittest.TestCase):
    """"localhost" is ::1 first on Windows, which retries a refused
    connection for about a second; every localhost fixture answers on ::1
    too (same port, loopback only), so a localhost request is not 1 s slower."""

    def _ipv6(self):
        import socket
        try:
            with socket.socket(socket.AF_INET6) as s:
                s.bind(("::1", 0))
        except OSError:
            self.skipTest("no IPv6 loopback here")     # then "localhost" is IPv4 only too

    def _answers(self, host, port):
        conn = http.client.HTTPConnection(host, port, timeout=5)
        try:
            conn.request("GET", "/nothing-here")
            return conn.getresponse().status
        finally:
            conn.close()

    def test_the_file_site_answers_on_ipv6_loopback(self):
        self._ipv6()
        site = FileSite().start()
        self.addCleanup(site.stop)
        self.assertTrue(self._answers("::1", site.port))
        self.assertTrue(self._answers("127.0.0.1", site.port))

    def test_the_shared_server_answers_on_both_loopbacks_and_stops(self):
        import http.server

        from fixtures.loopback import serve
        self._ipv6()
        servers = serve(http.server.BaseHTTPRequestHandler)
        self.addCleanup(servers.stop)       # stop() may run twice
        port = servers.port
        self.assertEqual(self._answers("127.0.0.1", port), 501)
        self.assertEqual(self._answers("::1", port), 501)
        servers.stop()
        with self.assertRaises(OSError):
            self._answers("::1", port)

class FailureTest(FileSiteCase):
    def test_slow_sends_in_paced_chunks(self):
        self.site.slow_delay = 0.05
        start = time.perf_counter()     # monotonic ticks every ~16 ms on Windows (0.141 seen)
        r = ask(self.url("/slow/data.bin"), headers={"Range": f"bytes=0-{4 * 65536 - 1}"})
        self.assertEqual(r.body, self.data[:4 * 65536])
        self.assertGreaterEqual(time.perf_counter() - start, 0.15)

    def test_connection_dropped_mid_range(self):
        r = ask(self.url("/drop/data.bin"), headers={"Range": "bytes=0-99999"})
        self.assertEqual(r.status, 206)
        self.assertIsNotNone(r.error, "the body must be cut short")
        self.assertEqual(r.body, self.data[:len(r.body)])
        self.assertLess(len(r.body), 100000)
        self.site.drops = 0
        whole = ask(self.url("/drop/data.bin"), headers={"Range": "bytes=0-99999"})
        self.assertIsNone(whole.error)
        self.assertEqual(len(whole.body), 100000)

    def test_busy_with_retry_after_seconds(self):
        self.site.busy = 2
        url = self.url("/busy/429/seconds/data.bin")
        r = ask(url)
        self.assertEqual((r.status, r.h("Retry-After")), (429, "1"))
        self.assertEqual(ask(url).status, 429)
        self.assertEqual(ask(url).status, 200)

    def test_busy_with_retry_after_date(self):
        self.site.busy = 1
        r = ask(self.url("/busy/503/date/data.bin"))
        self.assertEqual(r.status, 503)
        when = email.utils.parsedate_to_datetime(r.h("Retry-After"))
        self.assertGreater(when.timestamp(), time.time() - 1)

    def test_a_manifest_served_as_a_file(self):
        hls = ask(self.url("/fake/video.mp4"))
        self.assertEqual(hls.h("Content-Type"), "video/mp4")
        self.assertTrue(hls.body.startswith(b"#EXTM3U"))
        mpd = ask(self.url("/fake/movie.mp4"))
        self.assertTrue(mpd.body.startswith(b"<?xml"))
        self.assertIn(b"<MPD", mpd.body)


class ReviewFixesTest(FileSiteCase):
    """Small fixture points a file engine would trip on."""

    def test_busy_is_used_up_by_gets_only(self):
        url = self.url("/busy/429/seconds/data.bin")
        self.assertEqual(ask(url, "HEAD").status, 200)
        self.assertEqual(ask(url).status, 429)

    def test_a_bad_busy_code_is_404_not_a_crash(self):
        self.assertEqual(ask(self.url("/busy/abc/seconds/data.bin")).status, 404)

    def test_percent_encoded_names(self):
        self.site.add_file("my file.bin", 1000)
        r = ask(self.url("/f/my%20file.bin"))
        self.assertEqual((r.status, r.body), (200, self.site.content("my file.bin")))

    def test_an_inverted_range_is_ignored(self):
        # RFC 9110 14.2: an invalid range is ignored (the whole file), not 416
        r = ask(self.url("/f/data.bin"), headers={"Range": "bytes=20-10"})
        self.assertEqual((r.status, r.body), (200, self.data))

    def test_gzip_with_q0_is_a_refusal(self):
        r = ask(self.url("/gzip/data.bin"), headers={"Accept-Encoding": "gzip;q=0, identity"})
        self.assertIsNone(r.h("Content-Encoding"))
        self.assertEqual(r.body, self.data)


if __name__ == "__main__":
    unittest.main()
