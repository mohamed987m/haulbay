"""Repo hygiene: the stray `focus.log` in the project root,
`.gitignore` coverage for everything the app writes, and `make_zip.sh`
packaging only what git tracks.
"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tests.platform_skips import linux_only  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def git(*args) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=str(ROOT),
                          capture_output=True, text=True)


class IgnoreRulesTest(unittest.TestCase):
    @linux_only("needs git and a git checkout (the Windows test copy is an unpacked zip)")
    def test_gitignore_covers_everything_the_app_writes(self):
        for path in ("__pycache__/x.pyc", "app/x.pyc", "history.db",
                     "history.db-wal", "focus.log", "haulbay.log", "haulbay.log.1",
                     "run-haulbay.sh"):
            with self.subTest(path=path):
                p = git("check-ignore", "-q", path)
                self.assertEqual(p.returncode, 0,
                                 f"{path} is not covered by .gitignore")

    def test_no_stray_focus_log_in_the_tree(self):
        self.assertFalse((ROOT / "focus.log").exists(),
                         "focus.log is back in the project root")

    @linux_only("needs git and a git checkout (the Windows test copy is an unpacked zip)")
    def test_no_untracked_file_pollutes_the_tree(self):
        p = git("status", "--porcelain")
        self.assertEqual(p.returncode, 0, p.stderr[-500:])
        staged = [ln for ln in p.stdout.splitlines()
                  if ln[:1] not in (" ", "?")]
        self.assertEqual(staged, [], "the tree has staged changes left over")


@linux_only("needs git, a git checkout and a shell script")
class MakeZipTest(unittest.TestCase):
    def test_the_zip_contains_only_tracked_files(self):
        script = ROOT / "make_zip.sh"
        self.assertTrue(script.exists(), "make_zip.sh is missing")
        work = tempfile.mkdtemp(prefix="sg-zip-")
        self.addCleanup(lambda: __import__("shutil").rmtree(work,
                                                            ignore_errors=True))
        out = os.path.join(work, "haulbay.zip")
        p = subprocess.run(["bash", str(script)], capture_output=True, text=True,
                           timeout=300, cwd=str(ROOT),
                           env={**os.environ, "HAULBAY_ZIP": out})
        self.assertEqual(p.returncode, 0, p.stderr[-800:])
        self.assertEqual(p.stdout.strip(), out, "the script must print the path")

        import zipfile

        with zipfile.ZipFile(out) as z:
            names = [n for n in z.namelist() if not n.endswith("/")]
        tracked = {ln for ln in git("ls-files").stdout.splitlines() if ln}
        self.assertTrue(names, "the zip is empty")
        for name in names:
            self.assertIn(name, tracked, f"{name} is not a tracked file")
        for junk in (".git/", "__pycache__/", "focus.log", "app.log"):
            self.assertFalse(any(n.startswith(junk) or n == junk for n in names),
                            f"the zip carries {junk}")


if __name__ == "__main__":
    unittest.main()
