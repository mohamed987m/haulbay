"""Sending a report against a localhost server
only: the bytes sent are the preview's, every failure is one plain
sentence, no redirect is followed and no cookie is ever sent."""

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

import requests

from app import __version__
from app.support import upload


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length)
        self.server.seen.append((self.path, dict(self.headers), body))
        if self.path == "/slow":
            time.sleep(1.5)
        replies = {
            "/ok": (200, {"id": "r_Abc-123"}),
            "/too-big": (413, None),
            "/sender": (429, {"limit": "sender"}),
            "/day": (429, {"limit": "day"}),
            "/bare429": (429, None),
            "/error": (500, None),
            "/busy": (503, None),
            "/bad-id": (200, {"id": "<script>x</script>"}),
            "/not-json": (200, None),
            "/slow": (200, {"id": "late"}),
            "/created": (201, {"id": "made"}),
            "/long-id": (200, {"id": "a" * 65}),
            "/list": (200, ["a"]),
        }
        raw = {"/huge": b'{"id": "x", "pad": "' + b"y" * (5 * 1024 * 1024) + b'"}',
               "/nested": b"[" * 100_000}
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/ok")
            self.send_header("Set-Cookie", "trap=1")
            self.end_headers()
            return
        status, payload = replies.get(self.path, (200 if self.path in raw else 404, None))
        data = (raw[self.path] if self.path in raw else
                json.dumps(payload).encode() if payload is not None else b"plain words")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass    # the client stopped reading (the size cap)


class UploadTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # a proxy in the environment must not catch the localhost requests
        cls.env = mock.patch.dict(os.environ, {"NO_PROXY": "127.0.0.1,localhost",
                                               "no_proxy": "127.0.0.1,localhost"})
        cls.env.start()
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY",
                     "http_proxy", "https_proxy", "all_proxy"):
            os.environ.pop(name, None)
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        cls.server.seen = []
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.env.stop()

    def setUp(self):
        self.server.seen.clear()

    def send(self, path, text="Haulbay report v1\nKind: help\n", **kw):
        return upload.send(text, url=self.base + path, **kw)

    def test_success_returns_the_id_and_sends_the_exact_bytes(self):
        text = "Haulbay report v1\nKind: problem\nnoté ✓\n"
        result = self.send("/ok", text)
        self.assertTrue(result.ok)
        self.assertEqual(result.id, "r_Abc-123")
        path, headers, body = self.server.seen[-1]
        self.assertEqual(body, text.encode("utf-8"))
        self.assertEqual(headers["Content-Type"], "text/plain; charset=utf-8")
        self.assertEqual(headers["User-Agent"], f"Haulbay/{__version__}")

    def test_no_cookie_is_ever_sent(self):
        self.send("/redirect")
        self.send("/ok")
        for _path, headers, _body in self.server.seen:
            self.assertNotIn("Cookie", headers)
            self.assertNotIn("Authorization", headers)

    def test_a_redirect_is_not_followed(self):
        result = self.send("/redirect")
        self.assertFalse(result.ok)
        self.assertEqual([p for p, _h, _b in self.server.seen], ["/redirect"])
        self.assertEqual(result.message, upload.SERVER_ERROR)

    def test_plain_messages(self):
        cases = {
            "/too-big": upload.TOO_LARGE,
            "/sender": upload.SENDER_LIMIT,
            "/day": upload.DAY_LIMIT,
            "/bare429": upload.DAY_LIMIT,
            "/error": upload.SERVER_ERROR,
            "/busy": upload.SERVER_ERROR,
            "/bad-id": upload.SERVER_ERROR,
            "/not-json": upload.SERVER_ERROR,
            "/long-id": upload.SERVER_ERROR,
            "/list": upload.SERVER_ERROR,
            "/huge": upload.SERVER_ERROR,
            "/nested": upload.SERVER_ERROR,
        }
        for path, message in cases.items():
            with self.subTest(path=path):
                result = self.send(path)
                self.assertFalse(result.ok)
                self.assertEqual(result.id, "")
                self.assertEqual(result.message, message)

    def test_201_is_success(self):
        self.assertEqual(self.send("/created").id, "made")

    def test_a_netrc_login_is_never_attached(self):
        with tempfile.TemporaryDirectory() as home:
            netrc = os.path.join(home, ".netrc")
            with open(netrc, "w") as f:
                f.write("default login someone password hunter2\n")
            os.chmod(netrc, 0o600)
            with mock.patch.dict(os.environ, {"HOME": home, "NETRC": netrc}):
                self.assertTrue(self.send("/ok").ok)
        self.assertNotIn("Authorization", self.server.seen[-1][1])

    def test_a_character_that_cannot_be_encoded_is_replaced(self):
        result = self.send("/ok", "Haulbay report v1\nname x\udc80\n")
        self.assertTrue(result.ok)
        self.assertEqual(self.server.seen[-1][2], b"Haulbay report v1\nname x?\n")

    def test_a_connect_timeout_means_no_connection(self):
        with mock.patch("requests.post", side_effect=requests.exceptions.ConnectTimeout()):
            self.assertEqual(self.send("/ok").message, upload.NO_CONNECTION)

    def test_timeout(self):
        result = self.send("/slow", timeout=0.3)
        self.assertFalse(result.ok)
        self.assertEqual(result.message, upload.SERVER_ERROR)

    def test_refused_connection(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        result = upload.send("Haulbay report v1\n", url=f"http://127.0.0.1:{port}/report")
        self.assertFalse(result.ok)
        self.assertEqual(result.message, upload.NO_CONNECTION)

    def test_the_shipped_address_is_the_owners_receiver(self):
        # set once, never renamed: every shipped copy sends here
        self.assertEqual(upload.REPORT_URL, "https://report.haulbay-reports.workers.dev/report")

    @mock.patch.object(upload, "REPORT_URL", "")
    def test_empty_report_url_sends_nothing(self):
        for result in (upload.send("Haulbay report v1\n"),
                       upload.send("Haulbay report v1\n", url="")):
            self.assertFalse(result.ok)
            self.assertEqual(result.message, upload.NOT_SET_UP)
        self.assertEqual(self.server.seen, [])

    def test_plain_http_to_another_host_is_refused(self):
        for url in ("http://reports.example.com/report", "ftp://127.0.0.1/report",
                    "report.example.com", "http://127.0.0.1.example.com/",
                    "http://localhost@example.com/", "http://127.0.0.1:80@example.com/",
                    "https://someone:secret@example.com/"):
            with self.subTest(url=url):
                result = upload.send("Haulbay report v1\n", url=url)
                self.assertFalse(result.ok)
                self.assertEqual(result.message, upload.NOT_SET_UP)

    def test_every_message_says_what_to_do(self):
        for message in (upload.NO_CONNECTION, upload.TOO_LARGE, upload.SENDER_LIMIT,
                        upload.DAY_LIMIT, upload.SERVER_ERROR, upload.NOT_SET_UP):
            self.assertIn("save", message.lower())
        self.assertIn("6 reports", upload.SENDER_LIMIT)


if __name__ == "__main__":
    unittest.main()
