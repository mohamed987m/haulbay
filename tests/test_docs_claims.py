"""Item 10 (and the working rules): the docs must not over-claim socket
security. Failing assertions first, then the README wording.
"""

import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
README = os.path.join(ROOT, "README.md")
# only the README is checked here
CHECKED_FILES = (README,)


def readme() -> str:
    with open(README) as f:
        return re.sub(r"\s+", " ", f.read())


class ReadmeClaimsTest(unittest.TestCase):
    def test_no_only_the_extension_can_open_the_socket_claim(self):
        text = readme()
        for stale in ("only process that can open it",
                      "only the extension can open",
                      "The only process"):
            self.assertNotIn(stale, text,
                             f"stale claim still present: {stale!r}")

    def test_socket_boundary_stated_plainly(self):
        text = readme()
        self.assertIn("readable only by your user account", text)
        self.assertIn("any program running as your user can connect", text)
        self.assertIn("0600", text)

    def test_no_untested_sandbox_support_claims(self):
        text = readme()
        self.assertNotIn("flatpak-spawn", text)
        self.assertNotIn("~/.var/app/org.mozilla.firefox", text)
        self.assertNotIn("~/snap/firefox", text)
        self.assertIn("UNVERIFIED", text)

    def test_chrome_by_hand_is_the_keyed_folder(self):
        # only the unpacked dist folder carries the test key
        # the app accepts (tools/build_extension.sh); the zip gets another id
        text = readme()
        self.assertIn("dist/haulbay-chromium-<version>/", text)
        self.assertIn("public test key", text)
        self.assertNotIn("from the release and unpack it", text)


class PublicFilesOnlyTest(unittest.TestCase):
    """Every file these checks open must be part of the
    public export (tools/public_excludes.txt), or the public CI breaks."""

    def test_checked_files_are_exported(self):
        import fnmatch

        with open(os.path.join(ROOT, "tools", "public_excludes.txt")) as f:
            patterns = [p.strip() for p in f if p.strip()]
        for path in CHECKED_FILES:
            rel = os.path.relpath(path, ROOT)
            hit = [p for p in patterns if fnmatch.fnmatch(rel, p)]
            self.assertEqual(hit, [], f"{rel} is excluded from the public export")


if __name__ == "__main__":
    unittest.main()
