"""app/ and tools/ stay free of pyflakes findings
(dead code, unused imports, undefined names); verify.sh enforces the same."""

import re
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class PyflakesCleanTest(unittest.TestCase):
    def test_pyflakes_clean(self):
        p = subprocess.run([sys.executable, "-m", "pyflakes", "app", "tools"],
                           capture_output=True, text=True, timeout=120,
                           cwd=str(ROOT))
        self.assertNotIn("No module named pyflakes", p.stderr,
                         "pyflakes missing (pip install pyflakes)")
        self.assertEqual(p.stdout + p.stderr, "", "pyflakes findings")
        self.assertEqual(p.returncode, 0)


class DeadCaptureExpiryCodeTest(unittest.TestCase):
    """Captures stopped expiring; the old
    expiry machinery must not linger in the code."""

    NAMES = ("CAPTURE_KEEP_SECONDS", "_keep_capture", "_expire_capture",
             "expire_captures", "_capture_deadline", "_capture_timer")

    def test_capture_expiry_code_is_gone(self):
        found = []
        for path in (ROOT / "app").rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            found += [f"{path.name}: {name}" for name in self.NAMES if name in text]
        self.assertEqual(found, [])


class RemovedNamesStayRemovedTest(unittest.TestCase):
    """Code with zero callers was deleted; it must not come
    back. Each pattern is a specific spelling that would match if it did."""

    PATTERNS = (
        r"class Assembled\b", r"class ResumeIdentity\b",
        r"def now\(", r"\bVOLATILE_PARAMS\b", r"\bstrip_url_query\b",
        r"def strip_query\b", r"def set_keep\b", r"\berror_message\b",
        r"\b_redetect_wait\b", r"\b_redetect_nonce\b",
        r"\brestart_redetect\b", r"def log_tail\b", r"\b_pid_alive\b",
        r"\bstream\.(key|variants)\b", r"\bresource_type\b",
        r"\bresourceType\b", r"""\.get\("(kind|label)"\)""",
    )

    @staticmethod
    def _scan(texts, patterns):
        found = []
        for name, text in texts:
            found += [f"{name}: {pat}" for pat in patterns
                      if re.search(pat, text)]
        return found

    def test_removed_names_stay_removed(self):
        texts = [(p.name, p.read_text(encoding="utf-8"))
                 for p in (ROOT / "app").rglob("*.py")]
        self.assertEqual(self._scan(texts, self.PATTERNS), [])

    def test_scan_catches_a_returned_name(self):
        texts = [("x.py", "def strip_query(u):\n    pass\n"),
                 ("y.py", "self._redetect_nonce = None\n"),
                 ("z.py", "ok = 1\n")]
        found = self._scan(texts, self.PATTERNS)
        self.assertEqual(len(found), 2)


class UserWordingTest(unittest.TestCase):
    """Plain, accurate wording in user-facing text and
    the comments people read."""

    def _text(self, rel):
        return (ROOT / rel).read_text(encoding="utf-8")

    def test_error_box_asks_to_attach_the_log(self):
        text = self._text("app/ui/main_window.py")
        self.assertNotIn("send that log file to the reviewer", text)
        self.assertIn("attach the log file when you report the problem", text)

    def test_main_names_the_real_log_file(self):
        self.assertNotIn("app.log", self._text("app/main.py"))

    def test_on_demand_note_is_one_plain_sentence(self):
        text = self._text("app/ui/settings.py")
        self.assertNotIn("no automatic processes", text)
        self.assertIn("Switch this off if you do not want Haulbay started "
                      "automatically.", text)

    def test_install_wrapper_comment_matches_the_support_facts(self):
        text = self._text("install.sh")
        self.assertNotIn("Sandboxed Firefox builds (Snap,\n# Flatpak) are not supported",
                         text)
        self.assertIn("Snap Firefox is verified on one machine", text)
        self.assertIn("Flatpak Firefox is not verified", text)


class NoRetryButtonTest(unittest.TestCase):
    """There is no Retry button (the action is Continue), so
    no message may send the user to one."""

    def test_no_message_names_a_retry_button(self):
        pattern = re.compile(r'(click|try) Retry|Retry or Re-detect|"Retry later')
        hits = [f"{p.relative_to(ROOT)}:{no}"
                for p in sorted((ROOT / "app").rglob("*.py"))
                for no, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1)
                if pattern.search(line)]
        self.assertEqual(hits, [])


# `obj._name` where obj is anything but the test's own `self` / `cls` (a
# dotted chain such as `self.window._x` counts); dunders are not counted.
PRIVATE_ACCESS = re.compile(
    r"(?<![\w.])((?:[A-Za-z_]\w*\.)*[A-Za-z_]\w*)\._([A-Za-z]\w*)\b")


def private_accesses(tests_dir: Path) -> list[str]:
    """Every private-name access of app objects in tests/test_*.py. The
    helpers' own definitions (tests/helpers.py, tests/fixtures/) and this
    checker's own samples are not scanned; `getattr(obj, "_x")` is not seen."""
    hits = []
    for path in sorted(tests_dir.glob("test_*.py")):
        if path.name == Path(__file__).name:
            continue
        for no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            for m in PRIVATE_ACCESS.finditer(line):
                if m.group(1) not in ("self", "cls"):
                    hits.append(f"{path.name}:{no}: {m.group(0)}")
    return hits


class PrivateAccessBudgetTest(unittest.TestCase):
    """Tests may not reach into more
    private names than the baseline in tests/PRIVATE_ACCESS_BASELINE. Lower
    the baseline when a slice removes some; never raise it."""

    def test_private_access_budget(self):
        baseline = int((ROOT / "tests" / "PRIVATE_ACCESS_BASELINE")
                       .read_text(encoding="utf-8").strip())
        hits = private_accesses(ROOT / "tests")
        self.assertLessEqual(len(hits), baseline,
                             "new private accesses in tests:\n" + "\n".join(hits))

    def test_counter_recognises_each_spelling(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "test_x.py").write_text(
                "engine._jobs[1] = job\n"
                "self.app.engine._row(job)\n"
                "self._helper()\n"            # the test's own helper
                "cls._shared\n"
                "obj.__dict__\n"              # dunder
                "x = a.b_c\n", encoding="utf-8")
            Path(tmp, "helpers.py").write_text("engine._jobs\n", encoding="utf-8")
            self.assertEqual(private_accesses(Path(tmp)),
                             ["test_x.py:1: engine._jobs",
                              "test_x.py:2: self.app.engine._row"])


# app/platform is the one documented exception: a script start of
# app/native_host.py would let it hide the stdlib module, so the host drops
# its own folder from sys.path.
STDLIB_NAME_ALLOWED = {"app/platform"}


def stdlib_named_modules(app_dir: Path) -> list[str]:
    """Modules and packages under app/ (at any depth) whose name is also a
    standard-library module name, e.g. app/inspect.py or app/media/inspect.py.
    Such a name can hide the stdlib module when a folder of app/ is on
    sys.path (a script start puts the script's own folder first)."""
    found = []
    base = app_dir.parent
    for path in sorted(app_dir.rglob("*")):
        if "__pycache__" in path.parts:
            continue
        if path.is_dir():
            name = path.name
        elif path.suffix == ".py" and path.stem not in ("__init__", "__main__"):
            name = path.stem
        else:
            continue
        rel = path.relative_to(base).with_suffix("").as_posix()
        if name in sys.stdlib_module_names and rel not in STDLIB_NAME_ALLOWED:
            found.append(rel)
    return found


class StdlibNameGuardTest(unittest.TestCase):
    """No module or package of the app shadows a
    standard-library module, except the documented app/platform."""

    def test_no_app_module_has_a_stdlib_name(self):
        self.assertEqual(stdlib_named_modules(ROOT / "app"), [])

    def test_guard_recognises_a_stdlib_name(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp, "app")
            (app / "media").mkdir(parents=True)
            (app / "platform").mkdir()
            (app / "json.py").write_text("")
            (app / "media" / "inspect.py").write_text("")
            (app / "media" / "tools.py").write_text("")
            (app / "email").mkdir()
            (app / "__init__.py").write_text("")
            self.assertEqual(stdlib_named_modules(app),
                             ["app/email", "app/json", "app/media/inspect"])


# the layer rule: hls and media are
# transport and tools; they never reach up into the app
FORBIDDEN_FOR_TRANSPORT = ("app.core", "app.store", "app.ui", "app.ipc",
                           "app.context")


def imported_modules(path: Path, package: str) -> set[str]:
    """Absolute names of every module a file imports (also inside functions;
    relative imports resolved against `package`)."""
    import ast

    tree = ast.parse(path.read_text(encoding="utf-8"))
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package.split(".")[: len(package.split(".")) - node.level + 1]
                mod = ".".join(base + ([node.module] if node.module else []))
            else:
                mod = node.module or ""
            out.add(mod)
            out.update(f"{mod}.{alias.name}" for alias in node.names)
    return out


def transport_violations(app_dir: Path) -> list[str]:
    found = []
    for pkg in ("hls", "media"):
        for path in sorted((app_dir / pkg).glob("*.py")):
            for mod in sorted(imported_modules(path, f"app.{pkg}")):
                if any(mod == bad or mod.startswith(bad + ".")
                       for bad in FORBIDDEN_FOR_TRANSPORT):
                    found.append(f"app/{pkg}/{path.name}: {mod}")
    return found


# the layer rule for the later packages
LAYER_RULES = {
    "core": ("app.ui", "app.ipc", "PySide6"),
    "ipc": ("app.ui", "PySide6"),
}


def layer_violations(app_dir: Path) -> list[str]:
    found = []
    for pkg, forbidden in LAYER_RULES.items():
        for path in sorted((app_dir / pkg).glob("*.py")):
            for mod in sorted(imported_modules(path, f"app.{pkg}")):
                if any(mod == bad or mod.startswith(bad + ".") for bad in forbidden):
                    found.append(f"app/{pkg}/{path.name}: {mod}")
    return found


class LayerDependencyTest(unittest.TestCase):
    def test_core_and_ipc_import_no_ui_and_no_qt(self):
        self.assertEqual(layer_violations(ROOT / "app"), [])

    def test_the_check_finds_a_qt_import_in_ipc(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp, "app")
            (app / "ipc").mkdir(parents=True)
            (app / "core").mkdir()
            (app / "ipc" / "x.py").write_text("from PySide6.QtCore import QObject\n")
            (app / "core" / "y.py").write_text("from ..ui import bridge\n")
            self.assertEqual(layer_violations(app),
                             ["app/core/y.py: app.ui", "app/core/y.py: app.ui.bridge",
                              "app/ipc/x.py: PySide6.QtCore",
                              "app/ipc/x.py: PySide6.QtCore.QObject"])


class TransportDependencyTest(unittest.TestCase):
    def test_hls_and_media_do_not_import_core_store_ui_or_ipc(self):
        self.assertEqual(transport_violations(ROOT / "app"), [])

    def test_the_check_sees_relative_absolute_and_late_imports(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp, "app")
            (app / "hls").mkdir(parents=True)
            (app / "media").mkdir()
            (app / "hls" / "a.py").write_text("from ..store import links\n")
            (app / "hls" / "b.py").write_text("def f():\n    import app.ui.dialogs\n")
            (app / "media" / "c.py").write_text("from .. import context\nimport os\n")
            (app / "media" / "d.py").write_text("from ..privacy.scrub import mask_ips\n")
            self.assertEqual(transport_violations(app),
                             ["app/hls/a.py: app.store", "app/hls/a.py: app.store.links",
                              "app/hls/b.py: app.ui.dialogs",
                              "app/media/c.py: app.context"])


if __name__ == "__main__":
    unittest.main()
