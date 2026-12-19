"""strip_query only removed the ?query part. A signed URL like
/videoplayback/sig/<signature>/lsig/<...>/ip/<the user's own address>/... keeps
its secrets in the PATH, so they reached the console and app.log - and the
history database stored them, too.

scrub_url() keeps scheme + host + the last two stable path segments (volatile
pairs dropped) and masks any IPv4/IPv6 address, in the log handlers, in the
history fields and in any job note/error the UI shows.
"""

import logging
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import logging_setup
from app.store.history import History
from app.privacy.scrub import mask_ips, scrub_message, scrub_url

# every value here is a FAKE one for the test
SECRETS = {
    "sig": "SECRETSIG",
    "lsig": "SECRETLSIG",
    "ip": "2001:db8::dead:beef",
}
SECRET_URL = (
    "https://cdn.example.test/videoplayback/sig/SECRETSIG/lsig/SECRETLSIG/"
    "ip/2001:db8::dead:beef/expire/1770000000/ei=SECRETEI/mime/video/mp4"
)
SECRET_ATTEMPTS = f"tried 3 times for {SECRET_URL} and gave up"


class ScrubUrlTest(unittest.TestCase):
    def test_path_signature_never_survives(self):
        safe = scrub_url(SECRET_URL)
        for value in SECRETS.values():
            self.assertNotIn(value, safe)
        self.assertNotIn("SECRETEI", safe)
        self.assertIn("cdn.example.test", safe)
        self.assertIn("mp4", safe)

    def test_ip_is_masked_anywhere_in_a_message(self):
        self.assertEqual(mask_ips("client 2001:db8::dead:beef called"),
                         "client <ip> called")
        self.assertEqual(mask_ips("from 203.0.113.9"), "from <ip>")
        # a clock time is NOT an address
        self.assertEqual(mask_ips("00:00:05 - 00:00:10"), "00:00:05 - 00:00:10")

    def test_a_message_mixes_urls_and_addresses(self):
        safe = scrub_message(f"{SECRET_ATTEMPTS}; peer 2001:db8::dead:beef")
        for value in SECRETS.values():
            self.assertNotIn(value, safe)

    def test_the_rendition_key_survives_scrubbing_semantics(self):
        from app.hls import keys

        a = keys.stable_url_key(SECRET_URL)
        b = keys.stable_url_key(SECRET_URL.replace("SECRETSIG", "OTHERSIG")
                               .replace("2001:db8::dead:beef", "2001:db8::1"))
        self.assertEqual(a, b, "the stable key must ignore rotating values")


class LogFileAndConsoleScrubTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="sg-scrub-")
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))
        self.state = os.path.join(self.root, "state")
        os.makedirs(self.state)
        self.log_path = os.path.join(self.state, "haulbay.log")

    def test_console_and_file_never_show_the_secret(self):
        root = Path(__file__).resolve().parent.parent
        prog = f"""
import sys
sys.path.insert(0, {str(root)!r})
import logging
from app import logging_setup
logging_setup.setup_file_logging({self.state!r}, console=True)
log = logging_setup.logging.getLogger("haulbay")
log.setLevel(logging.INFO)
log.error({SECRET_ATTEMPTS!r})
"""
        env = dict(os.environ)
        env["PYTHONPATH"] = str(root)
        p = subprocess.run([sys.executable, "-c", prog], capture_output=True,
                           text=True, timeout=120, env=env, cwd=str(root))
        self.assertEqual(p.returncode, 0, p.stderr[-1500:])
        console = p.stdout + p.stderr
        self.assertNotIn("SECRETSIG", console)
        self.assertNotIn("SECRETLSIG", console)
        self.assertNotIn("2001:db8", console)
        self.assertNotIn("SECRETEI", console)
        with open(self.log_path) as f:
            text = f.read()
        for value in SECRETS.values():
            self.assertNotIn(value, text, "the log file kept a secret")
        self.assertNotIn("SECRETEI", text)
        self.assertIn("cdn.example.test", text, "the readable part is gone")

    def test_history_fields_are_scrubbed(self):
        logging_setup.reset_file_logging()
        path = os.path.join(self.root, "history.db")
        history = History(path)
        history.insert(7, dict(
            title="Signed page", page_url=SECRET_URL, stream_url=SECRET_URL,
            quality="720p", mode="full", start=None, end=None, exact=False,
            state="done", path="", size=1, tmp_dir="",
            segments_total=1, segments_done=1,
            error=f"failed on {SECRET_URL}", keep=0))
        db = sqlite3.connect(path)
        try:
            blob = "\n".join(
                " ".join(str(c) for c in row)
                for row in db.execute(
                    "SELECT title, page_url, stream_url, error FROM jobs"))
        finally:
            db.close()
        for value in SECRETS.values():
            self.assertNotIn(value, blob, "history.db kept a secret")
        self.assertIn("cdn.example.test", blob, "the readable part is gone")

    def test_ui_notes_and_errors_are_scrubbed(self):
        from app.ui import format as ui_format

        shown = ui_format.display_text(f"note {SECRET_ATTEMPTS}")
        for value in SECRETS.values():
            self.assertNotIn(value, shown)
        self.assertNotIn("SECRETEI", shown)
        self.assertIn("cdn.example.test", shown)

    def test_variant_match_log_keeps_counts_and_itags_only(self):
        """The 'variant match failed' line must not list full URLs."""
        from app.hls import playlist, variants

        master = playlist.parse_playlist(
            "#EXTM3U\n"
            '#EXT-X-STREAM-INF:BANDWIDTH=1000000,RESOLUTION=640x360,AUDIO="aud"\n'
            f"{SECRET_URL}\n",
            "https://cdn.example.test/master.m3u8")
        other = "https://cdn.example.test/playlist/other.m3u8"
        with self.assertLogs("haulbay", level="WARNING") as logs:
            variant, rule = variants.match_variant(master, other)
        self.assertIsNotNone(variant, "a master must still resolve to something")
        self.assertEqual(rule, "closest")
        line = logs.output[0]
        for value in SECRETS.values():
            self.assertNotIn(value, line, "the warning listed a signed URL")
        self.assertNotIn("SECRETEI", line)
        self.assertIn("1 variant", line)


# a network library error names the RELATIVE url after "with url: "
RELATIVE_SENTENCE = (
    "HTTPSConnectionPool(host='a.example', port=443): Max retries exceeded "
    "with url: /videoplayback/itag/137/sig/SECRETSIG/ip/203.0.113.9/x.m3u8"
    "?token=SECRETTOK (Caused by NewConnectionError('refused'))")
ABSOLUTE_SENTENCE = (
    "fetch failed for https://a.example/videoplayback/itag/137/sig/SECRETSIG/"
    "ip/203.0.113.9/x.m3u8?token=SECRETTOK")
TRACE_SECRETS = ("SECRETSIG", "SECRETTOK", "203.0.113.9")


class TracebackScrubTest(unittest.TestCase):
    """logging.exception() tracebacks and relative
    "with url:" paths leaked signed URLs into haulbay.log."""

    def test_scrub_message_relative_with_url(self):
        out = scrub_message(RELATIVE_SENTENCE)
        for secret in TRACE_SECRETS:
            self.assertNotIn(secret, out)
        self.assertIn("Max retries exceeded", out)

    def _log_exception(self, sentence: str) -> str:
        root = tempfile.mkdtemp(prefix="sg-trace-")
        self.addCleanup(lambda: shutil.rmtree(root, ignore_errors=True))
        log = logging.getLogger("haulbay")
        level = log.level
        self.addCleanup(lambda: log.setLevel(level))
        self.addCleanup(logging_setup.reset_file_logging)
        path = logging_setup.setup_file_logging(root)
        try:
            raise OSError(sentence)
        except OSError:
            log.exception("job failed")
        for handler in logging.getLogger().handlers:
            handler.flush()
        logging_setup.reset_file_logging()
        return Path(path).read_text(encoding="utf-8")

    def test_exception_traceback_scrubbed_in_log(self):
        text = self._log_exception(RELATIVE_SENTENCE)
        self.assertIn("job failed", text)
        self.assertIn("OSError", text, "the traceback itself is gone")
        for secret in TRACE_SECRETS:
            self.assertNotIn(secret, text, "the log file kept a secret")

    def test_exception_absolute_url_scrubbed_in_log(self):
        text = self._log_exception(ABSOLUTE_SENTENCE)
        self.assertIn("job failed", text)
        for secret in TRACE_SECRETS:
            self.assertNotIn(secret, text, "the log file kept a secret")


class OpaqueTokenScrubTest(unittest.TestCase):
    """A plain path segment that looks like an
    opaque token (>= 20 chars of [A-Za-z0-9_-] with a letter and a digit)
    becomes <id> when scrubbing - matching keys are unchanged."""

    PATH = "/hls/AbC123xyz456QwErTy789/index.m3u8?token=SECRETTOK"

    def test_absolute_url(self):
        out = scrub_url("https://cdn.example.invalid" + self.PATH)
        self.assertNotIn("AbC123xyz456QwErTy789", out)
        self.assertNotIn("SECRETTOK", out)
        self.assertEqual(out, "https://cdn.example.invalid/<id>/index.m3u8")

    def test_absolute_url_inside_a_message(self):
        out = scrub_message("failed: https://cdn.example.invalid" + self.PATH)
        self.assertNotIn("AbC123xyz456QwErTy789", out)
        self.assertIn("<id>", out)

    def test_relative_with_url(self):
        out = scrub_message("Max retries exceeded with url: " + self.PATH + " (x)")
        self.assertNotIn("AbC123xyz456QwErTy789", out)
        self.assertNotIn("SECRETTOK", out)
        self.assertIn("with url: /<id>/index.m3u8", out)

    def test_ordinary_segments_and_matching_keys_are_kept(self):
        self.assertEqual(scrub_url("https://a.example.invalid/videos/episode-01/master.m3u8"),
                         "https://a.example.invalid/episode-01/master.m3u8")
        # all-letters long words are not tokens
        self.assertIn("averyveryverylongwordsegment",
                      scrub_url("https://a.example.invalid/averyveryverylongwordsegment/x.m3u8"))
        from app.privacy.urlparts import safe_path_segments
        from app.hls.keys import stable_url_key
        self.assertIn("AbC123xyz456QwErTy789", safe_path_segments(self.PATH.split("?")[0]))
        self.assertIn("AbC123xyz456QwErTy789",
                      repr(stable_url_key("https://cdn.example.invalid" + self.PATH)))



class OddPortTest(unittest.TestCase):
    """A port out of range or not a number raised
    inside the scrubber, so a log line or a history write crashed."""

    def test_an_odd_port_never_raises(self):
        from app.privacy.scrub import scrub_message, scrub_url
        for url in ("https://host.test:99999/watch?token=S1",
                    "https://host.test:abc/watch?token=S1"):
            out = scrub_url(url)
            self.assertNotIn("S1", out)
            self.assertNotIn("S1", scrub_message(f"failed at {url}"))

if __name__ == "__main__":
    unittest.main()
