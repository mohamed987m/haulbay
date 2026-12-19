"""File names from anywhere on earth must survive the real path.

Arabic, emoji, right-to-left text, a title over 255 UTF-8 bytes, slashes,
newlines, leading dots, only-spaces, duplicates, a read-only folder and a
folder deleted mid-download: every one ends done with a sane file, or failed
with a plain message - never a traceback. Long names are truncated by BYTES.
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

from app.store import settings as cfg
from app.context import App
from app.hls.capture import Capture
from app.core.naming import default_filename, sanitize_filename
from test_pipeline import HAVE_FFMPEG, SiteHandler, make_site
from tests.platform_skips import linux_only  # noqa: E402

TITLES = {
    "arabic": "فيديو تجريبي للتحميل",
    "emoji": "🎬 video party 🎉",
    "rtl": "סרטון חדש להורדה",
    "slashes": "a/b\\c:d*e?f\"g<h>i|j",
    "newlines": "line one\nline two\ttabbed",
    "dots": "...hidden file",
    "spaces": "   ",
    "long": "ن" * 300,   # 600 UTF-8 bytes, must be cut by bytes
}


def is_root():
    try:
        return os.geteuid() == 0
    except AttributeError:
        return False


@unittest.skipUnless(HAVE_FFMPEG, "ffmpeg not found")
class FileNameVectorsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.work = tempfile.mkdtemp(prefix="sg-names-")
        cls.site, cls.dur = make_site(cls.work, seconds=12)
        handler = type("H", (SiteHandler,), {"site_dir": cls.site})
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_address[1]}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        shutil.rmtree(cls.work, ignore_errors=True)

    def _download(self, title, filename_base=None, out_dir=None, delay=0):
        return self._wait(self._submit(title, filename_base, out_dir, delay))

    @staticmethod
    def _wait(job):
        end = time.time() + 240
        while time.time() < end:
            if job.state in ("done", "failed", "cancelled"):
                break
            time.sleep(0.05)
        return job

    def _submit(self, title, filename_base=None, out_dir=None, delay=0):
        """The job at once (a test can act while it runs)."""
        from test_pipeline import GOOD_HEADERS, fresh_capture
        from helpers import make_engine

        work = tempfile.mkdtemp(dir=self.work, prefix="run-")
        self.addCleanup(lambda: shutil.rmtree(work, ignore_errors=True))
        out = out_dir or os.path.join(work, "out")
        os.makedirs(out, exist_ok=True)
        if delay:
            os.environ["SG_TEST_DELAY"] = str(delay)
            self.addCleanup(lambda: os.environ.pop("SG_TEST_DELAY", None))
        engine, _settings = make_engine(self, work)
        job = App.__new__(App).create_job(
            stream_url=self.base + "/out.m3u8", capture=fresh_capture(),
            mode="full", start=None, end=None, exact=False, quality="",
            title=title, filename_base=(filename_base if filename_base is not None
                                        else default_filename(title, None, None)),
            out_dir=out, page_url="https://page.test/watch/42", is_master=False)
        engine.submit(job)
        return job

    def test_scripts_survive_the_real_path(self):
        for label, title in TITLES.items():
            with self.subTest(label=label):
                job = self._download(title)
                self.assertEqual(job.state, "done", f"{label}: {job.error}")
                self.assertTrue(os.path.isfile(job.path), job.path)
                base = os.path.basename(job.path)
                self.assertNotIn("/", base)
                self.assertNotIn("\n", base)
                self.assertNotIn("\\", base)
                self.assertLessEqual(len(base.encode("utf-8")), 255,
                                     f"{label}: the name is too long for disk")
                self.assertNotIn("Traceback", job.error or "")
        # spot checks on the content, not just survival
        arabic = self._download(TITLES["arabic"])
        self.assertIn("فيديو", os.path.basename(arabic.path))
        long_job = self._download(TITLES["long"])
        name = os.path.splitext(os.path.basename(long_job.path))[0]
        self.assertLessEqual(len(name.encode("utf-8")), 130)
        dots = self._download(TITLES["dots"])
        self.assertFalse(os.path.basename(dots.path).startswith("."))
        spaces = self._download(TITLES["spaces"])
        self.assertTrue(os.path.basename(spaces.path).startswith("video"))

    def test_duplicates_do_not_collide(self):
        job1 = self._download("Same Title")
        # the same folder (no category subfolder)
        job2 = self._download("Same Title", out_dir=os.path.dirname(job1.path))
        self.assertEqual(job1.state, "done", job1.error)
        self.assertEqual(job2.state, "done", job2.error)
        self.assertNotEqual(job1.path, job2.path)
        self.assertIn("(1)", os.path.basename(job2.path))

    @linux_only("a folder made read-only with chmod (Windows ignores a folder's read-only flag)")
    @unittest.skipIf(is_root(), "root ignores file permissions")
    def test_read_only_folder_fails_plainly(self):
        work = tempfile.mkdtemp(dir=self.work, prefix="ro-")
        self.addCleanup(lambda: (os.chmod(work, 0o700),
                                 shutil.rmtree(work, ignore_errors=True)))
        os.chmod(work, 0o555)
        job = self._download("ReadOnly", out_dir=work)
        self.assertEqual(job.state, "failed")
        self.assertTrue(job.error)
        self.assertNotIn("Traceback", job.error)
        self.assertIn("permission denied", job.error.lower())
        self.assertIn(work, job.error)

    def test_folder_deleted_mid_download_fails_plainly(self):
        work = tempfile.mkdtemp(dir=self.work, prefix="gone-")
        out = os.path.join(work, "out")
        # the job used to be seen only once it had ended,
        # so this waited 60 s and removed the folder of a finished download
        job = self._submit("Vanishing", out_dir=out, delay=0.25)
        end = time.time() + 60
        while time.time() < end and job.state != "downloading":
            time.sleep(0.01)
        self.assertEqual(job.state, "downloading", "the folder goes while it downloads")
        shutil.rmtree(out, ignore_errors=True)
        self._wait(job)
        self.assertIn(job.state, ("failed", "done"),
                      "a download into a deleted folder must end, not hang")
        if job.state == "failed":
            self.assertNotIn("Traceback", job.error or "")
        else:       # "done" must mean the file is really there
            self.assertTrue(os.path.isfile(job.path), job.path)


class SanitizeUnitTest(unittest.TestCase):
    def test_truncation_counts_bytes_not_characters(self):
        self.assertLessEqual(len(sanitize_filename("ن" * 300).encode("utf-8")), 120)
        self.assertTrue(sanitize_filename("ن" * 300))

    def test_only_illegal_becomes_fallback(self):
        self.assertEqual(sanitize_filename('///\\\\:::"<>|?*'), "video")
        self.assertEqual(sanitize_filename(""), "video")


class SafeBasenameTest(unittest.TestCase):
    """A typed name must never carry path parts, but the
    default "Title [00.05.00-00.10.00]" name must survive (dots since the
    Windows port; colons are cleaned like every character Windows forbids)."""

    def _safe(self, name, **kw):
        from app.core import naming

        return naming.safe_basename(name, **kw)

    def test_safe_basename_parent_dirs_have_no_slash(self):
        out = self._safe("../../evil")
        self.assertNotIn("/", out)
        self.assertFalse(out.startswith("."))

    def test_safe_basename_slash_becomes_space(self):
        self.assertEqual(self._safe("a/b"), "a b")
        self.assertEqual(self._safe("a\\b"), "a b")

    def test_safe_basename_strips_leading_dots(self):
        self.assertEqual(self._safe(".hidden"), "hidden")

    def test_safe_basename_keeps_default_range_name(self):
        name = "Title [00.05.00-00.10.00]"
        self.assertEqual(self._safe(name), name)

    def test_safe_basename_empty_is_fallback(self):
        self.assertEqual(self._safe(""), "video")
        self.assertEqual(self._safe(" / \x00 "), "video")

    def test_safe_basename_caps_bytes_on_char_boundary(self):
        out = self._safe("ن" * 150)  # 300 UTF-8 bytes
        self.assertLessEqual(len(out.encode("utf-8")), 120)
        self.assertTrue(out)
        out.encode("utf-8").decode("utf-8")

    def test_create_job_output_stays_in_out_dir(self):
        out_dir = tempfile.mkdtemp(prefix="sg-name-")
        self.addCleanup(lambda: shutil.rmtree(out_dir, ignore_errors=True))
        job = App.__new__(App).create_job(
            stream_url="http://127.0.0.1:9/v.m3u8", capture=Capture(),
            mode="full", start=None, end=None, exact=False, quality="",
            title="t", filename_base="../../evil", out_dir=out_dir,
            page_url="https://page.example.invalid/watch", is_master=False)
        final = Path(job.out_dir) / f"{job.filename_base or 'video'}.mp4"
        self.assertEqual(final.resolve().parent, Path(out_dir).resolve())



class WindowsRulesTest(unittest.TestCase):
    """File names follow the Windows rules on every system, so
    a file moved between systems keeps working; the user chose dots for the
    time range."""

    def test_the_time_range_uses_dots(self):
        self.assertEqual(default_filename("My Show", 90, 600), "My Show [00.01.30-00.10.00]")
        self.assertEqual(default_filename("My Show", None, 600), "My Show [00.00.00-00.10.00]")
        self.assertEqual(default_filename("My Show", 90, None), "My Show [00.01.30-]")

    def test_no_character_windows_forbids(self):
        from app.core.naming import safe_basename
        for clean in (sanitize_filename, safe_basename):
            out = clean('a:b<c>d"e|f?g*h\\i/j\x01k')
            self.assertEqual(out, "a b c d e f g h i j k", clean.__name__)

    def test_reserved_device_names_get_an_underscore(self):
        from app.core.naming import safe_basename
        for name, want in (("CON", "CON_"), ("con.mp4", "con_.mp4"), ("Lpt9", "Lpt9_"),
                           ("nul.tar.gz", "nul_.tar.gz"), ("COM1 ", "COM1_"),
                           ("CONSOLE", "CONSOLE"), ("aux-video", "aux-video")):
            self.assertEqual(safe_basename(name), want, name)
        self.assertEqual(sanitize_filename("prn"), "prn_")

    def test_no_trailing_dot_or_space(self):
        from app.core.naming import safe_basename
        for name in ("name.", "name. ", "name .", "name..  "):
            self.assertEqual(safe_basename(name), "name", repr(name))
            self.assertEqual(sanitize_filename(name), "name", repr(name))

    def test_edge_names(self):
        from app.core.naming import safe_basename
        self.assertEqual(sanitize_filename(". .x"), "x", "no leading space or dot")
        self.assertEqual(safe_basename("con .mp4"), "con_ .mp4", "Windows ignores the space")
        for clean in (sanitize_filename, safe_basename):
            out = clean("a" * 119 + " .b")       # the 120-byte cut ends in " ."
            self.assertFalse(out.endswith((" ", ".")), repr(out[-3:]))

    def test_a_folder_longer_than_the_limit_keeps_the_name(self):
        from app.core.naming import ensure_unique_path
        with tempfile.TemporaryDirectory() as d:
            deep = os.path.join(d, "a" * 200, "b" * 100)
            os.makedirs(deep)
            path = os.path.join(deep, "video.mp4")
            self.assertEqual(ensure_unique_path(path), path, "nothing to shorten: kept")

    def test_a_shortened_name_never_becomes_hidden(self):
        from app.core.naming import ensure_unique_path
        with tempfile.TemporaryDirectory() as d:
            got = ensure_unique_path(os.path.join(d, "." * 3 + "x" * 300 + ".mp4"))
            self.assertFalse(os.path.basename(got).startswith("."), got)
            self.assertLessEqual(len(got), 250)

    def test_the_whole_path_stays_within_250_characters(self):
        from app.core.naming import ensure_unique_path
        with tempfile.TemporaryDirectory() as d:
            long = os.path.join(d, "x" * 300 + ".mp4")
            first = ensure_unique_path(long)
            second = ensure_unique_path(long)       # the collision suffix fits too
            for got in (first, second):
                self.assertLessEqual(len(got), 250, got)
                self.assertTrue(got.endswith(".mp4"), got)
                self.assertTrue(os.path.exists(got))
            self.assertNotEqual(first, second)
            short = os.path.join(d, "v.mp4")
            self.assertEqual(ensure_unique_path(short), short, "short paths unchanged")


class FileDownloadNamesTest(unittest.TestCase):
    """The Windows name rule for plain-file downloads too (app/files/names.clean uses
    the same Windows rule as app/core/naming): the device name is the part
    before the FIRST dot, and no name ends in a dot or a space."""

    def test_a_device_name_with_two_extensions_gets_the_underscore(self):
        from app.files import names
        self.assertEqual(names.clean("CON.tar.gz"), "CON_.tar.gz")
        self.assertEqual(names.clean("nul"), "nul_")
        self.assertEqual(names.clean("console.log"), "console.log")

    def test_no_trailing_dot_or_space(self):
        from app.files import names
        self.assertEqual(names.clean("report."), "report")
        self.assertEqual(names.clean("report . "), "report")


if __name__ == "__main__":
    unittest.main()
