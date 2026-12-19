"""Tests never replace the app's path functions; they use the
one restorable seam (app.platform.paths.use_paths via tests/helpers.sandbox_paths,
or XDG_* environment variables for subprocesses)."""

import os
import re
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
NAMES = r"(?:cache_dir|db_path|settings_path|state_dir|config_dir|socket_path)"
# the settings stay in app.config for a while, so its spellings stay rejected;
# the path functions now live in app.platform.paths
MODULE = (r"(?:_?cfg|config|app\.config|_?paths|app_paths|"
          r"app\.platform\.paths)")
PATTERNS = [
    re.compile(rf"\b{MODULE}\.{NAMES}\s*=(?!=)"),
    re.compile(rf"patch\.object\(\s*{MODULE}\s*,\s*['\"]{NAMES}['\"]"),
    re.compile(rf"setattr\(\s*{MODULE}\s*,\s*['\"]{NAMES}['\"]"),
    re.compile(rf"patch\(\s*['\"]app\.(?:config|platform\.paths)\.{NAMES}['\"]"),
]


def offenders(root: Path = TESTS) -> list[str]:
    found = []
    for path in sorted(root.rglob("*.py")):
        if path.name in ("helpers.py", "test_paths_guard.py"):
            continue   # the seam itself, and this file's patterns
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if any(p.search(line) for p in PATTERNS):
                found.append(f"{path.relative_to(root)}:{n}: {line.strip()}")
    return found


class NoPathMonkeypatchingTest(unittest.TestCase):
    def test_no_test_replaces_a_path_function(self):
        self.assertEqual(offenders(), [])

    def test_the_guard_recognises_every_spelling(self):
        samples = [
            "cfg.cache_dir = lambda: work",
            "_cfg.db_path = lambda: p",
            "config.settings_path = lambda: x",
            "app.config.state_dir = lambda: x",
            'mock.patch.object(cfg, "socket_path", return_value=x)',
            'setattr(cfg, "config_dir", f)',
            'mock.patch("app.config.cache_dir", f)',
            "paths.cache_dir = lambda: work",
            "app_paths.db_path = lambda: p",
            "app.platform.paths.state_dir = lambda: x",
            'mock.patch.object(paths, "socket_path", return_value=x)',
            'setattr(paths, "config_dir", f)',
            'mock.patch("app.platform.paths.cache_dir", f)',
        ]
        for line in samples:
            with self.subTest(line=line):
                self.assertTrue(any(p.search(line) for p in PATTERNS), line)
        for line in ("if cfg.cache_dir() == x:", "paths = cfg.current_paths()",
                     "self.assertEqual(cfg.db_path(), db)",
                     "if paths.cache_dir() == x:",
                     "self.assertEqual(app_paths.db_path(), db)"):
            self.assertFalse(any(p.search(line) for p in PATTERNS), line)


if __name__ == "__main__":
    unittest.main()
