"""Three structure rules of the code layout, each
with a self-check that the scan really finds a violation.

1. Module size: no module in app/ above 600 lines, with no exception
   (the three that were bigger were split).
2. Dependency rule: the §2 table - which package may not import which.
3. Private access: no module reaches into another object's or module's
   underscore names, with no exception (the Job's runtime
   fields were made public; they were the one allowance, inside app/core).
"""

import ast
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_static_checks import imported_modules  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent

MODULE_LIMIT = 600

# package -> what it must not import
MUST_NOT = {
    "platform": ("app.privacy", "app.store", "app.hls", "app.media", "app.core",
                 "app.ipc", "app.ui", "app.browser", "app.cli", "PySide6"),
    "privacy": ("app.platform", "app.store", "app.hls", "app.media", "app.core",
                "app.ipc", "app.ui", "app.browser", "app.cli", "PySide6"),
    "store": ("app.ui", "app.ipc", "app.hls", "PySide6"),
    "hls": ("app.core", "app.store", "app.ui", "app.ipc", "PySide6"),
    "media": ("app.core", "app.store", "app.ui", "app.ipc", "PySide6"),
    "core": ("app.ui", "app.ipc", "PySide6"),
    "ipc": ("app.ui", "PySide6"),
    "browser": ("app.core", "app.ui", "PySide6"),
    "ui": ("app.hls", "app.media", "app.store", "requests"),
    # later packages
    "files": ("app.core", "app.store", "app.ui", "app.ipc", "app.hls", "PySide6"),
    "dash": ("app.core", "app.store", "app.ui", "app.ipc", "app.hls", "app.files", "PySide6"),
}

# documented standard-library names that happen to start with "_"
STDLIB_PRIVATE_OK = {("os", "_exit")}


def oversized(app: Path, limit=MODULE_LIMIT) -> list[str]:
    found = []
    for path in sorted(app.rglob("*.py")):
        rel = path.relative_to(app.parent).as_posix()
        lines = len(path.read_text(encoding="utf-8").splitlines())
        if lines > limit:
            found.append(f"{rel}: {lines} lines (limit {limit})")
    return found


def dependency_violations(app: Path, rules=MUST_NOT) -> list[str]:
    found = []
    for pkg, forbidden in rules.items():
        folder = app / pkg
        if not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.py")):
            for mod in sorted(imported_modules(path, f"app.{pkg}")):
                if any(mod == bad or mod.startswith(bad + ".") for bad in forbidden):
                    found.append(f"app/{pkg}/{path.name}: {mod}")
    return found


def _private(name: str) -> bool:
    return name.startswith("_") and not name.startswith("__")


def private_accesses(app: Path) -> list[str]:
    found = []
    for path in sorted(app.rglob("*.py")):
        rel = path.relative_to(app.parent).as_posix()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Attribute) and _private(node.attr):
                base = node.value
                if isinstance(base, ast.Name) and base.id in ("self", "cls"):
                    continue
                if isinstance(base, ast.Call) and getattr(base.func, "id", "") == "super":
                    continue
                if isinstance(base, ast.Name) and (base.id, node.attr) in STDLIB_PRIVATE_OK:
                    continue
                found.append(f"{rel}:{node.lineno}: {ast.unparse(node)}")
            elif isinstance(node, ast.ImportFrom):
                for alias in node.names:
                    if _private(alias.name):
                        found.append(f"{rel}:{node.lineno}: import {alias.name}")
    return found


class ModuleSizeTest(unittest.TestCase):
    def test_no_module_is_too_big(self):
        self.assertEqual(oversized(ROOT / "app"), [])

    def test_the_scan_finds_a_big_module(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp, "app")
            (app / "core").mkdir(parents=True)
            (app / "core" / "big.py").write_text("x = 1\n" * 601)
            (app / "core" / "fits.py").write_text("x = 1\n" * 600)
            self.assertEqual(oversized(app), ["app/core/big.py: 601 lines (limit 600)"])


class DependencyRuleTest(unittest.TestCase):
    def test_every_package_keeps_to_the_table(self):
        self.assertEqual(dependency_violations(ROOT / "app"), [])

    def test_the_scan_finds_a_forbidden_import(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp, "app")
            for pkg in ("ui", "store", "privacy"):
                (app / pkg).mkdir(parents=True)
            (app / "ui" / "w.py").write_text("import requests\nfrom ..hls import fetch\n")
            (app / "store" / "s.py").write_text("from ..core import states\n")
            (app / "privacy" / "p.py").write_text("def f():\n    from ..platform import paths\n")
            self.assertEqual(dependency_violations(app),
                             ["app/privacy/p.py: app.platform", "app/privacy/p.py: app.platform.paths",
                              "app/ui/w.py: app.hls", "app/ui/w.py: app.hls.fetch",
                              "app/ui/w.py: requests"])


class PrivateAccessTest(unittest.TestCase):
    def test_no_module_reaches_into_another_ones_underscore_names(self):
        self.assertEqual(private_accesses(ROOT / "app"), [])

    def test_the_scan_finds_a_private_access(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp, "app")
            for pkg in ("core", "ui"):
                (app / pkg).mkdir(parents=True)
            u = "_"   # the samples are built, so the tests' own counter skips them
            (app / "core" / "job.py").write_text(f"class Job:\n    {u}flag: int = 0\n")
            (app / "core" / "engine.py").write_text(
                f"def f(job):\n    job.{u}flag = 1\n    return job.{u}flag, other.{u}other\n")
            (app / "ui" / "w.py").write_text(
                f"from ..core.engine import {u}helper\nimport os\n"
                f"def g(app, job):\n    os.{u}exit(0)\n    return app.{u}waiting, job.{u}flag\n")
            self.assertEqual(private_accesses(app), [
                f"app/core/engine.py:2: job.{u}flag",
                f"app/core/engine.py:3: job.{u}flag",
                f"app/core/engine.py:3: other.{u}other",
                f"app/ui/w.py:1: import {u}helper",
                f"app/ui/w.py:5: app.{u}waiting",
                f"app/ui/w.py:5: job.{u}flag",
            ])


if __name__ == "__main__":
    unittest.main()
