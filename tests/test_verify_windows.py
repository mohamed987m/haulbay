"""A skip on Windows is never silent. Every test marked
`@linux_only` is on tests/WINDOWS_SKIPS.txt and every entry names a marked
test; tools/verify_windows.py sorts a run into unexpected failures,
unexpected skips and stale list entries, and fails on any of them."""

import ast
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tests.platform_skips import LINUX_ONLY, assert_mode, linux_only, read_expected
from tools import verify_windows as vw

ROOT = Path(__file__).resolve().parent.parent


def marked_ids() -> set:
    """`<module>.<Class>[.<method>]` of everything decorated linux_only."""
    found = set()
    for path in sorted((ROOT / "tests").glob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for cls in [n for n in tree.body if isinstance(n, ast.ClassDef)]:
            base = f"{path.stem}.{cls.name}"
            if _marked(cls):
                found.add(base)
            for fn in cls.body:
                if isinstance(fn, ast.FunctionDef) and _marked(fn):
                    found.add(f"{base}.{fn.name}")
    return found


def _marked(node) -> bool:
    return any(isinstance(d, ast.Call) and getattr(d.func, "id", "") == "linux_only"
               for d in node.decorator_list)


def unlisted_platform_skips(root: Path = ROOT) -> list[str]:
    """Where a test is skipped by the system with a plain skipIf/skipUnless
    outside a linux_only test: such a skip never reaches WINDOWS_SKIPS.txt,
    so tools/verify_windows.py reports it as unexpected."""
    found = []
    for path in sorted((root / "tests").glob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        found += [f"{path.stem}:{n}" for n in _platform_skips(tree)]
    return found


def _platform_skips(node, marked=False):
    if isinstance(node, (ast.ClassDef, ast.FunctionDef)):
        marked = marked or _marked(node)
        for d in node.decorator_list:
            name = getattr(getattr(d, "func", None), "attr", getattr(getattr(d, "func", None), "id", ""))
            if (not marked and name in ("skipIf", "skipUnless") and d.args
                    and any(w in ast.unparse(d.args[0]) for w in ("platform", "SYSTEM", "win32", "os.name"))):
                yield d.lineno
    for child in ast.iter_child_nodes(node):
        yield from _platform_skips(child, marked)


def raw_unix_sockets(root: Path = ROOT) -> list[str]:
    """Where a test opens a Unix socket itself outside a linux_only test
    (Windows has none): clients and fake apps use app.platform.channel, so
    the protocol tests run over the named pipe there."""
    found = []
    for path in sorted([*(root / "tests").glob("*.py"), *(root / "tests" / "fixtures").glob("*.py")]):
        if path.name == Path(__file__).name:
            continue            # this file holds the scan and its sample
        tree = ast.parse(path.read_text(encoding="utf-8"))
        found += [f"{path.relative_to(root).as_posix()}:{n}" for n in _unmarked_unix(tree)]
    return found


def _unmarked_unix(node, marked=False):
    if isinstance(node, (ast.ClassDef, ast.FunctionDef)):
        marked = marked or _marked(node)
    hit = ((isinstance(node, ast.Attribute) and node.attr == "AF_UNIX")
           or (isinstance(node, ast.Constant) and isinstance(node.value, str)
               and "socket.AF_UNIX" in node.value))
    if hit and not marked:
        yield node.lineno
    for child in ast.iter_child_nodes(node):
        yield from _unmarked_unix(child, marked)


class ChannelClientsTest(unittest.TestCase):
    def test_no_test_opens_a_unix_socket_outside_a_linux_only_test(self):
        self.assertEqual(raw_unix_sockets(), [])

    def test_the_scan_sees_code_and_child_programs_and_spares_marked_tests(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "tests" / "fixtures").mkdir(parents=True)
            (Path(tmp) / "tests" / "test_x.py").write_text(
                "import socket\n"
                "class A:\n"
                "    def test_a(self):\n"
                "        socket.socket(socket.AF_UNIX)\n"
                "        code = 'socket.socket(socket.AF_UNIX)'\n"
                "    @linux_only('a socket file')\n"
                "    def test_b(self):\n"
                "        socket.socket(socket.AF_UNIX)\n", encoding="utf-8")
            self.assertEqual(raw_unix_sockets(Path(tmp)), ["tests/test_x.py:4", "tests/test_x.py:5"])


class ExpectedSkipListTest(unittest.TestCase):
    def test_every_marked_test_is_listed_and_every_entry_is_marked(self):
        listed, marked = set(read_expected()), marked_ids()
        self.assertEqual(sorted(marked - listed), [], "marked but not on WINDOWS_SKIPS.txt")
        self.assertEqual(sorted(listed - marked), [], "on WINDOWS_SKIPS.txt but not marked")

    def test_no_test_is_skipped_by_the_system_outside_linux_only(self):
        self.assertEqual(unlisted_platform_skips(), [])

    def test_the_skip_scan_sees_plain_platform_skips_and_spares_marked_ones(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "tests").mkdir()
            (Path(tmp) / "tests" / "test_x.py").write_text(
                "class A:\n"
                "    @unittest.skipIf(sys.platform == 'win32', 'x')\n"
                "    def test_a(self): pass\n"
                "    @unittest.skipUnless(HAVE_FFMPEG, 'no ffmpeg')\n"
                "    def test_b(self): pass\n"
                "    @linux_only('a seam')\n"
                "    @unittest.skipIf(SYSTEM == 'win32', 'x')\n"
                "    def test_c(self): pass\n", encoding="utf-8")
            self.assertEqual(unlisted_platform_skips(Path(tmp)), ["test_x:2"])

    def test_the_decorator_runs_on_linux_and_names_its_reason(self):
        # the mark is read when the decorator is made: both systems are checked here
        def run_on(system):
            with mock.patch.object(sys, "platform", system):
                skip = linux_only("needs a Unix socket")

            class Probe(unittest.TestCase):
                @skip
                def test_x(self):
                    pass
            result = unittest.TestResult()
            Probe("test_x").run(result)
            return [reason for _test, reason in result.skipped]

        self.assertEqual(run_on("linux"), [], "on Linux a linux_only test runs")
        self.assertEqual(run_on("win32"), [LINUX_ONLY + "needs a Unix socket"])
        self.assertTrue(LINUX_ONLY.startswith("linux only"))


class AssertModeTest(unittest.TestCase):
    def test_the_mode_is_checked_on_linux_only(self):
        # the file's mode is faked: on Windows chmod sets no mode, so a real
        # file would read 0o666 whatever the test asked for
        mode = SimpleNamespace(st_mode=0o100644)
        with mock.patch.object(os, "stat", return_value=mode):
            with mock.patch.object(sys, "platform", "linux"):
                assert_mode(self, "f", 0o644)
                with self.assertRaises(AssertionError):
                    assert_mode(self, "f", 0o600)
            with mock.patch.object(sys, "platform", "win32"):
                assert_mode(self, "f", 0o600)    # no mode on Windows (private.py)


class ClassifyTest(unittest.TestCase):
    def test_a_clean_run(self):
        report = vw.classify(skipped={"test_a.A.test_1": LINUX_ONLY + "socket"},
                             failed=[], expected=["test_a.A"])
        self.assertTrue(report.ok)

    def test_failures_unexpected_skips_and_stale_entries_are_three_lists(self):
        report = vw.classify(
            skipped={"test_a.A.test_1": LINUX_ONLY + "socket",
                     "test_b.B.test_2": "no ffmpeg",
                     "test_c.C.test_3": LINUX_ONLY + "not on the list"},
            failed=["test_d.D.test_4"],
            expected=["test_a.A.test_1", "test_gone.G"])
        self.assertFalse(report.ok)
        self.assertEqual(report.failed, ["test_d.D.test_4"])
        self.assertEqual(report.unexpected, ["test_b.B.test_2", "test_c.C.test_3"])
        self.assertEqual(report.stale, ["test_gone.G"])

    def test_a_class_entry_does_not_cover_a_similarly_named_class(self):
        report = vw.classify(skipped={"test_a.AB.test_1": LINUX_ONLY + "x"},
                             failed=[], expected=["test_a.A"])
        self.assertEqual(report.unexpected, ["test_a.AB.test_1"])
        self.assertEqual(report.stale, ["test_a.A"])


class WatchdogTest(unittest.TestCase):
    def test_every_test_gets_a_time_limit_that_ends_a_hang_with_its_stack(self):
        """Stage A on Windows: one hanging test stopped the whole run with no
        summary and no word on where it hung."""
        from unittest import mock
        quiet = SimpleNamespace(write=lambda *a: None, writeln=lambda *a: None,
                                flush=lambda: None)
        result = vw.Result(stream=quiet, descriptions=False, verbosity=0)
        with mock.patch.object(vw, "faulthandler") as fh:
            result.startTest(self)
            fh.dump_traceback_later.assert_called_once_with(vw.TEST_LIMIT_SECONDS, exit=True)
            result.stopTest(self)
            fh.cancel_dump_traceback_later.assert_called_once_with()


class ExitTest(unittest.TestCase):
    def test_the_end_skips_the_shutdown_and_keeps_the_exit_code(self):
        """After RESULT the whole in-process run died with 0xC0000409
        (an abort in Python's shutdown, freeing what 2,000 tests left). The
        tool now ends with a hard exit after the report; faulthandler is on from
        the start so an earlier crash still prints a stack."""
        import subprocess
        root = Path(__file__).resolve().parent.parent
        child = ("import atexit, faulthandler, sys\n"
                 f"sys.path.insert(0, {str(root)!r})\n"
                 "from tools import verify_windows as vw\n"
                 "atexit.register(print, 'SHUTDOWN RAN', flush=True)\n"
                 "vw.main = lambda: 3 if faulthandler.is_enabled() else 5\n"
                 "vw.run()\n")
        r = subprocess.run([sys.executable, "-c", child], capture_output=True,
                           text=True, timeout=60)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertNotIn("SHUTDOWN RAN", r.stdout)

    def test_after_the_report_only_the_faulting_thread_and_the_exit_step_print(self):
        """A fault after RESULT printed 100 idle threads and was cut
        off before the thread that faulted; nothing said which exit step."""
        import io
        err = io.StringIO()
        with mock.patch.object(vw, "faulthandler") as fh, \
                mock.patch.object(vw, "main", return_value=0), \
                mock.patch.object(vw.os, "_exit") as end, \
                mock.patch.object(sys, "stderr", err):
            vw.run()
        self.assertEqual(fh.enable.call_args_list[-1], mock.call(all_threads=False))
        end.assert_called_once_with(0)
        self.assertEqual([l for l in err.getvalue().splitlines() if l.startswith("exit: ")],
                         ["exit: flush", "exit: hard exit"])

    def test_a_test_can_never_end_the_whole_run(self):
        """The test above fakes `main` and the hard exit but not the
        platform; on Windows it reached the real TerminateProcess(0), which
        ended the whole run half-way with exit code 0 and no RESULT (a false
        pass). The real stop comes only after the real report was printed."""
        import io
        from types import SimpleNamespace
        from app.platform.windows import winapi
        ended = []
        api = SimpleNamespace(GetCurrentProcess=lambda: 77,
                              TerminateProcess=lambda h, code: ended.append(code) or 1)
        with mock.patch.object(vw, "faulthandler"), \
                mock.patch.object(vw, "main", return_value=0), \
                mock.patch.object(vw.sys, "platform", "win32"), \
                mock.patch.object(winapi, "api", return_value=api), \
                mock.patch.object(vw.os, "_exit") as end, \
                mock.patch.object(sys, "stderr", io.StringIO()):
            vw.run()
        self.assertEqual(ended, [], "a test ended the whole run")
        end.assert_called_once_with(0)

    def test_the_real_run_allows_the_windows_stop_once_it_printed_result(self):
        # without this mark the real run never
        # ends with TerminateProcess, and an old exit fault would come back
        import io
        from tests import platform_skips
        loader = mock.Mock()
        loader.return_value.discover.return_value = unittest.TestSuite()
        out = io.StringIO()
        with mock.patch.object(vw, "report_printed", False), \
                mock.patch.object(vw, "sandbox"), \
                mock.patch.object(vw.unittest, "TestLoader", loader), \
                mock.patch.object(platform_skips, "read_expected", return_value=[]), \
                mock.patch.object(vw.os, "chdir"), \
                mock.patch.object(sys, "stdout", out), \
                mock.patch.object(sys, "stderr", io.StringIO()):
            self.assertEqual(vw.main(), 0)
            self.assertTrue(vw.report_printed)
        self.assertIn("RESULT: PASS", out.getvalue())

    def test_on_windows_the_end_runs_no_library_unload_code(self):
        """The fault after RESULT came from pyside6.abi3.dll inside the
        hard exit (ExitProcess runs every DLL's unload code; Qt then handed an
        event to a Settings window a test left alive). TerminateProcess runs
        none of it; the output is flushed before."""
        import io
        from types import SimpleNamespace
        from app.platform.windows import winapi
        ended = []
        err = io.StringIO()
        api = SimpleNamespace(GetCurrentProcess=lambda: 77, TerminateProcess=lambda h, code:
                              ended.append((h, code, err.getvalue().splitlines()[-1])) or 1)
        for fake in ({"return_value": api}, {"side_effect": OSError("no kernel32")}):
            with mock.patch.object(vw, "faulthandler"), \
                    mock.patch.object(vw, "main", return_value=3), \
                    mock.patch.object(vw.sys, "platform", "win32"), \
                    mock.patch.object(winapi, "api", **fake), \
                    mock.patch.object(vw, "report_printed", True), \
                    mock.patch.object(vw.os, "_exit") as end, \
                    mock.patch.object(sys, "stderr", err):
                vw.run()
            # the fake returns, a real one never does: then the last resort,
            # also when Windows' call cannot even be made (never a normal shutdown)
            end.assert_called_once_with(3)
        self.assertEqual(ended, [(77, 3, "exit: hard exit")])     # flushed before
        self.assertEqual(err.getvalue().count("exit: terminate failed"), 2)


class SandboxTest(unittest.TestCase):
    def test_the_profile_folder_is_a_throw_away_one_too(self):
        """Stage A on Windows: `~` is USERPROFILE there, so a test that set
        HOME made a folder in the user's real profile."""
        import os
        import shutil
        from unittest import mock
        with mock.patch.dict(os.environ, {}), mock.patch.object(vw.tempfile, "tempdir", None):
            root = vw.sandbox()
            self.addCleanup(shutil.rmtree, root, True)
            for name in ("APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "USERPROFILE", "HOME"):
                self.assertTrue(os.environ[name].startswith(str(root)), name)
                self.assertTrue(os.path.isdir(os.environ[name]), name)


if __name__ == "__main__":
    unittest.main()
