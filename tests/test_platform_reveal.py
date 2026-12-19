""""Show in folder" shows the saved file SELECTED. Linux
asks the file manager over D-Bus (org.freedesktop.FileManager1 ShowItems)
through `busctl --user`; without it, or when it fails, the folder opens
with `xdg-open`. Frozen, the child gets the system's LD_LIBRARY_PATH back.
Fake `busctl` and `xdg-open` programs on PATH record what they were given
(nothing reaches the real desktop)."""

import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests.platform_skips import linux_only  # noqa: E402

from app.platform import reveal  # noqa: E402

FAKE = """#!/bin/sh
{{ for a in "$@"; do echo "arg:$a"; done; echo "ld:${{LD_LIBRARY_PATH-<unset>}}"; }} > "{out}"
exit {code}
"""


class FakePrograms(unittest.TestCase):
    """Fake programs on PATH (the only PATH) record what they were given."""

    def setUp(self):
        self.work = tempfile.mkdtemp(prefix="sg-reveal-")
        self.addCleanup(shutil.rmtree, self.work, True)
        self.bin = Path(self.work, "bin")
        self.bin.mkdir()
        self.file = Path(self.work, "dl", "Épisode 'one' 1.mp4")
        self.file.parent.mkdir()
        self.file.write_bytes(b"x")
        self.fake("xdg-open", 0)
        env = mock.patch.dict(os.environ, {"PATH": str(self.bin)})
        env.start()
        self.addCleanup(env.stop)

    def fake(self, name, code):
        prog = self.bin / name
        prog.write_text(FAKE.format(out=self.bin / f"{name}.out", code=code))
        prog.chmod(0o755)

    def called(self, name):
        out = self.bin / f"{name}.out"
        return out.read_text(encoding="utf-8").splitlines() if out.exists() else None

    def opened(self):
        for _ in range(100):           # xdg-open is started, never waited for
            if self.called("xdg-open"):
                return self.called("xdg-open")[0]
            time.sleep(0.05)
        return None


@linux_only("the D-Bus file manager call is the Linux side")
class ShowInFolderTest(FakePrograms):
    def show(self):
        reveal.show_in_folder(str(self.file)).join(10)

    def test_the_file_manager_is_asked_to_show_the_file(self):
        self.fake("busctl", 0)
        self.show()
        args = [line[4:] for line in self.called("busctl") if line.startswith("arg:")]
        self.assertEqual(args, ["--user", "call", "org.freedesktop.FileManager1",
                                "/org/freedesktop/FileManager1", "org.freedesktop.FileManager1",
                                "ShowItems", "ass", "1", self.file.as_uri(), ""])
        self.assertTrue(args[8].startswith("file:///"))
        self.assertTrue(args[8].endswith("/dl/%C3%89pisode%20%27one%27%201.mp4"), args[8])
        self.assertIsNone(self.called("xdg-open"))

    def test_a_failed_call_opens_the_folder(self):
        self.fake("busctl", 1)
        self.show()
        self.assertEqual(self.opened(), "arg:" + str(self.file.parent))

    def test_without_busctl_the_folder_opens(self):
        self.show()
        self.assertEqual(self.opened(), "arg:" + str(self.file.parent))

    def test_the_folder_opener_is_never_waited_for_or_stopped(self):
        # review: an opener may stay with the window it opened (killing it closes it)
        prog = self.bin / "xdg-open"
        prog.write_text("#!/bin/sh\n/bin/sleep 3\n")      # PATH is the fakes only
        start = time.monotonic()
        self.show()
        self.assertLess(time.monotonic() - start, 2)

    def test_frozen_the_child_gets_the_systems_library_path_back(self):
        self.fake("busctl", 0)
        with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.dict(os.environ, {"LD_LIBRARY_PATH": "/bundle",
                                             "LD_LIBRARY_PATH_ORIG": "/usr/local/lib"}):
            self.show()
        self.assertIn("ld:/usr/local/lib", self.called("busctl"))

    def test_frozen_without_an_original_path_the_bundle_path_is_removed(self):
        self.fake("busctl", 0)
        env = {k: v for k, v in os.environ.items() if k != "LD_LIBRARY_PATH_ORIG"}
        env["LD_LIBRARY_PATH"] = "/bundle"
        with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.dict(os.environ, env, clear=True):
            self.show()
        self.assertIn("ld:<unset>", self.called("busctl"))

    def test_from_source_the_environment_is_kept(self):
        self.fake("busctl", 0)
        with mock.patch.dict(os.environ, {"LD_LIBRARY_PATH": "/mine"}):
            self.show()
        self.assertIn("ld:/mine", self.called("busctl"))


@linux_only("the D-Bus file manager call is the Linux side")
class OpenFolderTest(FakePrograms):
    """Settings > Support > Open logs folder: the folder itself, through the
    file manager over D-Bus (ShowFolders), else `xdg-open` on the folder."""

    def setUp(self):
        super().setUp()
        self.folder = self.file.parent

    def open(self):
        reveal.open_folder(str(self.folder)).join(10)

    def test_the_file_manager_is_asked_to_open_the_folder(self):
        self.fake("busctl", 0)
        self.open()
        args = [line[4:] for line in self.called("busctl") if line.startswith("arg:")]
        self.assertEqual(args, ["--user", "call", "org.freedesktop.FileManager1",
                                "/org/freedesktop/FileManager1", "org.freedesktop.FileManager1",
                                "ShowFolders", "ass", "1", self.folder.as_uri(), ""])
        self.assertIsNone(self.called("xdg-open"))

    def test_a_failed_call_opens_the_folder_with_xdg_open(self):
        self.fake("busctl", 1)
        self.open()
        self.assertEqual(self.opened(), "arg:" + str(self.folder))

    def test_without_busctl_xdg_open_opens_the_folder(self):
        self.open()
        self.assertEqual(self.opened(), "arg:" + str(self.folder))


@linux_only("xdg-open is the Linux side")
class OpenFileTest(FakePrograms):
    """Open file asked "Open with which application" every time.
    The installed build's Qt (6.12) sends a file to the desktop portal, whose
    chooser asks; Qt 6.10 from source still ran xdg-open. A file now opens
    with `xdg-open` (the system's default app), like a folder."""

    def test_the_file_opens_with_xdg_open(self):
        reveal.open_file(str(self.file)).join(10)
        self.assertEqual(self.opened(), "arg:" + str(self.file))

    def test_frozen_the_opener_gets_the_systems_library_path_back(self):
        with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.dict(os.environ, {"LD_LIBRARY_PATH": "/bundle",
                                             "LD_LIBRARY_PATH_ORIG": "/usr/local/lib"}):
            reveal.open_file(str(self.file)).join(10)
            for _ in range(100):       # never waited for: the fake writes ld: last
                if any(line.startswith("ld:") for line in self.called("xdg-open") or []):
                    break
                time.sleep(0.05)
        self.assertIn("ld:/usr/local/lib", self.called("xdg-open"))


class OpenPageTest(FakePrograms):
    """The download page opens in the browser with
    `xdg-open` and the system's library path; only https is ever opened."""

    @linux_only("xdg-open is a Linux program")
    def test_the_page_opens_with_xdg_open_and_the_systems_library_path(self):
        url = "https://github.com/o/r/releases/latest"
        with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.dict(os.environ, {"LD_LIBRARY_PATH": "/bundle",
                                             "LD_LIBRARY_PATH_ORIG": "/usr/local/lib"}):
            reveal.open_page(url).join(10)
            for _ in range(100):       # never waited for: the fake writes ld: last
                if any(line.startswith("ld:") for line in self.called("xdg-open") or []):
                    break
                time.sleep(0.05)
        self.assertEqual(self.called("xdg-open"), ["arg:" + url, "ld:/usr/local/lib"])

    def test_anything_but_https_is_refused_and_nothing_starts(self):
        for url in ("http://github.com/o/r", "file:///etc/passwd", "javascript:alert(1)",
                    "https://", "https://a b/c", "https://user@host/x", "https://x/\nnext", "", None, "--help"):
            self.assertIsNone(reveal.open_page(url), url)
        time.sleep(0.2)
        self.assertIsNone(self.called("xdg-open"))


class NoFileOpensThroughQtTest(unittest.TestCase):
    def test_the_window_never_hands_a_file_to_qt(self):
        # Qt 6.12 opens a file through the portal's "Open with" chooser
        app = Path(__file__).resolve().parent.parent / "app"
        hits = [f.name for f in app.rglob("*.py")
                if "QDesktopServices" in f.read_text(encoding="utf-8")]
        self.assertEqual(hits, [])


if __name__ == "__main__":
    unittest.main()
