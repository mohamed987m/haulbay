"""Permanent add-on build and version helpers."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tests.platform_skips import linux_only  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "extension" / "manifest.json"
BUILD = ROOT / "tools" / "build_extension.sh"
BUMP = ROOT / "tools" / "bump_version.py"


def current_version():
    return json.loads(MANIFEST.read_text())["version"]


class ExtensionBuildTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="haulbay-build-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.dist = self.tmp / "dist"
        self.releases = self.tmp / "RELEASES.md"
        self.releases.write_text("# Releases\n\n## Published\n\n_None yet._\n")
        self.env = dict(os.environ)
        self.env["HAULBAY_DIST"] = str(self.dist)
        self.env["HAULBAY_RELEASES"] = str(self.releases)
        self.env["WEB_EXT"] = str(self._fake_web_ext(0))

    def _fake_web_ext(self, code):
        path = self.tmp / f"fake-web-ext-{code}"
        path.write_text("#!/bin/sh\n"
                        f"echo \"fake web-ext $*\" >&2\n"
                        f"exit {code}\n")
        path.chmod(0o755)
        return path

    def _run_build(self):
        return subprocess.run(
            ["bash", str(BUILD)], cwd=str(ROOT), env=self.env,
            capture_output=True, text=True, timeout=60)

    @linux_only("the add-on build is a shell script with shell fakes")
    def test_build_creates_versioned_zip_with_manifest_at_root(self):
        r = self._run_build()
        self.assertEqual(r.returncode, 0, r.stderr)
        out = self.dist / f"haulbay-{current_version()}.zip"
        self.assertTrue(out.is_file(), r.stdout + r.stderr)
        with zipfile.ZipFile(out) as z:
            names = z.namelist()
        self.assertIn("manifest.json", names)
        self.assertIn("js/state.js", names)
        self.assertIn("content.js", names)
        self.assertNotIn("STORE.md", names)
        self.assertNotIn("STORE_chromium.md", names)     # the Chrome-family pack
        self.assertFalse(any(n.startswith("../") or n.startswith("/")
                             for n in names))

    @linux_only("the add-on build is a shell script with shell fakes")
    def test_build_refuses_an_already_published_version(self):
        version = current_version()
        self.releases.write_text(
            "# Releases\n\n## Published\n\n"
            f"- {version} - signed and published.\n\n## Candidates\n\n- 9.9.9 - x\n")
        r = self._run_build()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("already published", r.stderr)
        self.assertFalse((self.dist / f"haulbay-{version}.zip").exists())

    @linux_only("the add-on build is a shell script with shell fakes")
    def test_lint_error_aborts_build(self):
        self.env["WEB_EXT"] = str(self._fake_web_ext(1))
        r = self._run_build()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("lint", r.stderr.lower())
        self.assertFalse(self.dist.exists())

    @linux_only("the add-on build is a shell script with shell fakes")
    def test_build_names_the_zips_by_the_addon_version_when_the_app_differs(self):
        """The build no longer dies when app and
        add-on differ; the zips and the RELEASES.md ledger use the add-on's."""
        root = self.tmp / "copy"
        (root / "tools").mkdir(parents=True)
        (root / "app").mkdir()
        for name in ("build_extension.sh", "bump_version.py", "chrome_install_guide.txt"):
            shutil.copy2(ROOT / "tools" / name, root / "tools" / name)
        shutil.copytree(ROOT / "extension", root / "extension")
        for rel in ("manifest.json", "chromium/manifest.json"):
            path = root / "extension" / rel
            path.write_text(json.dumps(dict(json.loads(path.read_text()), version="7.7.7")))
        (root / "app" / "__init__.py").write_text('__version__ = "0.8.2"\n')
        build = ["bash", str(root / "tools" / "build_extension.sh")]
        # the ledger names the app's version: no matter, it is the add-on's ledger
        self.releases.write_text("# Releases\n\n## Published\n\n- 0.8.2 - x\n")
        r = subprocess.run(build, env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(sorted(p.name for p in self.dist.glob("*.zip")),
                         ["haulbay-7.7.7.zip", "haulbay-chrome-7.7.7.zip", "haulbay-chromium-7.7.7.zip"])
        with zipfile.ZipFile(self.dist / "haulbay-7.7.7.zip") as z:
            self.assertEqual(json.loads(z.read("manifest.json"))["version"], "7.7.7")
        # the add-on's own published version is still refused
        self.releases.write_text("# Releases\n\n## Published\n\n- 7.7.7 - x\n")
        r = subprocess.run(build, env=self.env, capture_output=True, text=True, timeout=60)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("7.7.7 is already published", r.stderr)

    @linux_only("the add-on build is a shell script with shell fakes")
    def test_build_makes_a_chromium_zip_and_leaves_firefox_zip_as_it_was(self):
        """A second, Manifest V3 zip and an unpacked folder;
        the Firefox zip never carries the Chromium-only files."""
        r = self._run_build()
        self.assertEqual(r.returncode, 0, r.stderr)
        v = current_version()
        with zipfile.ZipFile(self.dist / f"haulbay-{v}.zip") as z:
            firefox = z.namelist()
            self.assertEqual(json.loads(z.read("manifest.json"))["manifest_version"], 2)
        self.assertFalse([n for n in firefox if n.startswith("chromium/") or n == "worker.js"])
        out = self.dist / f"haulbay-chromium-{v}.zip"
        self.assertTrue((self.dist / f"haulbay-chromium-{v}.zip.sha256").is_file())
        with zipfile.ZipFile(out) as z:
            names = z.namelist()
            m = json.loads(z.read("manifest.json"))
        self.assertEqual(m["manifest_version"], 3)
        for name in ("worker.js", "js/state.js", "content.js", "popup/popup.html"):
            self.assertIn(name, names)
        self.assertNotIn("STORE.md", names)
        self.assertNotIn("STORE_chromium.md", names)     # the Chrome-family pack
        self.assertFalse([n for n in names if n.startswith("chromium/")])
        # plus its start file and the one-time notice; Firefox never gets it
        self.assertEqual(sorted(firefox + ["worker.js", "consent/consent.html", "consent/consent.js"]),
                         sorted(names))
        self.assertFalse([n for n in firefox if n.startswith("consent/")])
        folder = self.dist / f"haulbay-chromium-{v}"
        self.assertEqual(sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*")
                                if p.is_file()), sorted(names))

    @linux_only("the add-on build is a shell script with shell fakes")
    def test_the_public_key_goes_only_into_the_unpacked_test_folder(self):
        """The local test key gives a local test copy a
        fixed id; it goes into the unpacked folder's manifest only, never
        into a zip (the store refuses a key in an upload). The folder's note
        and the key file itself go into no zip either."""
        ext = self.tmp / "extension"
        shutil.copytree(ROOT / "extension", ext)
        (ext / "chromium" / "public_key.txt").write_text("TESTKEYONLY0123\n")
        self.env["HAULBAY_EXT"] = str(ext)
        r = self._run_build()
        self.assertEqual(r.returncode, 0, r.stderr)
        v = current_version()
        folder = self.dist / f"haulbay-chromium-{v}"
        self.assertEqual(json.loads((folder / "manifest.json").read_text())["key"], "TESTKEYONLY0123")
        self.assertFalse((folder / "public_key.txt").exists())
        for zname in (f"haulbay-chromium-{v}.zip", f"haulbay-{v}.zip"):
            with zipfile.ZipFile(self.dist / zname) as z:
                names = z.namelist()
                self.assertNotIn("public_key.txt", names)
                self.assertNotIn("README.md", names)
                self.assertNotIn("chromium/README.md", names)
                self.assertNotIn("key", json.loads(z.read("manifest.json")))

    @linux_only("the add-on build is a shell script with shell fakes")
    def test_build_makes_a_ready_chrome_zip_with_the_folder_and_a_guide(self):
        """The website downloads a ready Chrome
        package: one zip holding the install guide and the folder Chrome
        loads (the unpacked test folder, with the test key)."""
        r = self._run_build()
        self.assertEqual(r.returncode, 0, r.stderr)
        v = current_version()
        top = f"haulbay-chrome-{v}"
        out = self.dist / f"{top}.zip"
        self.assertTrue((self.dist / f"{top}.zip.sha256").is_file())
        folder = self.dist / f"haulbay-chromium-{v}"
        with zipfile.ZipFile(out) as z:
            names = z.namelist()
            guide = z.read("HOW-TO-INSTALL.txt").decode()
            manifest = json.loads(z.read(f"{top}/manifest.json"))
        self.assertEqual(sorted(n for n in names if n != "HOW-TO-INSTALL.txt"),
                         sorted(f"{top}/" + p.relative_to(folder).as_posix()
                                for p in folder.rglob("*") if p.is_file()))
        self.assertEqual(manifest, json.loads((folder / "manifest.json").read_text()))
        self.assertIn("key", manifest)
        for step in ("chrome://extensions", "Developer mode", "Load unpacked", top, "Allow"):
            self.assertIn(step, guide)

    @linux_only("the add-on build is a shell script with shell fakes")
    def test_chrome_only_builds_the_ready_zip_even_for_a_published_version(self):
        """The Chrome package is not on addons.mozilla.org, so an app release
        whose add-on version is already published still gets it; nothing
        meant for a store is made."""
        v = current_version()
        ext = self.tmp / "extension"
        shutil.copytree(ROOT / "extension", ext)
        (ext / "chromium" / "public_key.txt").write_text("TESTKEYONLY0123\n")
        self.env["HAULBAY_EXT"] = str(ext)
        self.releases.write_text(f"# Releases\n\n## Published\n\n- {v} - uploaded\n")
        self.dist.mkdir()
        (self.dist / f"haulbay-{v}.zip").write_bytes(b"the zip sent to the store")  # left alone
        build = ["bash", str(BUILD), "--chrome-only"]
        r = subprocess.run(build, cwd=str(ROOT), env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(sorted(p.name for p in self.dist.glob("*.zip*")),
                         [f"haulbay-{v}.zip", f"haulbay-chrome-{v}.zip", f"haulbay-chrome-{v}.zip.sha256"])
        self.assertEqual((self.dist / f"haulbay-{v}.zip").read_bytes(), b"the zip sent to the store")
        with zipfile.ZipFile(self.dist / f"haulbay-chrome-{v}.zip") as z:
            self.assertEqual(json.loads(z.read(f"haulbay-chrome-{v}/manifest.json"))["key"],
                             "TESTKEYONLY0123")
        self.assertIn("is already published", self._run_build().stderr)
        r = subprocess.run(build[:2] + ["--chrome-onyl"], cwd=str(ROOT), env=self.env,
                           capture_output=True, text=True, timeout=60)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("unknown option", r.stderr)

    def test_the_chromium_folder_says_which_folder_loads(self):
        # a 0.8.0 test: extension/chromium itself cannot be loaded
        note = (ROOT / "extension" / "chromium" / "README.md").read_text()
        self.assertIn("dist/haulbay-chromium-", note)
        self.assertIn("tools/build_extension.sh", note)

    @linux_only("the add-on build is a shell script with shell fakes")
    def test_build_refuses_without_the_chromium_manifest(self):
        """Reviewer finding: without chromium/manifest.json the Chromium zip
        would carry Firefox's MV2 manifest; the build stops instead."""
        ext = self.tmp / "extension"
        shutil.copytree(ROOT / "extension", ext)
        (ext / "chromium" / "manifest.json").unlink()
        self.env["HAULBAY_EXT"] = str(ext)
        r = self._run_build()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("chromium/manifest.json", r.stderr)
        self.assertFalse(list(self.dist.glob("haulbay-chromium-*")) if self.dist.exists() else [])

    # the app and the add-on keep
    # their own versions; --app (the default) moves app/__init__.py only,
    # --addon moves both manifests only. Replaces the lockstep bump tests.
    def _repo(self, app="0.8.1", addon="0.8.1", chromium="same"):
        root = Path(tempfile.mkdtemp(prefix="repo-", dir=self.tmp))
        (root / "extension" / "chromium").mkdir(parents=True)
        (root / "app").mkdir()
        manifest = json.loads(MANIFEST.read_text())
        (root / "extension" / "manifest.json").write_text(json.dumps(dict(manifest, version=addon)))
        cm = json.loads((ROOT / "extension" / "chromium" / "manifest.json").read_text())
        (root / "extension" / "chromium" / "manifest.json").write_text(
            json.dumps(dict(cm, version=addon if chromium == "same" else chromium)))
        (root / "app" / "__init__.py").write_text(f'__version__ = "{app}"\n\n# keep me\n')
        return root

    def _bump(self, root, *args):
        return subprocess.run([sys.executable, str(BUMP), "--root", str(root), *args],
                              capture_output=True, text=True, timeout=30)

    def _versions(self, root):
        ext = root / "extension"
        return (json.loads((ext / "manifest.json").read_text())["version"],
                json.loads((ext / "chromium" / "manifest.json").read_text())["version"],
                (root / "app" / "__init__.py").read_text())

    def test_bump_app_moves_only_the_app(self):
        root = self._repo()
        r = self._bump(root, "--app", "--set", "9.8.7")
        self.assertEqual(r.returncode, 0, r.stderr)
        firefox, chromium, init = self._versions(root)
        self.assertEqual((firefox, chromium), ("0.8.1", "0.8.1"))
        self.assertIn('__version__ = "9.8.7"\n\n# keep me', init)
        self.assertIn("app 0.8.1 -> 9.8.7", r.stdout)

    def test_bump_without_a_side_moves_only_the_app(self):
        root = self._repo()
        r = self._bump(root, "--part", "patch")
        self.assertEqual(r.returncode, 0, r.stderr)
        firefox, chromium, init = self._versions(root)
        self.assertEqual((firefox, chromium), ("0.8.1", "0.8.1"))
        self.assertIn('__version__ = "0.8.2"', init)
        self.assertIn("app 0.8.1 -> 0.8.2", r.stdout)
        self.assertIn("add-on stays 0.8.1", r.stdout)

    def test_bump_addon_moves_both_manifests_and_never_the_app(self):
        root = self._repo(app="0.8.2")
        r = self._bump(root, "--addon", "--set", "9.8.7")
        self.assertEqual(r.returncode, 0, r.stderr)
        firefox, chromium, init = self._versions(root)
        self.assertEqual((firefox, chromium), ("9.8.7", "9.8.7"))
        self.assertIn('__version__ = "0.8.2"', init)
        self.assertIn("add-on 0.8.1 -> 9.8.7", r.stdout)

    def test_part_counts_from_the_chosen_side(self):
        root = self._repo(app="0.9.0", addon="0.8.1")
        r = self._bump(root, "--addon", "--part", "patch")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self._versions(root)[:2], ("0.8.2", "0.8.2"))
        r = self._bump(root, "--app", "--set", "0.9.0")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("already 0.9.0", r.stderr)
        r = self._bump(root, "--addon", "--set", "0.8.2")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("add-on version is already 0.8.2", r.stderr)

    def test_dry_run_writes_nothing(self):
        root = self._repo()
        before = self._versions(root)
        for side in ("--app", "--addon"):
            with self.subTest(side=side):
                r = self._bump(root, side, "--set", "9.8.7", "--dry-run")
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn("-> 9.8.7", r.stdout)
                self.assertIn("(dry run)", r.stdout)
                self.assertEqual(self._versions(root), before)

    def test_check_passes_when_app_and_addon_differ(self):
        """Replaces test_bump_refuses_mismatched_versions: a different app and
        add-on version is the normal case now."""
        root = self._repo(app="0.8.2", addon="0.8.1")
        r = self._bump(root, "--check")
        self.assertEqual((r.returncode, r.stdout), (0, "0.8.2\n"), r.stderr)
        r = self._bump(root, "--check", "--addon")
        self.assertEqual((r.returncode, r.stdout), (0, "0.8.1\n"), r.stderr)

    def test_check_refuses_manifests_that_disagree(self):
        """The Firefox and Chrome-family manifests are one add-on version."""
        root = self._repo(chromium="1.0.0")
        before = self._versions(root)
        for args in (("--check",), ("--app", "--set", "0.9.0"), ("--addon", "--set", "0.9.0")):
            with self.subTest(args=args):
                r = self._bump(root, *args)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("must match", r.stderr)
                self.assertEqual(self._versions(root), before)

    def test_bump_rejects_an_invalid_version(self):
        root = self._repo()
        for args in (("--app", "--set", "1.2"), ("--addon", "--set", "1.2")):
            with self.subTest(args=args):
                r = self._bump(root, *args)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("MAJOR.MINOR.PATCH", r.stderr)
        for app, addon in (("0.8", "0.8.1"), ("0.8.1", "0.8")):
            with self.subTest(app=app, addon=addon):
                r = self._bump(self._repo(app=app, addon=addon), "--check")
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("MAJOR.MINOR.PATCH", r.stderr)


if __name__ == "__main__":
    unittest.main()
