"""Run the Haulbay tests on Windows.

    python tools\\verify_windows.py                  everything
    python tools\\verify_windows.py --windows-only   only the Windows modules

Runs tests/ and tests_windows/ (the real Windows calls) with offscreen Qt and
throw-away %APPDATA%, %LOCALAPPDATA%, %TEMP% and profile (%USERPROFILE%, HOME) folders, then prints three lists:
unexpected failures, unexpected skips (a skip not in tests/WINDOWS_SKIPS.txt),
and stale entries (listed but not skipped). Exit 0 only when all are empty.
A test that runs longer than TEST_LIMIT_SECONDS prints every thread's stack
(the test's name is in it) and ends the run.
The Linux gate stays ./verify.sh. Platform-specific spot (Windows).
"""

from __future__ import annotations

import faulthandler
import os
import sys
import tempfile
import unittest
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEST_LIMIT_SECONDS = 120     # a hanging test prints every stack and ends the run
# set once the real run printed RESULT; before that (a test calling
# run() with a fake main) the Windows stop would end the whole run, exit 0
report_printed = False


@dataclass
class Report:
    failed: list = field(default_factory=list)
    unexpected: list = field(default_factory=list)
    stale: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not (self.failed or self.unexpected or self.stale)


def _covered(test_id: str, entry: str) -> bool:
    return test_id == entry or test_id.startswith(entry + ".")


def classify(skipped: dict, failed: list, expected: list) -> Report:
    """`skipped`: test id -> reason. A skip is expected when a listed entry
    covers its id (the id itself or its class)."""
    report = Report(failed=sorted(failed))
    report.unexpected = sorted(t for t in skipped
                               if not any(_covered(t, e) for e in expected))
    report.stale = sorted(e for e in expected
                          if not any(_covered(t, e) for t in skipped))
    return report


class Result(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.skip_reasons = {}

    def startTest(self, test):
        super().startTest(test)
        faulthandler.dump_traceback_later(TEST_LIMIT_SECONDS, exit=True)

    def stopTest(self, test):
        faulthandler.cancel_dump_traceback_later()
        super().stopTest(test)

    def addSkip(self, test, reason):
        super().addSkip(test, reason)
        self.skip_reasons[test.id()] = reason


def sandbox() -> Path:
    """Throw-away folders for everything a test could write: the app's
    folders, temp, and the profile (`~` is USERPROFILE on Windows, HOME on
    Linux; stage A: a test that set only HOME wrote into the real profile)."""
    root = Path(tempfile.mkdtemp(prefix="haulbay-verify-"))
    for name in ("APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "USERPROFILE"):
        folder = root / name
        folder.mkdir()
        os.environ[name] = str(folder)
    os.environ["HOME"] = os.environ["USERPROFILE"]
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    tempfile.tempdir = None          # use the new TEMP from now on
    return root


def main() -> int:
    global report_printed
    sys.path.insert(0, str(ROOT))
    os.chdir(ROOT)
    sandbox()
    from tests.platform_skips import read_expected

    loader = unittest.TestLoader()
    pattern = "test_win_*.py" if "--windows-only" in sys.argv[1:] else "test*.py"
    # ids as ./verify.sh gives them: <module>.<Class>.<method>
    suite = unittest.TestSuite([loader.discover("tests", pattern),
                                loader.discover("tests_windows")])
    if pattern != "test*.py":
        print("Only the Windows modules (--windows-only): the skip list is not checked.")
    result = unittest.TextTestRunner(resultclass=Result, verbosity=1).run(suite)
    failed = [t.id() for t, _ in result.failures + result.errors]
    report = classify(result.skip_reasons, failed, read_expected())
    print(f"\n{result.testsRun} tests ran, {len(result.skip_reasons)} skipped.")
    if sys.platform != "win32":
        print("Not Windows: the expected-skip list is not checked here.")
    if sys.platform != "win32" or pattern != "test*.py":
        report.unexpected, report.stale = [], []
    for title, items in (("Unexpected failures", report.failed),
                         ("Unexpected skips (not in tests/WINDOWS_SKIPS.txt)", report.unexpected),
                         ("Stale entries (listed, not skipped)", report.stale)):
        print(f"\n{title}: {len(items)}")
        for item in items:
            print(f"  {item}  {result.skip_reasons.get(item, '')}".rstrip())
    print("\nRESULT:", "PASS" if report.ok else "FAIL")
    report_printed = True
    return 0 if report.ok else 1


def _step(name: str) -> None:
    sys.stderr.write(f"exit: {name}\n")
    sys.stderr.flush()


def _hard_exit(code: int) -> None:
    """Platform-specific (Windows): end with no library's unload
    code. ExitProcess (behind os._exit) ran PySide6's, which handed
    an event to a Settings window a test left alive: an access violation
    after RESULT. TerminateProcess runs none of it; output is flushed first."""
    if sys.platform == "win32" and report_printed:
        try:
            from app.platform.windows import winapi
            api = winapi.api()
            api.TerminateProcess(api.GetCurrentProcess(), code & 0xFFFFFFFF)
        except Exception:   # noqa: BLE001 - never a normal shutdown instead
            pass
        _step("terminate failed")     # still here: the last resort below
    os._exit(code)


def run() -> None:
    faulthandler.enable()       # a crash before RESULT still prints a stack
    code = main()
    # a fault after RESULT printed 100 idle threads, cut off before
    # the one that faulted: from here only that thread, and the exit step
    faulthandler.enable(all_threads=False)
    _step("flush")
    sys.stdout.flush()
    sys.stderr.flush()
    _step("hard exit")
    # Python's own shutdown after 2,000 in-process tests aborted on
    # Windows (0xC0000409); the report is out, so skip it (as the host does)
    _hard_exit(code)


if __name__ == "__main__":
    run()
