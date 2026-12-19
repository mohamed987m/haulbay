"""The seam contract. Every `windows_overrides(globals(), "<module>",
names)` call at the end of a seam in app/platform/ names functions that
app/platform/windows/<module>.py really provides, and switching the seam to
Windows puts exactly those functions in place (checked on Linux by
pretending to be Windows for one call)."""

import ast
import importlib
import unittest
from pathlib import Path
from unittest import mock

import app.platform as platform_pkg

ROOT = Path(__file__).resolve().parent.parent


def contracts() -> dict:
    """{seam module: names} read from every windows_overrides call."""
    found = {}
    for path in sorted((ROOT / "app" / "platform").glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Call) and getattr(node.func, "id", "") == "windows_overrides"
                    and len(node.args) == 3):
                found[ast.literal_eval(node.args[1])] = ast.literal_eval(node.args[2])
    return found


class SeamContractTest(unittest.TestCase):
    def test_the_seams_name_what_the_windows_modules_provide(self):
        found = contracts()
        self.assertGreaterEqual(set(found), {"channel", "paths", "lock", "spawn", "autostart",
                                             "start_timer", "power", "register"})
        for module, names in found.items():
            impl = importlib.import_module(f"app.platform.windows.{module}")
            for name in names:
                self.assertTrue(callable(getattr(impl, name, None)), f"windows/{module}.py: {name}")

    def test_on_windows_the_seam_takes_the_windows_functions(self):
        for module, names in contracts().items():
            impl = importlib.import_module(f"app.platform.windows.{module}")
            namespace = {}
            with mock.patch.object(platform_pkg, "SYSTEM", "win32"):
                platform_pkg.windows_overrides(namespace, module, names)
            self.assertEqual(namespace, {n: getattr(impl, n) for n in names}, module)


if __name__ == "__main__":
    unittest.main()
