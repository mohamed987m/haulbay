"""The one way to mark a test that cannot run on Windows.
Each marked test is listed in tests/WINDOWS_SKIPS.txt (checked by
tests/test_verify_windows.py), and tools/verify_windows.py fails on any
skip that is not listed, so a skip on Windows is never silent. On Linux a
marked test runs as before (verify.sh never skips)."""

import os
import signal
import sys
import unittest
from pathlib import Path

LINUX_ONLY = "linux only: "
LIST = Path(__file__).resolve().parent / "WINDOWS_SKIPS.txt"


def linux_only(reason: str):
    """Skip on every system but Linux, saying why."""
    return unittest.skipUnless(sys.platform.startswith("linux"), LINUX_ONLY + reason)


def read_expected() -> list[str]:
    """The listed test ids (`<module>.<Class>[.<method>]`, as unittest names them), comments dropped."""
    lines = LIST.read_text(encoding="utf-8").splitlines()
    return [ln.split("#", 1)[0].strip() for ln in lines if ln.split("#", 1)[0].strip()]


def assert_mode(test: unittest.TestCase, path, mode: int) -> None:
    """A private file's POSIX mode, checked on Linux. Used where the mode is
    one check among others: on Windows app/platform/private.py sets no mode
    by design (the profile's ACL keeps the file private), and the rest of
    the test still runs there. A test about the mode alone is linux_only."""
    if sys.platform.startswith("linux"):
        test.assertEqual(oct(os.stat(path).st_mode & 0o777), oct(mode), str(path))


# the exit code of a child stopped with Popen.kill(): -SIGKILL on Linux;
# on Windows kill() is TerminateProcess(handle, 1)
KILLED = -signal.SIGKILL if hasattr(signal, "SIGKILL") else 1
