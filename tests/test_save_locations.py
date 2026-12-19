"""Where downloads are saved.

1. A folder the user chooses is used as is: no category subfolder in it.
2. Without a choice, a category goes to its own folder in Downloads
   (Downloads/Video, Downloads/Audio, ... Downloads/Other;
   no system folders); asking for it creates nothing.
3. Settings holds one folder per category, all six.
4. Existing installs: the old single saved folder is dropped on load.

Everything runs in throw-away folders (a fake HOME and XDG_CONFIG_HOME)."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.core import categories  # noqa: E402
from app.platform import paths  # noqa: E402
from app.store import settings as cfg  # noqa: E402
from helpers import sandbox_paths, sandboxed_xdg  # noqa: E402
from tests.platform_skips import linux_only  # noqa: E402


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


def tree(root: Path) -> set:
    return {str(p.relative_to(root)) for p in root.rglob("*")}


@linux_only("the XDG user-dirs.dirs file; Windows: the Known Folders")
class SystemFolderTest(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="hb-home-"))
        self.addCleanup(__import__("shutil").rmtree, self.home, True)
        conf = self.home / "conf"
        conf.mkdir()
        for name in ("Vids", "Dl"):
            (self.home / name).mkdir()
        (conf / "user-dirs.dirs").write_text(
            '# written by an invented setup\n'
            'XDG_DOWNLOAD_DIR="$HOME/Dl"\n'
            'XDG_VIDEOS_DIR="$HOME/Vids"\n'
            'XDG_MUSIC_DIR="$HOME/"\n'                      # disabled: the home itself
            'XDG_DOCUMENTS_DIR="$HOME/Gone"\n')            # deleted by the user
        env = mock.patch.dict(os.environ, {"HOME": str(self.home), "XDG_CONFIG_HOME": str(conf)})
        env.start()
        self.addCleanup(env.stop)

    def test_each_category_has_its_own_folder_in_downloads(self):
        # Downloads/<category>, never
        # the system's Videos, Music or Documents folder; asking makes nothing
        before = tree(self.home)
        got = {c: paths.system_dir(c) for c in categories.CATEGORIES}
        for c in categories.CATEGORIES:
            self.assertEqual(got[c], str(self.home / "Dl" / c), c)
        self.assertEqual(got["Audio"], str(self.home / "Dl" / "Audio"))
        self.assertEqual(got["Other"], str(self.home / "Dl" / "Other"))
        self.assertEqual(tree(self.home), before, "a folder was created")

    def test_without_any_downloads_folder_it_is_downloads_in_home(self):
        # no Downloads folder at all -> ~/Downloads/<category>
        # (made by the first download, not by asking)
        (self.home / "conf" / "user-dirs.dirs").write_text('XDG_VIDEOS_DIR="$HOME/Vids"\n')
        before = tree(self.home)
        self.assertEqual(paths.system_dir("Video"), str(self.home / "Downloads" / "Video"))
        self.assertEqual(tree(self.home), before, "a folder was created")


class NearestFolderTest(unittest.TestCase):
    def test_a_folder_picker_starts_in_the_nearest_existing_folder(self):
        # review: Downloads/Video may not exist before the first
        # download; the folder window then opens its existing parent
        work = Path(tempfile.mkdtemp(prefix="hb-near-"))
        self.addCleanup(__import__("shutil").rmtree, work, True)
        self.assertEqual(paths.nearest_existing(str(work / "Downloads" / "Video")), str(work))
        (work / "Downloads").mkdir()
        self.assertEqual(paths.nearest_existing(str(work / "Downloads" / "Video")),
                         str(work / "Downloads"))
        self.assertEqual(paths.nearest_existing(str(work)), str(work))
        self.assertEqual(paths.nearest_existing(""), "")


class SettingsFolderTest(unittest.TestCase):
    def setUp(self):
        self.work = Path(tempfile.mkdtemp(prefix="hb-loc-"))
        self.addCleanup(__import__("shutil").rmtree, self.work, True)
        self.found = sandbox_paths(self, root=self.work, videos=self.work / "sys")

    def test_a_chosen_folder_wins_then_the_system_folder(self):
        s = cfg.Settings()
        self.assertEqual(s.folder_for("Video"), str(self.work / "sys"))
        s.category_dirs["Video"] = str(self.work / "mine")
        self.assertEqual(s.folder_for("Video"), str(self.work / "mine"))
        self.assertEqual(s.folder_for("Audio"), str(self.work / "sys"))

    def test_six_folders_saved_and_the_old_single_folder_dropped(self):
        path = paths.settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"output_dir": "/an/old/base"}))
        s = cfg.Settings.load()
        self.assertEqual(s.folder_for("Documents"), str(self.work / "sys"), "the old base kept")
        s.category_dirs = {c: str(self.work / c) for c in categories.CATEGORIES}
        self.assertTrue(s.save())
        again = cfg.Settings.load()
        self.assertEqual(again.category_dirs, s.category_dirs)
        self.assertNotIn("/an/old/base", path.read_text())


class ReviewTest(unittest.TestCase):
    """Review 16J."""

    def setUp(self):
        self.work = Path(tempfile.mkdtemp(prefix="hb-loc-r-"))
        self.addCleanup(__import__("shutil").rmtree, self.work, True)
        sandbox_paths(self, root=self.work, videos=self.work / "sys")

    def test_only_absolute_folders_are_kept(self):
        home = str(Path.home())
        s = cfg.Settings(category_dirs={"Video": "  /abs/v  ", "Audio": "relative/a",
                                        "Documents": "~/docs", "Other": "/bad\x00name",
                                        "Nope": "/x", "Programs": 7})
        self.assertEqual(s.category_dirs, {"Video": "/abs/v", "Documents": home + "/docs"})

    def test_the_old_key_is_not_written_again(self):
        s = cfg.Settings()
        self.assertTrue(s.save())
        self.assertNotIn("output_dir", json.loads(paths.settings_path().read_text()))

    def test_an_adopted_file_row_uses_its_own_category(self):
        from app.core.engine import JobEngine
        from app.store.history import History
        s = cfg.Settings(category_dirs={"Documents": str(self.work / "docs"),
                                        "Video": str(self.work / "vids")})
        history = History(paths.db_path())
        self.addCleanup(history.close)
        engine = JobEngine(s, history, lambda job: None)
        self.addCleanup(engine.shutdown)
        job = engine.adopt_history({"id": "j-doc", "kind": "file", "name": "notes.pdf",
                                    "title": "notes.pdf", "state": "failed"})
        self.assertEqual(job.out_dir, str(self.work / "docs"))


class SettingsWindowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.qt = QApplication.instance() or QApplication([])

    def test_six_rows_and_an_empty_row_means_the_system_folder(self):
        from app.context import App
        from app.ui.settings import SettingsDialog
        work = Path(tempfile.mkdtemp(prefix="hb-setwin-"))
        self.addCleanup(__import__("shutil").rmtree, work, True)
        sandbox_paths(self, root=work, videos=work / "sys")
        app = App()
        self.addCleanup(app.history.close)
        dlg = SettingsDialog(app)
        self.addCleanup(dlg.deleteLater)
        self.assertEqual(set(dlg.category_edits), set(categories.CATEGORIES))
        self.assertEqual(dlg.category_edits["Video"].placeholderText(), str(work / "sys"))
        dlg.category_edits["Video"].setText(str(work / "v"))
        dlg.accept_with_current()
        self.assertEqual(app.settings.category_dirs, {"Video": str(work / "v")})
        self.assertEqual(app.settings.folder_for("Audio"), str(work / "sys"))


if __name__ == "__main__":
    unittest.main()
