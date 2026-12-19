"""On Windows the window a
browser click opens stayed hidden while Haulbay was minimized (an owned
window hides with its owner) and opened behind the browser (the foreground
lock). The seam app/platform/foreground.py: those windows have no owner
(on Linux too since a hand test)."""

import ast
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.platform import foreground  # noqa: E402
from app.platform.windows import foreground as wfront  # noqa: E402
from tests.platform_skips import linux_only  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
BROWSER_WINDOWS = {"DownloadDialog", "FileDialog", "ContinueDialog", "AlreadyDownloadedDialog"}


def builds_without_the_seam() -> list[str]:
    """Each browser-click window built in the window flow, by line, that
    does not take its owner from foreground.owner(...)."""
    found = []
    for name in ("app/ui/window_flow.py", "app/ui/main_window.py"):
        for node in ast.walk(ast.parse((ROOT / name).read_text(encoding="utf-8"))):
            func = getattr(node, "func", None)
            if not (isinstance(node, ast.Call) and getattr(func, "id", "") in BROWSER_WINDOWS):
                continue
            values = list(node.args) + [k.value for k in node.keywords]
            if not any(isinstance(v, ast.Call) and getattr(v.func, "attr", "") == "owner"
                       and getattr(v.func.value, "id", "") == "foreground" for v in values):
                found.append(f"{name}:{node.lineno} {func.id}")
    return found


class OwnerTest(unittest.TestCase):
    def test_on_windows_the_browser_windows_have_no_owner(self):
        self.assertIsNone(wfront.owner(object()))

    @linux_only("the Linux seam: on Windows owner() is the Windows one (no owner)")
    def test_on_linux_the_browser_windows_have_no_owner_either(self):
        # a Linux hand test: owned by the minimized main window, it stayed hidden
        self.assertIsNone(foreground.owner(object()))

    def test_every_browser_window_takes_its_owner_from_the_seam(self):
        self.assertEqual(builds_without_the_seam(), [])


def builds_without_a_front() -> list[str]:
    """Each function of the window flow that builds a browser-click window
    but neither opens it through _open_window nor calls foreground.to_front."""
    found = []
    for name in ("app/ui/window_flow.py", "app/ui/main_window.py"):
        for fn in ast.walk(ast.parse((ROOT / name).read_text(encoding="utf-8"))):
            if not isinstance(fn, ast.FunctionDef):
                continue
            calls = [n.func for n in ast.walk(fn) if isinstance(n, ast.Call)]
            if not any(getattr(f, "id", "") in BROWSER_WINDOWS for f in calls):
                continue
            if not any(getattr(f, "attr", "") in ("_open_window", "to_front") for f in calls):
                found.append(f"{name}: {fn.name}")
    return found


class FrontTest(unittest.TestCase):
    """The window comes to the front; when Windows refuses (no right
    from the host), its taskbar button flashes until it is used."""

    def widget(self, calls):
        from types import SimpleNamespace
        return SimpleNamespace(raise_=lambda: calls.append("raise"),
                               activateWindow=lambda: calls.append("activate"),
                               winId=lambda: 55)

    def front(self, foreground_hwnd):
        from types import SimpleNamespace
        from unittest import mock
        from app.platform.windows import winapi
        calls, flashed = [], []

        def flash(info):
            flashed.append(info.contents)
            return 1

        api = SimpleNamespace(GetForegroundWindow=lambda: foreground_hwnd, FlashWindowEx=flash)
        with mock.patch.object(winapi, "api", return_value=api):
            wfront.to_front(self.widget(calls))
        return calls, flashed

    def test_each_try_says_in_the_log_whether_it_came_to_the_front(self):
        # FRONT or FLASH is in the app log for every window
        with self.assertLogs("haulbay", "INFO") as seen:
            self.front(55)
            self.front(99)
        self.assertEqual([r.getMessage() for r in seen.records],
                         ["window front: in front",
                          "window front: Windows kept the browser in front; "
                          "the taskbar button flashes"])

    def test_in_front_it_does_not_flash(self):
        calls, flashed = self.front(55)
        self.assertEqual(calls, ["raise", "activate"])
        self.assertEqual(flashed, [])

    def test_refused_it_flashes_until_used(self):
        calls, flashed = self.front(99)        # the browser stayed in front
        self.assertEqual(calls, ["raise", "activate"])
        [info] = flashed
        self.assertEqual((info.hwnd, info.dwFlags, info.uCount),
                         (55, wfront.FLASHW_ALL | wfront.FLASHW_TIMERNOFG, 0))
        self.assertEqual(info.cbSize, ctypes_size())

    @linux_only("the Linux seam: on Windows to_front() is the Windows one")
    def test_on_linux_nothing_more_is_done(self):
        calls = []
        self.assertIsNone(foreground.to_front(self.widget(calls)))
        self.assertEqual(calls, [])

    def test_every_browser_window_is_brought_to_the_front(self):
        self.assertEqual(builds_without_a_front(), [])


def ctypes_size():
    import ctypes
    return ctypes.sizeof(wfront.FLASHWINFO)


class HostGrantTest(unittest.TestCase):
    """The host, started by the browser at the click, may let another
    process take the front; it lets the app's own process (the pipe's server)
    do so before it forwards each browser message, never every process."""

    def api(self, pid_ok=True):
        import ctypes
        from types import SimpleNamespace
        self.granted = []

        def server_pid(handle, out):
            self.assertEqual(handle, 77)
            ctypes.cast(out, ctypes.POINTER(ctypes.c_ulong)).contents.value = 4321
            return 1 if pid_ok else 0

        return SimpleNamespace(GetNamedPipeServerProcessId=server_pid,
                               AllowSetForegroundWindow=lambda pid: self.granted.append(pid) or 1)

    def test_only_the_apps_own_process_gets_the_right(self):
        from types import SimpleNamespace
        from unittest import mock
        from app.platform.windows import winapi
        conn = SimpleNamespace(handle=77)
        with mock.patch.object(winapi, "api", return_value=self.api()):
            wfront.allow(conn)
        self.assertEqual(self.granted, [4321])
        with mock.patch.object(winapi, "api", return_value=self.api(pid_ok=False)):
            wfront.allow(conn)                  # no process id: nothing granted
        self.assertEqual(self.granted, [])

    def test_the_host_says_whether_the_right_was_passed_on(self):
        # the host's grant may fail silently (a host without
        # the right itself); it says so on stderr (Firefox's Browser Console)
        import io
        from unittest import mock
        from types import SimpleNamespace
        from app.platform.windows import winapi
        conn = SimpleNamespace(handle=77)
        lines = []
        self.addCleanup(setattr, wfront, "_last_grant", None)
        setattr(wfront, "_last_grant", None)
        for answer in (1, 1, 0, 0):         # each heartbeat: said once per change
            api = self.api()
            api.AllowSetForegroundWindow = lambda pid, a=answer: a
            err, out = io.StringIO(), io.StringIO()
            with mock.patch.object(winapi, "api", return_value=api), \
                    mock.patch.object(winapi, "last_error", return_value=5), \
                    mock.patch.object(sys, "stderr", err), mock.patch.object(sys, "stdout", out):
                wfront.allow(conn)
            lines.append(err.getvalue())
            self.assertEqual(out.getvalue(), "", "stdout carries the browser's messages")
        self.assertEqual(lines, ["haulbay-host: the right to come to the front was passed on\n", "",
                                 "haulbay-host: the right to come to the front was not "
                                 "passed on (error 5)\n", ""])

    def test_the_host_grants_before_it_forwards_each_message(self):
        import io
        import json
        import struct
        import threading
        from types import SimpleNamespace
        from unittest import mock
        from app import native_host as nh
        events, sent = [], threading.Event()

        class Conn:
            def sendall(self, data):
                events.append(("send", data))
                sent.set()

            def recv(self, n):
                sent.wait(5)
                return b""

            def close(self):
                pass

        conn = Conn()
        body = json.dumps({"v": 2, "type": "ping", "id": "1"}).encode()
        stdin = SimpleNamespace(buffer=io.BytesIO(struct.pack("<I", len(body)) + body))
        stdout = SimpleNamespace(buffer=io.BytesIO())
        from app.platform import channel, console
        with mock.patch.object(console, "binary_stdio"), \
                mock.patch.object(channel, "exists", return_value=True), \
                mock.patch.object(channel, "connect", return_value=conn), \
                mock.patch.object(foreground, "allow", side_effect=lambda c: events.append(("allow", c))), \
                mock.patch.object(sys, "stdin", stdin), mock.patch.object(sys, "stdout", stdout):
            self.assertEqual(nh.main(), 0)
        self.assertEqual(events, [("allow", conn), ("send", body + b"\n")])

    def test_a_failing_grant_never_stops_the_forwarding(self):
        # review: a bad handle raised ctypes.ArgumentError, which escaped the
        # host's forwarding thread and ended the host
        import ctypes
        from types import SimpleNamespace
        from unittest import mock
        from app.platform.windows import winapi

        def bad(*a):
            raise ctypes.ArgumentError("argument 1: wrong type")
        api = SimpleNamespace(GetNamedPipeServerProcessId=bad, GetForegroundWindow=bad)
        window = SimpleNamespace(raise_=lambda: None, activateWindow=lambda: None, winId=lambda: 5)
        with mock.patch.object(winapi, "api", return_value=api):
            self.assertIsNone(wfront.allow(SimpleNamespace(handle=77)))
            self.assertIsNone(wfront.to_front(window))

    @linux_only("the Linux seam: on Windows allow() is the Windows one")
    def test_on_linux_the_host_grants_nothing(self):
        self.assertIsNone(foreground.allow(object()))


if __name__ == "__main__":
    unittest.main()
