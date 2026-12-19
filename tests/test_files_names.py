"""File names for file jobs (RFC 6266 /
RFC 8187) and the category folders. Pure functions."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.core import categories  # noqa: E402
from app.files import names  # noqa: E402
from fixtures.file_site import DISPOSITIONS  # noqa: E402
from tests.platform_skips import linux_only  # noqa: E402


class DispositionTest(unittest.TestCase):
    def test_the_fixture_variants(self):
        want = {"ext": "€ rates.bin", "quoted": "my report.pdf", "unicode": "vidéo.mp4",
                "traversal": "x", "both": "été.bin"}
        for key, name in want.items():
            with self.subTest(key=key):
                header = DISPOSITIONS[key]
                if key == "unicode":    # the HTTP library hands raw bytes as latin-1
                    header = header.encode("utf-8").decode("latin-1")
                self.assertEqual(names.clean(names.from_disposition(header)), name)

    def test_long_and_reserved_names_are_made_safe(self):
        long = names.clean(names.from_disposition(DISPOSITIONS["long"]))
        self.assertLessEqual(len(long.encode("utf-8")), 255)
        self.assertTrue(long.endswith(".bin"))
        self.assertEqual(names.clean(names.from_disposition(DISPOSITIONS["reserved"])),
                         "a_b_c_d_e_f_g.bin")

    def test_bad_headers_give_none(self):
        for header in ("", "inline", "attachment; filename*=UTF-8''%ZZ", "attachment; filename="):
            with self.subTest(header=header):
                self.assertIn(names.from_disposition(header), (None, ""))


class CleanTest(unittest.TestCase):
    def test_nothing_can_leave_the_folder(self):
        for bad in ("../../etc/passwd", "..\\..\\x.bin", "/abs/path.bin", "..", ".", "~",
                    "a/\x00b.bin", "  .hidden  "):
            with self.subTest(bad=bad):
                out = names.clean(bad)
                self.assertNotIn("/", out)
                self.assertNotIn("\\", out)
                self.assertNotIn("\x00", out)
                self.assertFalse(out.startswith("."), out)
                self.assertNotIn(out, ("", ".", "..", "~"))

    def test_device_names_and_empty(self):
        self.assertEqual(names.clean("CON.txt"), "CON_.txt")     # one rule with the video names
        self.assertEqual(names.clean(""), "download")

    def test_the_choice_order(self):
        url = "https://files.example.invalid/dl/report%20final.pdf?token=x"
        self.assertEqual(names.pick_name(DISPOSITIONS["quoted"], url, "application/pdf"),
                         "my report.pdf")
        self.assertEqual(names.pick_name("", url, "application/pdf"), "report final.pdf")
        self.assertEqual(names.pick_name("", "https://files.example.invalid/", "application/pdf"),
                         "download.pdf")
        self.assertEqual(names.pick_name("", "https://files.example.invalid/get", ""), "get")


class TitleNameTest(unittest.TestCase):
    """A video or audio file whose address
    ends in a random token is named after the page's title; the server's
    name still wins, and a real name is kept."""

    TOKEN = "https://media.example.invalid/v/Ab3xQ9kLmZ"

    def test_what_counts_as_meaningless(self):
        for name, mime in (("Ab3xQ9kLmZ", "video/mp4"),
                           ("0f3a9c2b7d4e8f1a6b5c.mp4", ""),
                           ("123e4567-e89b-12d3-a456-426614174000.webm", ""),
                           ("track", "audio/mpeg")):
            with self.subTest(name=name):
                self.assertTrue(names.meaningless(name, mime))
        for name, mime in (("episode12.mp4", "video/mp4"), ("holiday2024.mp4", ""),
                           ("IMG20240101.mp4", "video/mp4"), ("setup2024.exe", ""),
                           ("report", "application/pdf"), ("Ab3xQ9kLmZ", ""),
                           ("0f3a9c2b7d4e8f1a6b5c.bin", "application/octet-stream")):
            with self.subTest(name=name):
                self.assertFalse(names.meaningless(name, mime))

    def test_a_name_of_dotted_numbers_means_nothing(self):
        # a hand test: a "number" name kept its last ".1" as the extension
        dotted = "4.1234567.7654321.1.0.1.1"
        for mime in ("video/mp4", "application/octet-stream"):
            with self.subTest(mime=mime):
                self.assertTrue(names.meaningless(dotted, mime))
        self.assertFalse(names.meaningless(dotted, ""))        # no type: may be no media
        for name in ("movie.mp4.001", "x.7z.001", "episode.12"):
            with self.subTest(name=name):
                self.assertFalse(names.meaningless(name, "application/octet-stream"))
        self.assertEqual(names.with_title(dotted, "video/mp4", "Ep 22"), "Ep 22.mp4")
        # a generic type names no extension (the first bytes add it on saving)
        self.assertEqual(names.with_title(dotted, "application/octet-stream", "Ep 22"), "Ep 22")
        self.assertEqual(names.pick_name("", "https://media.example.invalid/v/" + dotted,
                                         "video/mp4", title="Ep 22"), "Ep 22.mp4")
        self.assertEqual(names.with_title(dotted, "video/mp4", ""), dotted)

    def test_media_types_have_fixed_extensions_and_generic_none(self):
        for mime, ext in (("video/mp4", ".mp4"), ("video/webm", ".webm"),
                          ("video/x-matroska", ".mkv"), ("video/mp2t", ".ts"),
                          ("audio/mp4", ".m4a"), ("audio/mpeg", ".mp3"),
                          ("application/octet-stream", ""), ("binary/octet-stream", ""),
                          ("application/pdf", ".pdf")):
            with self.subTest(mime=mime):
                self.assertEqual(names.ext_of(mime), ext)
        self.assertEqual(names.pick_name("", "https://files.example.invalid/",
                                         "application/octet-stream"), "download")

    def test_the_first_bytes_name_the_extension(self):
        ts = (b"\x47" + b"\x00" * 187) * 3
        for head, ext in ((b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00", ".mp4"),
                          (b"\x00\x00\x00\x1cftypM4A \x00\x00\x00\x00", ".m4a"),
                          (b"\x1a\x45\xdf\xa3\x9f\x42\x86\x81\x01\x42\x82\x84webm", ".webm"),
                          (b"\x1a\x45\xdf\xa3\xa3\x42\x86\x81\x01\x42\x82\x88matroska", ".mkv"),
                          (ts, ".ts"), (b"PK\x03\x04zip", ""), (b"\x47abc", ""), (b"", "")):
            with self.subTest(ext=ext, head=head[:12]):
                self.assertEqual(names.ext_of_bytes(head), ext)

    def test_an_extension_is_added_only_to_a_name_without_one(self):
        for name, want in (("Ep 22", "Ep 22.mp4"), ("4.1234567.1.0", "4.1234567.1.0.mp4"),
                           ("Mr. Smith", "Mr. Smith.mp4"), ("clip.mov", "clip.mov"),
                           ("Ep 22.mp4", "Ep 22.mp4"), ("x.7z.001", "x.7z.001")):
            with self.subTest(name=name):
                self.assertEqual(names.add_extension(name, ".mp4"), want)
        self.assertEqual(names.add_extension("Ep 22", ""), "Ep 22")

    def test_review_images_and_dotted_titles(self):
        # review: an image in an ftyp box is no video; a dotted title has no extension
        for brand, ext in ((b"avif", ""), (b"heic", ""), (b"mif1", ""), (b"crx ", ""),
                           (b"mp42", ".mp4"), (b"M4V ", ".mp4"), (b"dash", ".mp4"),
                           (b"3gp5", ".mp4"), (b"qt  ", ".mov"), (b"M4B ", ".m4a")):
            with self.subTest(brand=brand):
                self.assertEqual(names.ext_of_bytes(b"\x00\x00\x00\x1cftyp" + brand + b"\x00" * 8),
                                 ext)
        for name, want in (("my.video.title", "my.video.title.mp4"), ("Dr.Stone", "Dr.Stone.mp4"),
                           ("archive.tar.gz", "archive.tar.gz"), ("clip.MKV", "clip.MKV")):
            with self.subTest(name=name):
                self.assertEqual(names.add_extension(name, ".mp4"), want)

    def test_the_title_names_a_token_video(self):
        self.assertEqual(names.pick_name("", self.TOKEN, "video/mp4", title="My Holiday Video"),
                         "My Holiday Video.mp4")
        self.assertEqual(names.pick_name("", self.TOKEN, "audio/mp4", title="Talk"), "Talk.m4a")
        hexed = "https://media.example.invalid/v/0f3a9c2b7d4e8f1a6b5c.webm?sig=x"
        self.assertEqual(names.pick_name("", hexed, "", title="Clip"), "Clip.webm")
        self.assertEqual(names.pick_name("", self.TOKEN, "video/mp4", title='a: b | "c"'),
                         "a_ b _ _c_.mp4")

    def test_the_server_name_and_a_real_name_still_win(self):
        self.assertEqual(names.pick_name(DISPOSITIONS["unicode"], self.TOKEN, "video/mp4",
                                         title="Page"), "vidéo.mp4")
        self.assertEqual(names.pick_name("", "https://media.example.invalid/episode12.mp4",
                                         "video/mp4", title="Page"), "episode12.mp4")
        self.assertEqual(names.pick_name("", "https://files.example.invalid/setup2024.exe",
                                         "", title="Page"), "setup2024.exe")

    def test_review_slashes_addresses_and_a_media_extension(self):
        # review: a slash in a title is not a folder; an address is no title;
        # a media extension counts when the site says octet-stream
        self.assertEqual(names.pick_name("", self.TOKEN, "video/mp4", title="Part 1/3"),
                         "Part 1-3.mp4")
        self.assertEqual(names.pick_name("", self.TOKEN, "video/mp4", title="AC\\DC live"),
                         "AC-DC live.mp4")
        self.assertEqual(names.pick_name("", self.TOKEN, "video/mp4", title="///"), "Ab3xQ9kLmZ")
        self.assertEqual(names.pick_name("", self.TOKEN, "video/mp4",
                                         title="https://page.example.invalid/watch?t=secret"),
                         "Ab3xQ9kLmZ")
        hexed = "https://media.example.invalid/v/0f3a9c2b7d4e8f1a6b5c.mp4"
        self.assertEqual(names.pick_name("", hexed, "application/octet-stream", title="Clip"),
                         "Clip.mp4")

    def test_no_title_is_todays_name(self):
        self.assertEqual(names.pick_name("", self.TOKEN, "video/mp4"), "Ab3xQ9kLmZ")
        self.assertEqual(names.pick_name("", self.TOKEN, "video/mp4", title="   "), "Ab3xQ9kLmZ")


class ShapeTest(unittest.TestCase):
    """One fixed word per title or name, for
    the log; never any of the text itself."""

    CASES = {
        "": "empty", "   ": "empty",
        "https://media.example/v/abc": "address", "www.example.test": "address",
        "cdn.example.test/v/1": "address",
        "video": "fallback", "download": "fallback", "File": "fallback",
        "4.1234567.1": "digits", "20261211": "digits", "12_34.mp4": "digits",
        "0123456789abcdef0123": "hex", "8f14e45f-ceea-467a-9575-0123456789ab.mp4": "hex",
        "aZk3pQw9Lm": "token", "k8Fh2LxQ3z.mp4": "token", "aZkQpWxLmN": "token",
        "My holiday film": "words", "episode12.mp4": "words", "S01E02": "words",
        "Part 1/3": "words", "trailer": "words",
    }

    def test_each_shape(self):
        for text, want in self.CASES.items():
            with self.subTest(text=text):
                self.assertEqual(names.shape(text), want)

    def test_only_fixed_words_come_back(self):
        for text in list(self.CASES) + ["A secret title 42", "x" * 500, None]:
            self.assertIn(names.shape(text), names.SHAPES)


class CategoryTest(unittest.TestCase):
    def test_by_extension_then_mime(self):
        cases = {("movie.MKV", ""): "Video", ("song.flac", ""): "Audio",
                 ("a.tar.gz", ""): "Compressed", ("setup.exe", ""): "Programs",
                 ("tool.deb", ""): "Programs", ("paper.pdf", ""): "Documents",
                 ("notes", "audio/ogg"): "Audio", ("blob", "video/webm"): "Video",
                 ("thing.xyz", ""): "Other", ("noext", ""): "Other"}
        for (name, mime), want in cases.items():
            with self.subTest(name=name):
                self.assertEqual(categories.category(name, mime), want)

    def test_every_category_is_a_plain_folder_name(self):
        for c in categories.CATEGORIES:
            self.assertRegex(c, r"^[A-Z][a-z]+$")


if __name__ == "__main__":
    unittest.main()


@linux_only("the XDG user-dirs.dirs file; Windows: the Known Folders")
class DownloadsFolderTest(unittest.TestCase):
    """user-dirs.dirs, else ~/Downloads, else home."""

    def setUp(self):
        import tempfile
        self.home = tempfile.mkdtemp(prefix="hb-home-")
        self.addCleanup(__import__("shutil").rmtree, self.home, True)
        env = {"HOME": self.home, "XDG_CONFIG_HOME": os.path.join(self.home, ".config")}
        patcher = __import__("unittest.mock", fromlist=["patch"]).patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.makedirs(env["XDG_CONFIG_HOME"])

    def test_the_user_dirs_file_wins(self):
        from app.platform import paths
        target = os.path.join(self.home, "Téléchargements")
        os.makedirs(target)
        with open(os.path.join(self.home, ".config", "user-dirs.dirs"), "w") as f:
            f.write('# comment\nXDG_VIDEOS_DIR="$HOME/Videos"\n'
                    'XDG_DOWNLOAD_DIR="$HOME/Téléchargements"\n')
        self.assertEqual(paths.downloads_dir(), target)

    def test_then_downloads_in_home_even_before_it_exists(self):
        # never the home folder itself
        from app.platform import paths
        self.assertEqual(paths.downloads_dir(), os.path.join(self.home, "Downloads"))
        os.makedirs(os.path.join(self.home, "Downloads"))
        self.assertEqual(paths.downloads_dir(), os.path.join(self.home, "Downloads"))

    def test_a_missing_or_odd_entry_is_ignored(self):
        from app.platform import paths
        with open(os.path.join(self.home, ".config", "user-dirs.dirs"), "w") as f:
            f.write('XDG_DOWNLOAD_DIR="relative/path"\n')
        self.assertEqual(paths.downloads_dir(), os.path.join(self.home, "Downloads"))
