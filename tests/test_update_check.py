"""The update check against a localhost release
stand-in only: the version picked from the list, every answer one plain
sentence, the size cap, the redirect rule, the headers, no login sent."""

from __future__ import annotations

import json
import os
import socket
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from app import __version__
from app.support import updates


def _release(tag, draft=False, pre=False, body="Notes", assets=None, **extra):
    data = {"tag_name": tag, "draft": draft, "prerelease": pre, "body": body,
            "assets": assets if assets is not None else [
                {"name": f"haulbay_{tag[1:]}-1_amd64.deb", "size": 10,
                 "digest": "sha256:" + "a" * 64}]}
    data.update(extra)
    return data


ROUTES = {
    "newer": (200, [_release("v0.8.1"), _release("v9.0.0", html_url="https://elsewhere.example/x",
                                                 name="Click https://elsewhere.example/y")]),
    "same": (200, [_release("v" + __version__)]),
    "older": (200, [_release("v0.0.1")]),
    "minor": (200, [_release("v0.9.9"), _release("v0.10.0")]),
    "junk": (200, [_release("v99.0.0", draft=True), _release("v98.0.0", pre=True),
                   _release("addon-v97.0.0"), _release("latest"), _release("v1.2"),
                   _release("v1.2.3-rc1"), _release("v01.2.3"), _release("v1.\u0662.3"),
                   _release("v" + "9" * 500)]),
    "junk-and-good": (200, [_release("v99.0.0", draft=True), _release("v1.2.3-rc1"),
                            _release("v9.1.0")]),
    "empty": (200, []),
    "not-list": (200, {"message": "hi"}),
    "wrong-type": (200, [{"tag_name": 5, "draft": False, "prerelease": False}]),
    "wrong-assets": (200, [_release("v9.0.0", assets="nope")]),
    "rate403": (403, {"message": "API rate limit exceeded"}),
    "rate429": (429, None),
    "s400": (400, None), "s401": (401, None), "s410": (410, None),
    "s451": (451, None), "s500": (500, None), "s404": (404, None),
}


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.seen.append((self.path, dict(self.headers)))
        parts = self.path.split("?")[0].split("/")     # /repos/t/<name>/releases
        name = parts[3] if len(parts) > 3 else ""
        if name == "slow":
            time.sleep(2)
        if name == "redirect":
            return self._redirect("/repos/t/newer/releases?per_page=10")
        if name == "redirect-away":
            return self._redirect(f"http://localhost:{self.server.other_port}/repos/t/newer/releases")
        if name.startswith("loop"):
            n = int(name[4:] or 0)
            return self._redirect(f"/repos/t/loop{n + 1}/releases")
        if name == "not-json":
            return self._send(200, b"<html>hi</html>")
        if name == "huge":
            return self._send(200, b'[{"pad": "' + b"y" * (3 * 1024 * 1024) + b'"}]')
        if name == "rate-header":
            return self._send(403, b"{}", {"x-ratelimit-remaining": "0"})
        if name == "rate429-header":
            return self._send(429, b"{}", {"x-ratelimit-remaining": "0"})
        if name == "redirect-port":
            return self._redirect(f"http://127.0.0.1:{self.server.other_port}/repos/t/newer/releases")
        if name == "redirect-scheme":
            return self._redirect(f"https://127.0.0.1:{self.server.server_address[1]}/repos/t/newer/releases")
        if name in ("cut", "stall", "trickle"):
            self.send_response(200)
            self.send_header("Content-Length", "1000")
            self.end_headers()
            self.wfile.write(b"[{")
            self.wfile.flush()
            if name == "stall":
                time.sleep(2)
            for _ in range(30 if name == "trickle" else 0):
                time.sleep(0.2)
                self.wfile.write(b" ")
                self.wfile.flush()
            return      # the connection closes short of 1000 bytes
        if name == "gzip":
            return self._send(200, b"\x1f\x8b\x08\x00garbage", {"Content-Encoding": "gzip"})
        status, payload = ROUTES.get(name, (404, None))
        self._send(status, json.dumps(payload).encode() if payload is not None else b"")

    def _redirect(self, where):
        self.send_response(302)
        self.send_header("Location", where)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _send(self, status, data, headers=None):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass    # the client stopped reading (the size cap)


class _Other(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.seen.append(self.path)
        self.send_response(200)
        self.end_headers()


def _serve(handler):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.seen = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class UpdateCheckTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = mock.patch.dict(os.environ, {"NO_PROXY": "127.0.0.1,localhost",
                                               "no_proxy": "127.0.0.1,localhost"})
        cls.env.start()
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                     "http_proxy", "https_proxy", "all_proxy"):
            os.environ.pop(name, None)
        cls.server = _serve(_Handler)
        cls.other = _serve(_Other)
        cls.server.other_port = cls.other.server_address[1]
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        for server in (cls.server, cls.other):
            server.shutdown()
            server.server_close()
        cls.env.stop()

    def check(self, name, current="0.8.1", **kw):
        kw.setdefault("timeout", (2, 1))
        return updates.check(current, repo=f"t/{name}", base=self.base, **kw)

    # 1-3
    def test_a_newer_release_is_found(self):
        result = self.check("newer")
        self.assertEqual(result.outcome, updates.NEWER)
        self.assertEqual(result.version, "9.0.0")
        self.assertEqual(result.message, "Haulbay 9.0.0 is available (you have 0.8.1).")
        self.assertEqual(result.notes, "Notes")
        self.assertEqual(result.assets["haulbay_9.0.0-1_amd64.deb"], (10, "sha256:" + "a" * 64))

    def test_same_or_older_is_the_newest(self):
        for name in ("same", "older"):
            result = self.check(name, current=__version__)
            self.assertEqual(result.outcome, updates.NEWEST, name)
            self.assertEqual(result.message, f"You have the newest version ({__version__}).")

    def test_versions_compare_as_numbers(self):
        result = self.check("minor", current="0.9.9")
        self.assertEqual((result.outcome, result.version), (updates.NEWER, "0.10.0"))

    # 4
    def test_drafts_prereleases_addon_and_junk_tags_are_skipped(self):
        result = self.check("junk")
        self.assertEqual(result.outcome, updates.UNREADABLE)
        self.assertEqual(result.message, "Could not read the newest version. Open the "
                                         "download page to see it.")
        self.assertEqual(self.check("junk-and-good").version, "9.1.0")

    def test_parse_version_is_strict(self):
        self.assertEqual(updates.parse_version("v0.10.0"), (0, 10, 0))
        for bad in ("0.1.0", "v01.2.3", "v1.2", "v1.2.3-rc1", "v1.\u0662.3", "v1.2.3\n",
                    "V1.2.3", "v" + "9" * 500 + ".0.0", 5, None):
            self.assertIsNone(updates.parse_version(bad), bad)

    # 5-6
    def test_a_bad_reply_did_not_answer_properly(self):
        for name in ("not-json", "not-list", "wrong-type", "wrong-assets", "huge"):
            result = self.check(name)
            self.assertEqual(result.outcome, updates.BAD_ANSWER, name)
            self.assertIn("did not answer properly", result.message)

    def test_the_reply_is_read_only_up_to_the_cap(self):
        with mock.patch.object(updates, "MAX_REPLY_BYTES", 100):
            self.assertEqual(self.check("newer").outcome, updates.BAD_ANSWER)
        read = []
        real_get = updates.requests.get

        def counting_get(*args, **kwargs):
            response = real_get(*args, **kwargs)
            for name in ("read", "read1"):
                real = getattr(response.raw, name)
                setattr(response.raw, name,
                        lambda n, real=real, **kw: read.append(real(n, **kw)) or read[-1])
            return response

        with mock.patch.object(updates.requests, "get", counting_get):
            self.assertEqual(self.check("huge", timeout=(2, 5)).outcome, updates.BAD_ANSWER)
        self.assertLessEqual(sum(map(len, read)), updates.MAX_REPLY_BYTES + 64 * 1024)

    def test_a_reply_cut_stalled_or_garbled_after_its_headers_never_raises(self):
        for name in ("cut", "stall", "gzip"):
            result = self.check(name, timeout=(2, 0.5))
            self.assertEqual(result.outcome, updates.BAD_ANSWER, name)

    def test_a_trickling_server_is_given_up_within_the_whole_limit(self):
        start = time.monotonic()
        result = self.check("trickle", timeout=(2, 1), deadline=1.5)
        self.assertEqual(result.outcome, updates.BAD_ANSWER)
        self.assertLess(time.monotonic() - start, 3)

    # 7-9
    def test_no_release_yet(self):
        for name in ("s404", "empty"):
            result = self.check(name)
            self.assertEqual(result.outcome, updates.NO_RELEASE, name)
            self.assertEqual(result.message, "No published release was found yet. Try again later.")

    def test_rate_limited_is_too_many_checks(self):
        for name in ("rate403", "rate429", "rate-header", "rate429-header"):
            result = self.check(name)
            self.assertEqual(result.outcome, updates.TOO_MANY, name)
            self.assertIn("too many checks", result.message)

    def test_other_statuses_did_not_answer_properly(self):
        for name in ("s400", "s401", "s410", "s451", "s500"):
            self.assertEqual(self.check(name).outcome, updates.BAD_ANSWER, name)

    # 10
    def test_redirects_inside_the_api_host_only_and_at_most_two(self):
        self.assertEqual(self.check("redirect").version, "9.0.0")
        before = len(self.other.seen)
        self.assertEqual(self.check("redirect-away").outcome, updates.BAD_ANSWER)
        self.assertEqual(len(self.other.seen), before, "the other host got a request")
        for name in ("redirect-port", "redirect-scheme"):
            self.assertEqual(self.check(name).outcome, updates.BAD_ANSWER, name)
        self.assertEqual(len(self.other.seen), before, "the other port got a request")
        self.assertEqual(self.check("loop").outcome, updates.BAD_ANSWER)
        seen = [p for p, _ in self.server.seen]
        self.assertIn("/repos/t/loop2/releases", seen)
        self.assertNotIn("/repos/t/loop3/releases", seen)

    # 11
    def test_closed_port_is_no_connection(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        result = updates.check("0.8.1", repo="t/x", base=f"http://127.0.0.1:{port}")
        self.assertEqual(result.outcome, updates.NO_CONNECTION)
        self.assertEqual(result.message, "Could not check for updates: no connection. Check "
                                         "your internet connection and try again later.")

    def test_a_slow_server_gives_up_within_the_limit(self):
        start = time.monotonic()
        result = self.check("slow", timeout=(2, 0.5))
        self.assertEqual(result.outcome, updates.BAD_ANSWER)
        self.assertLess(time.monotonic() - start, 2)

    # 12
    def test_headers_sent_and_no_login_even_with_a_netrc(self):
        with tempfile.TemporaryDirectory() as home:
            with open(os.path.join(home, ".netrc"), "w") as f:
                f.write("machine 127.0.0.1 login trap password secret\n")
            os.chmod(os.path.join(home, ".netrc"), 0o600)
            with mock.patch.dict(os.environ, {"HOME": home, "NETRC": os.path.join(home, ".netrc")}):
                self.check("newer")
        path, headers = self.server.seen[-1]
        self.assertEqual(path, "/repos/t/newer/releases?per_page=10")
        self.assertEqual(headers["User-Agent"], f"Haulbay/{__version__}")
        self.assertEqual(headers["Accept"], "application/vnd.github+json")
        self.assertEqual(headers["X-GitHub-Api-Version"], "2022-11-28")
        self.assertNotIn("Authorization", headers)
        self.assertNotIn("Cookie", headers)

    # 13-14
    def test_empty_repo_is_not_set_up_and_sends_nothing(self):
        before = len(self.server.seen)
        with mock.patch.object(updates, "RELEASES_REPO", ""):
            result = updates.check("0.8.1", base=self.base)
        self.assertEqual(result.outcome, updates.NOT_SET_UP)
        self.assertEqual(result.message, "Checking for updates is not set up in this copy of Haulbay.")
        self.assertEqual(len(self.server.seen), before)

    def test_the_release_address_is_one_owner_and_one_repository(self):
        # set once; the API and page addresses are built from it alone
        self.assertRegex(updates.RELEASES_REPO, r"\A[A-Za-z0-9-]+/[A-Za-z0-9._-]+\Z")

    def test_plain_http_to_another_host_is_refused_before_any_request(self):
        with mock.patch("requests.get") as get:
            result = updates.check("0.8.1", repo="t/x", base="http://example.invalid")
        get.assert_not_called()
        self.assertEqual(result.outcome, updates.NOT_SET_UP)

    def test_addresses_are_built_from_the_repo_only(self):
        self.assertEqual(updates.page_url("o/r"), "https://github.com/o/r/releases/latest")
        self.assertEqual(updates.page_url(""), "")
        self.assertEqual(updates.file_url("o/r", "1.2.3", "a.deb"),
                         "https://github.com/o/r/releases/download/v1.2.3/a.deb")

    # 15-16
    def test_the_log_line_holds_versions_and_the_outcome_only(self):
        with self.assertLogs("haulbay", "INFO") as logs:
            self.check("newer", why="button")
            self.check("s500", why="weekly")
        self.assertEqual(logs.output[0], "INFO:haulbay:update check (button): newer 9.0.0 (have 0.8.1)")
        self.assertEqual(logs.output[1], "INFO:haulbay:update check (weekly): failed (bad answer)")
        self.assertNotIn("127.0.0.1", "".join(logs.output))

    def test_html_url_and_name_from_the_reply_never_reach_the_result(self):
        result = self.check("newer")
        self.assertNotIn("elsewhere", repr(result))


class NotesTest(unittest.TestCase):
    """3.7: plain text, cleaned, size-limited."""

    def test_control_direction_and_zero_width_characters_are_removed(self):
        raw = ("a\x00b\x07c\r\nd\te\u202ef\u200bg\u2066h\ufeffi\x1b[31mj\x7f"
               "k\u2060l\u061cm\U000e0041n")
        self.assertEqual(updates.clean_notes(raw), "abc\nd\tefghi[31mjklmn")

    def test_long_notes_are_cut_with_a_note(self):
        text = updates.clean_notes("x" * 25_000)
        self.assertTrue(text.startswith("x" * 20_000))
        self.assertEqual(text[20_000:], "\n… (the rest is on the download page)")

    def test_not_text_is_empty(self):
        self.assertEqual(updates.clean_notes(None), "")
        self.assertEqual(updates.clean_notes(5), "")


if __name__ == "__main__":
    unittest.main()
