"""Plan C: when a page
names no playlist, "Find video" asks yt-dlp, run as its own program with a
time limit. A fake yt-dlp program stands in for the real one (no network);
the reader, its command line, its parsing and its time limit are the real
code."""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.hls import page, page_reader  # noqa: E402

MASTER = "https://media.test/hls/master.m3u8?sig=SECRET123"
ANSWER = {
    "_type": "video", "title": "A test video", "duration": 744, "is_live": False,
    "formats": [
        {"format_id": "140", "protocol": "https", "url": "https://media.test/a.m4a?sig=X"},
        {"format_id": "96", "protocol": "m3u8_native", "url": "https://media.test/v/1080.m3u8",
         "manifest_url": MASTER},
        {"format_id": "95", "protocol": "m3u8_native", "url": "https://media.test/v/720.m3u8",
         "manifest_url": MASTER},
    ],
}

FAKE = r"""
import json, os, sys, time
open(os.environ["FAKE_ARGV"], "w").write(json.dumps(sys.argv[1:]))
open(os.environ["FAKE_ARGV"] + ".pid", "w").write(str(os.getpid()))
mode = os.environ.get("FAKE_MODE", "ok")
if mode == "sleep":
    time.sleep(30)
elif mode == "unknown":
    sys.stderr.write("ERROR: No suitable extractor found for URL " + sys.argv[-1] + "\n")
    sys.exit(1)
elif mode == "error":
    sys.stderr.write("WARNING: something first\n" + os.environ["FAKE_ERR"] + "\n")
    sys.exit(1)
elif mode == "nomodule":
    sys.stderr.write(sys.executable + ": No module named yt_dlp\n")
    sys.exit(1)
else:
    sys.stdout.write(os.environ["FAKE_ANSWER"])
"""


class PageReaderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        fake = Path(self.tmp.name) / "fake_ytdlp.py"
        fake.write_text(FAKE)
        self.argv_file = Path(self.tmp.name) / "argv.json"
        env = mock.patch.dict(os.environ, {"FAKE_ARGV": str(self.argv_file),
                                           "FAKE_ANSWER": json.dumps(ANSWER)})
        env.start()
        self.addCleanup(env.stop)
        cmd = mock.patch.object(page_reader, "command", return_value=[sys.executable, str(fake)])
        cmd.start()
        self.addCleanup(cmd.stop)

    def test_a_known_page_gives_its_hls_master_once_and_its_title(self):
        got = page_reader.read("https://site.test/watch?v=abc")
        self.assertEqual(got, {"title": "A test video", "streams": [MASTER]})
        argv = json.loads(self.argv_file.read_text())
        self.assertEqual(argv[-2:], ["--", "https://site.test/watch?v=abc"])
        # review: nothing read from the user's yt-dlp folders, no site script run
        for flag in ("--ignore-config", "--no-plugin-dirs", "--no-js-runtimes",
                     "--no-playlist", "--no-cache-dir", "-J"):
            self.assertIn(flag, argv)
        # only a reader made for that kind of page: the catch-all one is never used
        self.assertEqual(argv[argv.index("--use-extractors") + 1], "default,-generic")

    def test_a_page_ytdlp_does_not_know_gives_nothing(self):
        with mock.patch.dict(os.environ, {"FAKE_MODE": "unknown"}):
            self.assertIsNone(page_reader.read("https://other.test/page"))

    def test_a_reading_that_hangs_is_stopped_at_the_time_limit(self):
        with mock.patch.dict(os.environ, {"FAKE_MODE": "sleep"}):
            start = time.monotonic()
            got = page_reader.read("https://site.test/watch?v=abc", timeout=1.0)
        self.assertLess(time.monotonic() - start, 10)
        self.assertEqual(got, {"reason": page_reader.TOO_SLOW})
        pid = int(Path(str(self.argv_file) + ".pid").read_text())
        with self.assertRaises(OSError):       # review: the stopped reader is gone
            os.kill(pid, 0)

    def test_an_answer_without_a_playlist_says_so(self):
        # a hand test: a known page that fails is told, never silent
        plain = dict(ANSWER, formats=[ANSWER["formats"][0]])
        with mock.patch.dict(os.environ, {"FAKE_ANSWER": json.dumps(plain)}):
            self.assertEqual(page_reader.read("https://site.test/watch?v=abc"),
                             {"reason": page_reader.NO_PLAYLIST})

    def reason(self, mode, err=""):
        with mock.patch.dict(os.environ, {"FAKE_MODE": mode, "FAKE_ERR": err}):
            got = page_reader.read("https://site.test/watch?v=SECRETID&sig=SECRET123")
        return (got or {}).get("reason", "")

    def test_ytdlp_not_installed_is_told_with_the_next_step(self):
        said = self.reason("nomodule")
        self.assertEqual(said, page_reader.NOT_INSTALLED)
        self.assertIn("pip install", said)

    def test_each_site_answer_has_its_plain_reason(self):
        cases = {
            "ERROR: [vid] SECRETID: Sign in to confirm you're not a bot": page_reader.SIGN_IN,
            "ERROR: [vid] SECRETID: Private video. Sign in if you've been granted access":
                page_reader.UNAVAILABLE,
            "ERROR: [vid] SECRETID: Video unavailable": page_reader.UNAVAILABLE,
            "ERROR: [vid] SECRETID: Unable to download API page: HTTP Error 429: Too Many Requests":
                page_reader.TOO_MANY,
        }
        for err, want in cases.items():
            with self.subTest(err=err[:40]):
                self.assertEqual(self.reason("error", err), want)

    def test_any_other_error_gives_its_first_line_without_address_or_id(self):
        said = self.reason("error", "ERROR: [vid] SECRETID: Something odd at "
                                    "https://media.test/x?sig=SECRET123 happened\nERROR: second")
        self.assertTrue(said.startswith("The page reader could not read this page: "), said)
        self.assertIn("Something odd", said)
        for leak in ("SECRETID", "SECRET123", "[vid]", "second"):
            self.assertNotIn(leak, said)

    def test_no_site_address_or_tag_leaks_from_other_error_shapes(self):
        # review: a tag with no id, a pool host, a schemeless address
        shapes = [
            "ERROR: [vidsite] Unable to download webpage: HTTPSConnectionPool(host='site.test', "
            "port=443): Max retries exceeded with url: /a?x=SECRET123",
            "ERROR: [vidsite] SECRETID: Got www.site.test/watch?v=SECRETID back",
            "ERROR: [vidsite] Extracting URL: //site.test/watch?v=SECRETID",
        ]
        for err in shapes:
            with self.subTest(err=err[:50]):
                said = self.reason("error", err)
                self.assertTrue(said.startswith(page_reader.OTHER), said)
                for leak in ("vidsite", "site.test", "SECRET"):
                    self.assertNotIn(leak, said)

    def test_a_warning_never_labels_a_different_error(self):
        said = self.reason("error", "WARNING: HTTP Error 429: Too Many Requests, retrying\n"
                                    "ERROR: [vid] SECRETID: Something else broke")
        self.assertTrue(said.startswith(page_reader.OTHER), said)

    def test_the_install_hint_works_on_a_managed_system_python(self):
        # review: plain "pip install --user" is refused on Ubuntu and Debian
        self.assertIn("--break-system-packages", page_reader.NOT_INSTALLED)

    def test_the_reason_reaches_the_log_without_an_address(self):
        with self.assertLogs("haulbay", "INFO") as logs:
            self.reason("error", "ERROR: [vid] SECRETID: Video unavailable")
        text = "\n".join(logs.output)
        self.assertIn(page_reader.UNAVAILABLE, text)
        self.assertNotIn("SECRET", text)

    def test_no_address_reaches_the_log(self):
        with self.assertLogs("haulbay", "DEBUG") as logs:
            page_reader.read("https://site.test/watch?v=SECRETID")
            with mock.patch.dict(os.environ, {"FAKE_MODE": "unknown"}):
                page_reader.read("https://site.test/watch?v=SECRETID")
        text = "\n".join(logs.output)
        self.assertNotIn("SECRETID", text)
        self.assertNotIn("SECRET123", text)


class DoctorTest(unittest.TestCase):
    def test_the_doctor_names_the_page_readers_version(self):
        import types
        from app import doctor
        ver = types.ModuleType("yt_dlp.version")
        ver.__version__ = "2099.01.01"
        with mock.patch.dict(sys.modules, {"yt_dlp": types.ModuleType("yt_dlp"),
                                           "yt_dlp.version": ver}):
            check = doctor.check_page_reader()
        self.assertEqual((check.ok, check.warn, check.detail), (True, False, "yt-dlp 2099.01.01"))

    def test_without_ytdlp_the_doctor_warns_with_the_next_step(self):
        from app import doctor
        with mock.patch.dict(sys.modules, {"yt_dlp": None, "yt_dlp.version": None}):
            check = doctor.check_page_reader()
        self.assertTrue(check.warn)
        self.assertIn("pip install", check.detail)


    def test_a_broken_ytdlp_never_stops_the_doctor(self):
        from app import doctor
        with mock.patch("importlib.import_module", side_effect=RuntimeError("half installed")):
            check = doctor.check_page_reader()
        self.assertTrue(check.warn)
        self.assertIn("could not be loaded", check.detail)


class CommandTest(unittest.TestCase):
    def test_from_source_it_is_the_python_module(self):
        with mock.patch("app.platform.spawn.frozen", return_value=False):
            self.assertEqual(page_reader.command(), [sys.executable, "-m", "yt_dlp"])

    def test_frozen_it_is_haulbay_itself_with_a_flag(self):
        with mock.patch("app.platform.spawn.frozen", return_value=True):
            cmd = page_reader.command()
        self.assertEqual(cmd[1:], ["--yt-dlp"])
        self.assertTrue(Path(cmd[0]).name.startswith("haulbay"))

    def test_the_frozen_entry_hands_the_flag_to_ytdlp(self):
        with tempfile.TemporaryDirectory() as tmp:
            pkg = Path(tmp) / "yt_dlp"
            pkg.mkdir()
            (pkg / "__init__.py").write_text(
                "import sys\ndef main(argv=None):\n    print('YTDLP', argv)\n    sys.exit(0)\n")
            root = Path(__file__).resolve().parent.parent
            out = subprocess.run(
                [sys.executable, str(root / "packaging" / "launch_app.py"), "--yt-dlp", "-J", "x"],
                env=dict(os.environ, PYTHONPATH=os.pathsep.join([tmp, str(root)])),
                capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("YTDLP ['-J', 'x']", out.stdout)


class FindVideoTest(unittest.TestCase):
    """page.find_streams asks the reader only when the page names no playlist."""

    class Page:
        def __init__(self, body):
            self.body, self.encoding = body, "utf-8"

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def iter_content(self, size):
            yield self.body

    def test_a_page_without_a_playlist_link_takes_the_readers_streams(self):
        with mock.patch("requests.get", return_value=self.Page(b"<title>Page</title>")), \
                mock.patch.object(page_reader, "read",
                                  return_value={"title": "A test video", "streams": [MASTER]}) as rd:
            got = page.find_streams("https://site.test/watch?v=abc")
        # Windows test 6: the reader gets what is left of the one limit
        rd.assert_called_once()
        self.assertEqual(rd.call_args.args, ("https://site.test/watch?v=abc",))
        self.assertLessEqual(rd.call_args.kwargs["timeout"], page_reader.TIMEOUT)
        self.assertEqual((got["streams"], got["title"], got["error"]),
                         ([MASTER], "A test video", ""))

    def test_a_page_with_a_playlist_link_never_asks_the_reader(self):
        body = b"<title>Show</title> https://cdn.test/v/master.m3u8 "
        with mock.patch("requests.get", return_value=self.Page(body)), \
                mock.patch.object(page_reader, "read") as rd:
            got = page.find_streams("https://page.test/watch")
        rd.assert_not_called()
        self.assertEqual(got["streams"], ["https://cdn.test/v/master.m3u8"])

    def test_an_empty_title_from_the_reader_keeps_the_scrubbed_one(self):
        # review: never the raw address (a token) as the title
        with mock.patch("requests.get", return_value=self.Page(b"<p>no title</p>")), \
                mock.patch.object(page_reader, "read", return_value={"title": "", "streams": [MASTER]}):
            got = page.find_streams("https://site.test/watch?v=abc&token=SECRET123")
        self.assertTrue(got["title"])
        self.assertNotIn("SECRET123", got["title"])

    def test_a_known_page_that_fails_shows_the_readers_reason(self):
        with mock.patch("requests.get", return_value=self.Page(b"<title>Page</title>")), \
                mock.patch.object(page_reader, "read", return_value={"reason": "Plain why."}):
            got = page.find_streams("https://site.test/watch?v=abc")
        self.assertEqual((got["streams"], got["error"]), ([], "Plain why."))

    def test_a_page_that_cannot_be_opened_still_asks_the_reader(self):
        with mock.patch("requests.get", side_effect=OSError("refused")), \
                mock.patch.object(page_reader, "read",
                                  return_value={"title": "T", "streams": [MASTER]}):
            got = page.find_streams("https://site.test/watch?v=abc")
        self.assertEqual((got["streams"], got["error"]), ([MASTER], ""))

    # which title the page read used and why, in
    # fixed words and numbers only (never the title or the address)
    def facts(self, body, reader=None, status=None, fail=False):
        resp = self.Page(body)
        if status is not None:
            resp.status_code = status
        get = (mock.patch("requests.get", side_effect=OSError("refused")) if fail
               else mock.patch("requests.get", return_value=resp))
        with get, mock.patch.object(page_reader, "read", return_value=reader) as rd:
            got = page.find_streams("https://site.test/watch?v=abc&token=SECRET123")
        for secret in ("site.test", "SECRET123", "Secret Show", "A test video"):
            self.assertNotIn(secret, got["diag"])
        from app.support.report import scrub_report
        line = "diag request 0123456789ab: page read " + got["diag"]
        self.assertEqual(scrub_report(line, home="/home" + "/fakeuser", user="fakeuser",
                                      computer="fakebox"), line)
        return got["diag"], rd

    def test_the_pages_own_title_and_its_status(self):
        diag, rd = self.facts(b"<title>Secret Show</title> https://cdn.test/v/master.m3u8",
                              status=403)
        rd.assert_not_called()
        self.assertEqual(diag, "fetch status=403 html_title=words len=11 "
                               "reader_title=not-run used=html")

    def test_the_readers_title_wins(self):
        diag, _rd = self.facts(b"<title>Secret Show</title>",
                               reader={"title": "A test video", "streams": [MASTER]})
        self.assertEqual(diag, "fetch status=none html_title=words len=11 "
                               "reader_title=words used=reader")

    def test_no_title_anywhere_names_it_after_the_address(self):
        diag, _rd = self.facts(b"<p>no title</p>", reader={"title": "", "streams": [MASTER]})
        self.assertEqual(diag, "fetch status=none html_title=empty len=0 "
                               "reader_title=empty used=address")

    def test_a_page_that_could_not_be_fetched(self):
        diag, _rd = self.facts(b"", reader={"title": "A test video", "streams": [MASTER]},
                               fail=True)
        self.assertEqual(diag, "fetch status=failed html_title=empty len=0 "
                               "reader_title=words used=reader")

    def test_a_reader_without_an_answer_is_not_an_empty_title(self):
        # review: "no answer" (unknown page, error) differs from an empty title
        for answer in (None, {"reason": "Plain why."}):
            with self.subTest(answer=answer):
                diag, _rd = self.facts(b"<title>Secret Show</title>", reader=answer)
                self.assertEqual(diag, "fetch status=none html_title=words len=11 "
                                       "reader_title=no-answer used=html")

    def test_no_time_left_means_the_reader_did_not_run(self):
        now, slow = self._clocked(page_reader.TIMEOUT + 1)
        with mock.patch("requests.get", return_value=slow), \
                mock.patch.object(page.time, "monotonic", side_effect=lambda: now[0]), \
                mock.patch.object(page_reader, "read") as rd:
            got = page.find_streams("https://site.test/watch?v=abc")
        rd.assert_not_called()
        self.assertEqual(got["diag"], "fetch status=none html_title=words len=4 "
                                      "reader_title=not-run used=html")

    def _clocked(self, fetch_seconds):
        # a page whose fetch takes fetch_seconds on a fake clock
        now = [1000.0]

        class Slow(self.Page):
            def iter_content(self_, size):
                now[0] += fetch_seconds
                yield self_.body
        return now, Slow(b"<title>Page</title>")

    def test_the_fetch_and_the_reader_share_one_limit(self):
        # Windows test 6: the page fetch and the reader took about 75 s together
        now, slow = self._clocked(30)
        with mock.patch("requests.get", return_value=slow), \
                mock.patch.object(page.time, "monotonic", side_effect=lambda: now[0]), \
                mock.patch.object(page_reader, "read", return_value={"reason": "x"}) as rd:
            page.find_streams("https://site.test/watch?v=abc")
        self.assertAlmostEqual(rd.call_args.kwargs["timeout"], page_reader.TIMEOUT - 30)

    def test_a_fetch_that_used_the_whole_limit_is_too_slow_at_once(self):
        now, slow = self._clocked(page_reader.TIMEOUT + 5)
        with mock.patch("requests.get", return_value=slow), \
                mock.patch.object(page.time, "monotonic", side_effect=lambda: now[0]), \
                mock.patch.object(page_reader, "read") as rd:
            got = page.find_streams("https://site.test/watch?v=abc")
        rd.assert_not_called()
        self.assertEqual((got["streams"], got["error"]), ([], page_reader.TOO_SLOW))


if __name__ == "__main__":
    unittest.main()
