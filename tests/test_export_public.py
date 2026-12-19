"""tools/export_public.sh produces a scrubbed tree."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tests.platform_skips import linux_only  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


class ExportPublicTest(unittest.TestCase):
    @linux_only("tools/export_public.sh is a bash script run on Linux")
    def test_without_out_it_checks_and_never_points_at_a_deleted_tree(self):
        # it printed "cd <temp tree>" and then deleted it
        r = subprocess.run(["bash", str(ROOT / "tools" / "export_public.sh")],
                           capture_output=True, text=True, timeout=120,
                           cwd=str(ROOT))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("git init", r.stdout)
        self.assertIn("--out", r.stdout)

    @linux_only("tools/export_public.sh is a bash script run on Linux")
    def test_out_prints_the_publish_commands(self):
        import shutil
        out = Path(tempfile.mkdtemp(prefix="sg-export-cmds-")) / "public"
        self.addCleanup(lambda: shutil.rmtree(out.parent, ignore_errors=True))
        r = subprocess.run(["bash", str(ROOT / "tools" / "export_public.sh"), "--out", str(out)],
                           capture_output=True, text=True, timeout=300, cwd=str(ROOT))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("git init", r.stdout)
        self.assertIn("noreply.github.com", r.stdout)

    @linux_only("tools/export_public.sh is a bash script run on Linux")
    def test_out_refuses_a_folder_that_is_not_empty(self):
        # a second export kept files removed since the first
        import shutil
        out = Path(tempfile.mkdtemp(prefix="sg-export-full-"))
        self.addCleanup(lambda: shutil.rmtree(out, ignore_errors=True))
        (out / "left-over.md").write_text("old")
        r = subprocess.run(["bash", str(ROOT / "tools" / "export_public.sh"), "--out", str(out)],
                           capture_output=True, text=True, timeout=120, cwd=str(ROOT))
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("empty", r.stderr)

    @linux_only("tools/export_public.sh is a bash script run on Linux")
    def test_a_windows_home_path_stops_the_export(self):
        # Windows files (installer, scripts) must not carry the
        # user's folder either; built from pieces so this file passes the scan
        import shutil
        repo = Path(tempfile.mkdtemp(prefix="sg-export-win-"))
        self.addCleanup(lambda: shutil.rmtree(repo, ignore_errors=True))
        (repo / "tools").mkdir()
        for name in ("export_public.sh", "public_excludes.txt"):
            shutil.copy(ROOT / "tools" / name, repo / "tools" / name)
        (repo / "notes.txt").write_text("see " + "C:" + "\\Users\\" + "someone\\Videos\n")
        for args in (["init", "-q"], ["add", "-A"],
                     ["-c", "user.name=t", "-c", "user.email=t@example.invalid",
                      "commit", "-q", "-m", "t"]):
            subprocess.run(["git", "-C", str(repo), *args], check=True,
                           capture_output=True, timeout=60)
        r = subprocess.run(["bash", str(repo / "tools" / "export_public.sh")],
                           capture_output=True, text=True, timeout=120, cwd=str(repo))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("Windows home path", r.stderr)

    @linux_only("tools/export_public.sh is a bash script run on Linux")
    def test_a_private_note_stops_the_export(self):
        # planning labels and notes to the maintainer stay private; built
        # from pieces so this file passes the scan
        import shutil
        for note in ("the " + "owner's notes", "round " + "17 item 3", "see " + "docs/" + "PLAN.md",
                     "Clau" + "de", "HAND" + "OFF", "OWNER" + "_DECISIONS 8"):
            repo = Path(tempfile.mkdtemp(prefix="sg-export-note-"))
            self.addCleanup(lambda r=repo: shutil.rmtree(r, ignore_errors=True))
            (repo / "tools").mkdir()
            for name in ("export_public.sh", "public_excludes.txt"):
                shutil.copy(ROOT / "tools" / name, repo / "tools" / name)
            (repo / "notes.py").write_text("# " + note + "\n")
            for args in (["init", "-q"], ["add", "-A"],
                         ["-c", "user.name=t", "-c", "user.email=t@example.invalid",
                          "commit", "-q", "-m", "t"]):
                subprocess.run(["git", "-C", str(repo), *args], check=True,
                               capture_output=True, timeout=60)
            r = subprocess.run(["bash", str(repo / "tools" / "export_public.sh")],
                               capture_output=True, text=True, timeout=120, cwd=str(repo))
            self.assertEqual(r.returncode, 1, note + ": " + r.stdout + r.stderr)
            self.assertIn("private working note", r.stderr)

    @linux_only("tools/export_public.sh is a bash script run on Linux")
    def test_harmless_words_pass_the_note_scan(self):
        # "around 10" and a web page's docs/ address are not private notes
        import shutil
        repo = Path(tempfile.mkdtemp(prefix="sg-export-ok-"))
        self.addCleanup(lambda: shutil.rmtree(repo, ignore_errors=True))
        (repo / "tools").mkdir()
        for name in ("export_public.sh", "public_excludes.txt"):
            shutil.copy(ROOT / "tools" / name, repo / "tools" / name)
        (repo / "tests").mkdir()
        (repo / "notes.py").write_text("# wait around 10 s; see https://example.invalid/docs/Web\n")
        for args in (["init", "-q"], ["add", "-A"],
                     ["-c", "user.name=t", "-c", "user.email=t@example.invalid",
                      "commit", "-q", "-m", "t"]):
            subprocess.run(["git", "-C", str(repo), *args], check=True,
                           capture_output=True, timeout=60)
        r = subprocess.run(["bash", str(repo / "tools" / "export_public.sh")],
                           capture_output=True, text=True, timeout=120, cwd=str(repo))
        self.assertNotIn("private working note", r.stderr)
        self.assertNotIn("could not read", r.stderr)

    def test_export_excludes_briefs(self):
        # Run export and check the stage dir doesn't exist after (it's cleaned up)
        # Just verify the script mentions the right excludes
        excludes = (ROOT / "tools" / "public_excludes.txt").read_text()
        self.assertIn("docs/*", excludes)
        self.assertIn("AGENTS.md", excludes)

    def test_no_docs_file_goes_public(self):
        # no plan folder goes online; the public
        # copy is the code, the README and PRIVACY.md beside it
        import fnmatch

        patterns = [p.strip() for p in
                    (ROOT / "tools" / "public_excludes.txt").read_text().splitlines() if p.strip()]
        # the tree itself, not git: the Windows test copy has no git
        tracked = [p.relative_to(ROOT).as_posix() for p in (ROOT / "docs").rglob("*")
                   if p.is_file()]

        def excluded(path):
            return any(fnmatch.fnmatchcase(path, p) for p in patterns)

        public_docs = [f for f in tracked if f.startswith("docs/") and not excluded(f)]
        self.assertEqual(public_docs, [], "docs/ files would go online")
        for keep in ("README.md", "PRIVACY.md", "LICENSE"):
            self.assertFalse(excluded(keep), keep)


@linux_only("tools/export_public.sh is a bash script run on Linux")
class ExportFloorTest(unittest.TestCase):
    """Some test files are not exported, so the public
    tree needs its OWN tests/MIN_TESTS floor (computed by the export)."""

    def test_export_out_dir_keeps_the_tree_with_its_own_floor(self):
        import shutil

        out = Path(tempfile.mkdtemp(prefix="sg-export-out-")) / "public"
        self.addCleanup(lambda: shutil.rmtree(out.parent, ignore_errors=True))
        r = subprocess.run(["bash", str(ROOT / "tools" / "export_public.sh"),
                            "--out", str(out)],
                           capture_output=True, text=True, timeout=300, cwd=str(ROOT))
        self.assertEqual(r.returncode, 0, r.stderr[-1500:])
        self.assertTrue((out / "app" / "main.py").is_file())
        self.assertFalse((out / "AGENTS.md").exists())
        self.assertFalse((out / "tests" / "test_release_rename.py").exists())
        # the store packs stay private; the
        # privacy page beside the README goes online
        self.assertFalse((out / "extension" / "STORE.md").exists())
        self.assertFalse((out / "extension" / "STORE_chromium.md").exists())
        self.assertTrue((out / "PRIVACY.md").is_file())
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
        count = subprocess.run(
            [sys.executable, "-c",
             "import unittest; print(unittest.defaultTestLoader"
             ".discover('tests').countTestCases())"],
            capture_output=True, text=True, timeout=300, cwd=str(out), env=env)
        self.assertEqual(count.returncode, 0, count.stderr[-1500:])
        floor = int((out / "tests" / "MIN_TESTS").read_text().strip())
        self.assertEqual(floor, int(count.stdout.strip()))
        repo = subprocess.run(
            [sys.executable, "-c",
             "import unittest; print(unittest.defaultTestLoader"
             ".discover('tests').countTestCases())"],
            capture_output=True, text=True, timeout=300, cwd=str(ROOT), env=env)
        total = int(repo.stdout.strip())
        if (ROOT / "tests" / "test_release_rename.py").exists():
            self.assertLess(floor, total,
                            "excluded tests must not count in the public floor")
        else:  # this IS the public tree: nothing left to exclude
            self.assertEqual(floor, total)


if __name__ == "__main__":
    unittest.main()
