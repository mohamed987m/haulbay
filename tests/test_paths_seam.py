"""The one path seam (app.platform.paths.use_paths and
tests/helpers.sandbox_paths) replaces replacing module functions in tests.
It covers every derived path and always restores them."""

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests.platform_skips import assert_mode  # noqa: E402
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from helpers import sandbox_paths, sandboxed_xdg  # noqa: E402
from tests.platform_skips import linux_only  # noqa: E402

_sandbox = None


def setUpModule():
    global _sandbox
    _sandbox = sandboxed_xdg()
    _sandbox.__enter__()


def tearDownModule():
    _sandbox.__exit__(None, None, None)


from app.platform import paths as app_paths  # noqa: E402

NAMES = ("config", "state", "cache", "runtime", "socket", "lock", "settings",
         "db", "videos")


class UsePathsTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="sg-seam-")
        self.addCleanup(lambda: shutil.rmtree(self.root, ignore_errors=True))

    def test_every_derived_path_is_under_the_root(self):
        with app_paths.use_paths(self.root) as paths:
            self.assertEqual(set(paths), set(NAMES))
            for name in NAMES:
                self.assertTrue(str(paths[name]).startswith(self.root), name)
            self.assertEqual(app_paths.socket_path(), paths["socket"])
            self.assertEqual(paths["lock"], paths["socket"].parent / "haulbay.lock")
            self.assertEqual(app_paths.default_output_dir(), str(paths["videos"]))
            assert_mode(self, paths["runtime"], 0o700)

    def test_paths_are_restored_after_the_block(self):
        before = app_paths.current_paths()
        with app_paths.use_paths(self.root):
            pass
        self.assertEqual(app_paths.current_paths(), before)

    def test_paths_are_restored_when_the_block_raises(self):
        before = app_paths.current_paths()
        with self.assertRaises(RuntimeError):
            with app_paths.use_paths(self.root):
                raise RuntimeError("test body failed")
        self.assertEqual(app_paths.current_paths(), before)

    def test_nested_use_restores_the_outer_paths(self):
        inner_root = os.path.join(self.root, "inner")
        with app_paths.use_paths(self.root) as outer:
            with app_paths.use_paths(inner_root):
                self.assertTrue(str(app_paths.cache_dir()).startswith(inner_root))
            self.assertEqual(app_paths.current_paths(), outer)

    def test_single_overrides(self):
        db = Path(self.root, "t.db")
        with app_paths.use_paths(self.root, cache=self.root, db=db,
                           settings=Path(self.root, "s.json")):
            self.assertEqual(app_paths.cache_dir(), Path(self.root))
            self.assertEqual(app_paths.db_path(), db)
            self.assertEqual(app_paths.settings_path(), Path(self.root, "s.json"))

    def test_unknown_override_is_refused(self):
        with self.assertRaises(ValueError):
            with app_paths.use_paths(self.root, home="/elsewhere"):
                pass

    @linux_only("the XDG variables; Windows: tests/test_win_paths.py")
    def test_without_the_seam_paths_follow_the_sandboxed_environment(self):
        # a test that forgets the seam still lands in the module's XDG sandbox
        # (no test replaces a path function any more: test_paths_guard)
        paths = app_paths.current_paths()
        for name in ("config", "state", "cache"):
            self.assertTrue(str(paths[name]).startswith(_sandbox_root()), name)


def _sandbox_root() -> str:
    return os.path.dirname(os.environ["XDG_STATE_HOME"])


class SandboxPathsHelperTest(unittest.TestCase):
    def test_helper_restores_after_the_test(self):
        before = app_paths.current_paths()

        class Inner(unittest.TestCase):
            def runTest(self):
                paths = sandbox_paths(self)
                Inner.seen = paths
                assert str(app_paths.cache_dir()).startswith(str(paths["cache"]))
                raise AssertionError("the test failed on purpose")

        result = unittest.TestResult()
        Inner().run(result)
        self.assertEqual(len(result.failures), 1)
        self.assertEqual(app_paths.current_paths(), before,
                         "a failing test leaked its paths")
        self.assertFalse(Path(Inner.seen["cache"]).exists(),
                         "the helper's temp root was not removed")

    def test_class_level_use(self):
        before = app_paths.current_paths()

        class Inner(unittest.TestCase):
            @classmethod
            def setUpClass(cls):
                cls.paths = sandbox_paths(cls)

            def runTest(self):
                assert app_paths.cache_dir() == self.paths["cache"]

        # driven by hand: a nested TestSuite would run this module's own
        # module fixtures (and undo the XDG sandbox) in the middle of a test
        result = unittest.TestResult()
        Inner.setUpClass()
        try:
            Inner().run(result)
        finally:
            Inner.doClassCleanups()
        self.assertTrue(result.wasSuccessful(), result.failures + result.errors)
        self.assertEqual(app_paths.current_paths(), before)


if __name__ == "__main__":
    unittest.main()
