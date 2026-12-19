"""Every place that differs between Linux and Windows lives in
app/platform/. A structure test, plus
the seams' own behaviour on Linux."""

from __future__ import annotations

import re
import unittest
from pathlib import Path
from tests.platform_skips import assert_mode, linux_only  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent

# what may appear only inside app/platform/ (each with the seam that owns it)
PLATFORM_ONLY = {
    r"\bsys\.platform\b": "app/platform SYSTEM",
    r"^\s*import (fcntl|pwd|winreg|msvcrt)\b": "a platform module",
    r"start_new_session": "platform.spawn.launch_detached",
    r"\"-m\", \"app\.main\"": "platform.spawn.app_command",
    r"\bAF_UNIX\b": "platform.channel",
    r"\bos\.f?chmod\(": "platform.private",
    r"\bsignal\.signal\(|faulthandler\.register\(": "platform.quit",
}


def offenders(patterns: dict, root: Path = ROOT) -> list[str]:
    found = []
    for path in sorted((root / "app").rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if rel.startswith("app/platform/"):
            continue
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            for pattern, seam in patterns.items():
                if re.search(pattern, line):
                    found.append(f"{rel}:{n}: use {seam}: {line.strip()}")
    return found


def subprocess_calls_without_flags(root: Path = ROOT) -> list[str]:
    """subprocess.run/Popen/check_output calls in app/ (outside app/platform/)
    without `**spawn.popen_kwargs(...)`."""
    import ast
    found = []
    for path in sorted((root / "app").rglob("*.py")):
        rel = path.relative_to(root).as_posix()
        if rel.startswith("app/platform/"):
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            func = getattr(node, "func", None)
            if not (isinstance(node, ast.Call) and isinstance(func, ast.Attribute)
                    and func.attr in ("run", "Popen", "check_output", "call")
                    and getattr(func.value, "id", "") == "subprocess"):
                continue
            if not any(k.arg is None and isinstance(k.value, ast.Call)
                       and getattr(k.value.func, "attr", "") == "popen_kwargs"
                       for k in node.keywords):
                found.append(f"{rel}:{node.lineno}")
    return found


class StructureTest(unittest.TestCase):
    def test_no_platform_code_outside_app_platform(self):
        self.assertEqual(offenders(PLATFORM_ONLY), [])

    def test_the_scan_catches_a_platform_check(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "app" / "core").mkdir(parents=True)
            (Path(tmp) / "app" / "core" / "x.py").write_text(
                "import sys\nif sys.platform == 'win32':\n    import msvcrt\n")
            self.assertEqual(len(offenders(PLATFORM_ONLY, Path(tmp))), 2)

    def test_system_names_the_running_platform(self):
        import sys

        from app import platform
        self.assertEqual(platform.SYSTEM, sys.platform)

    def test_windows_overrides_swap_only_the_named_functions_on_windows(self):
        import sys
        import types
        from unittest import mock

        from app import platform
        fake = types.ModuleType("app.platform.windows.demo")
        fake.listen = "windows listen"
        fake.other = "never taken"
        pkg = types.ModuleType("app.platform.windows")
        ns = {"listen": "linux listen", "other": "linux other"}
        with mock.patch.dict(sys.modules, {"app.platform.windows": pkg,
                                           "app.platform.windows.demo": fake}):
            with mock.patch.object(platform, "SYSTEM", "linux"):   # the same on every system
                platform.windows_overrides(ns, "demo", ("listen",))
            self.assertEqual(ns["listen"], "linux listen", "not on Linux")
            with mock.patch.object(platform, "SYSTEM", "win32"):
                platform.windows_overrides(ns, "demo", ("listen",))
        self.assertEqual(ns, {"listen": "windows listen", "other": "linux other"})


    def test_the_native_host_imports_no_qt_requests_or_cryptography(self):
        # the frozen host is a small console program without Qt
        import subprocess
        import sys
        code = ("import sys, app.native_host; "
                "print(sorted(m for m in ('PySide6', 'requests', 'cryptography') "
                "if m in sys.modules))")
        done = subprocess.run([sys.executable, "-c", code], cwd=ROOT,
                              capture_output=True, text=True, timeout=30)
        self.assertEqual(done.stdout.strip(), "[]", done.stderr)

    def test_every_name_a_seam_hands_to_windows_exists_on_linux(self):
        # the contract with app/platform/windows/: same names on both sides
        import ast
        import importlib
        seen = {}
        for path in sorted((ROOT / "app" / "platform").glob("*.py")):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if (isinstance(node, ast.Call) and getattr(node.func, "id", "") == "windows_overrides"
                        and len(node.args) == 3):
                    module = ast.literal_eval(node.args[1])
                    names = ast.literal_eval(node.args[2])
                    seen[module] = names
                    loaded = importlib.import_module(f"app.platform.{path.stem}")
                    self.assertEqual(module, path.stem)
                    for name in names:
                        self.assertTrue(callable(getattr(loaded, name, None)), f"{module}.{name}")
        self.assertIn("console", seen)
        self.assertIn("quit", seen)

    def test_every_child_process_gets_the_platform_flags(self):
        # Windows: no console window flashes, ffmpeg below normal
        self.assertEqual(subprocess_calls_without_flags(), [])

    def test_the_flag_scan_catches_a_bare_call(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "app" / "x").mkdir(parents=True)
            (Path(tmp) / "app" / "x" / "y.py").write_text(
                "import subprocess\nsubprocess.run(['a'])\n"
                "subprocess.run(['b'], **spawn.popen_kwargs())\n")
            self.assertEqual(subprocess_calls_without_flags(Path(tmp)), ["app/x/y.py:2"])


class ConsoleTest(unittest.TestCase):
    """A windowed Windows program has no stdout/stderr (None): a print must
    never crash it."""

    def test_version_without_streams_does_not_crash(self):
        import sys
        from unittest import mock

        from app import main as entry
        with mock.patch.object(sys, "stdout", None), mock.patch.object(sys, "stderr", None), \
                mock.patch.object(sys, "argv", ["haulbay", "--version"]):
            with self.assertRaises(SystemExit) as done:
                entry.main()
        self.assertEqual(done.exception.code, 0)

    def test_the_app_attaches_to_its_terminal_before_anything_prints(self):
        import sys
        from unittest import mock

        from app import main as entry
        order = []
        with mock.patch.object(entry.platform_console, "attach_parent_console",
                               side_effect=lambda: order.append("attach")), \
                mock.patch.object(entry.argparse.ArgumentParser, "parse_args",
                                  side_effect=lambda *a: order.append("parse") or sys.exit(0)):
            with self.assertRaises(SystemExit):
                entry.main()
        self.assertEqual(order, ["attach", "parse"])

    def test_the_window_hands_its_quit_to_the_session_end(self):
        import ast
        tree = ast.parse((ROOT / "app" / "main.py").read_text(encoding="utf-8"))
        calls = [ast.unparse(n) for n in ast.walk(tree) if isinstance(n, ast.Call)
                 and ast.unparse(n.func) == "platform_quit.install"]
        self.assertEqual(calls, ["platform_quit.install(qt_app, window.quit_app)"])

    def test_the_window_dies_before_the_qt_application(self):
        # an install test: Python freed the window (kept by a closure) only
        # after main() returned, after the QApplication: heap corruption at
        # exit on X (Ubuntu 24.04, openSUSE Leap 15.6)
        import shiboken6
        from PySide6.QtCore import QTimer
        from PySide6.QtGui import QIcon, QPixmap
        from PySide6.QtWidgets import QApplication, QLabel, QWidget

        from app import main as entry
        qt = QApplication.instance() or QApplication([])
        window, wake = QWidget(), QTimer()
        label = QLabel(window)
        label.setPixmap(QPixmap(16, 16))
        window.setWindowIcon(QIcon(QPixmap(32, 32)))
        keep = lambda: window      # noqa: E731 - the closure that kept it alive
        entry.close_ui(wake, window)
        self.assertFalse(shiboken6.isValid(window))
        self.assertFalse(shiboken6.isValid(label))
        self.assertFalse(shiboken6.isValid(wake))
        self.assertIs(QApplication.instance(), qt, "the application lives on")
        entry.close_ui(wake, keep())       # twice is harmless

    def test_every_window_exit_of_main_closes_the_ui_first(self):
        import ast
        tree = ast.parse((ROOT / "app" / "main.py").read_text(encoding="utf-8"))
        main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main")
        after_qt = False
        for node in main.body:
            text = ast.unparse(node)
            after_qt = after_qt or "QApplication(sys.argv)" in text
            if after_qt and "_finish(" in text:
                self.assertIn("ui=(wake, window)", text, text[:80])
        self.assertTrue(after_qt)

    def test_the_host_asks_for_binary_streams_first(self):
        import io
        import sys
        from unittest import mock

        from app import native_host
        calls = []
        with mock.patch("app.platform.console.binary_stdio",
                               side_effect=lambda: calls.append("binary")), \
                mock.patch.object(sys, "argv", ["haulbay-host", "--print-socket"]), \
                mock.patch.object(sys, "stdout", io.StringIO()):
            native_host.main()
        self.assertEqual(calls, ["binary"])



def text_io_without_encoding(root: Path = ROOT) -> list[str]:
    """Text reads and writes in app/ with no encoding= (open or fdopen in a
    text mode, read_text, write_text): Windows' default is the ANSI code
    page, so a non-ASCII name or title would not round-trip."""
    import ast
    found = []
    for path in sorted((root / "app").rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call) or any(k.arg == "encoding" for k in node.keywords):
                continue
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name in ("open", "fdopen"):
                if name == "open" and getattr(getattr(func, "value", None), "id", "") == "os":
                    continue                        # os.open: a file descriptor, no text
                mode = node.args[1] if len(node.args) > 1 else next(
                    (k.value for k in node.keywords if k.arg == "mode"), ast.Constant("r"))
                if not (isinstance(mode, ast.Constant) and "b" not in str(mode.value)):
                    continue
            elif name not in ("read_text", "write_text"):
                continue
            found.append(f"{path.relative_to(root).as_posix()}:{node.lineno}")
    return found


class TextFilesTest(unittest.TestCase):
    def test_every_text_file_names_its_encoding(self):
        self.assertEqual(text_io_without_encoding(), [])

    def test_the_scan_sees_each_form(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "app").mkdir()
            (Path(tmp) / "app" / "x.py").write_text(
                "import os\n"
                "open(p)\nopen(p, 'a')\nos.fdopen(fd, 'w')\np.read_text()\np.write_text(s)\n"
                "open(p, 'rb')\nos.open(p, 1)\nopen(p, encoding='utf-8')\n"
                "p.read_text(encoding='utf-8')\n", encoding="utf-8")
            self.assertEqual([x.split(":")[1] for x in text_io_without_encoding(Path(tmp))],
                             ["2", "3", "4", "5", "6"])

class SpawnTest(unittest.TestCase):
    """Frozen, the programs are siblings; the autostart entry, the timer and
    the native host all start the sibling `haulbay`, not `python -m`."""

    def frozen(self, folder="/opt/haulbay"):
        import sys
        from unittest import mock
        return (mock.patch.object(sys, "frozen", True, create=True),
                mock.patch.object(sys, "executable", f"{folder}/haulbay-host"))

    def test_from_source_the_app_is_python_dash_m(self):
        import sys

        from app.platform import spawn
        self.assertEqual(spawn.app_command("--tray"),
                         [sys.executable, "-m", "app.main", "--tray"])
        self.assertEqual(spawn.program_dir(), ROOT)

    @linux_only("/opt/haulbay/haulbay, the Linux frozen layout")
    def test_frozen_the_app_is_the_sibling_program(self):
        from app.platform import spawn
        a, b = self.frozen()
        with a, b:
            self.assertEqual(spawn.app_command("--tray"), ["/opt/haulbay/haulbay", "--tray"])
            self.assertEqual(spawn.program(spawn.HOST_PROGRAM),
                             Path("/opt/haulbay/haulbay-host"))

    @linux_only("the .desktop entry and the systemd service file")
    def test_frozen_autostart_and_timer_start_the_sibling(self):
        from app.platform import autostart, paths, start_timer
        from tests.helpers import sandboxed_xdg
        a, b = self.frozen()
        with a, b, sandboxed_xdg():
            entry = autostart.entry_text()
            start_timer.apply(["2026-11-12 00:59:00"])
            service = (start_timer.unit_dir() / "haulbay-schedule.service").read_text()
            self.assertTrue(paths.config_dir())
        self.assertIn('Exec="/opt/haulbay/haulbay" --tray\n', entry)
        self.assertIn("Path=/opt/haulbay\n", entry)
        self.assertIn('ExecStart="/opt/haulbay/haulbay" --tray --scheduled\n', service)
        self.assertIn("WorkingDirectory=/opt/haulbay\n", service)

    @linux_only("start_new_session; Windows: tests/test_win_spawn.py")
    def test_launch_detached_starts_a_new_session_in_the_program_folder(self):
        from unittest import mock

        from app.platform import spawn
        with mock.patch.object(spawn.subprocess, "Popen") as popen:
            self.assertTrue(spawn.launch_detached(["x", "--tray"]))
        kw = popen.call_args.kwargs
        self.assertEqual((kw["cwd"], kw["start_new_session"]), (str(ROOT), True))
        with mock.patch.object(spawn.subprocess, "Popen", side_effect=OSError):
            self.assertFalse(spawn.launch_detached(["x"]))



class ChannelTest(unittest.TestCase):
    """The app's local channel: on Linux a Unix socket, owner-only."""

    def setUp(self):
        import shutil
        import tempfile
        self.dir = Path(tempfile.mkdtemp(prefix="hb-chan-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.path = self.dir / "haulbay.sock"

    def test_listen_is_owner_only_and_a_client_reaches_it(self):
        from app.platform import channel
        self.path.write_text("stale")       # a crashed app's leftover (Linux; a pipe ignores it)
        server = channel.listen(self.path)
        self.addCleanup(server.close)
        assert_mode(self, self.path, 0o600)
        self.assertTrue(channel.exists(self.path))
        client = channel.connect(self.path, 1.0)
        self.addCleanup(client.close)
        conn, _ = server.accept()
        self.addCleanup(conn.close)
        client.sendall(b"hi\n")
        self.assertEqual(conn.recv(10), b"hi\n")

    def test_nothing_listening_raises_and_does_not_exist(self):
        from app.platform import channel
        self.assertFalse(channel.exists(self.path))
        with self.assertRaises(OSError):
            channel.connect(self.path, 0.5)


class BundledFfmpegTest(unittest.TestCase):
    """An installed Windows build used an ffmpeg
    found on PATH (any age, put there by another program). It now takes its
    own bundled copy first; Linux keeps PATH first (the distro's ffmpeg has
    the hardware encoders). HAULBAY_FFMPEG still wins everywhere."""

    def find(self, system, frozen, bundled="/bundled/ffmpeg", env=""):
        import os
        from unittest import mock
        import app.platform as platform
        from app.media import tools
        from app.platform import spawn
        with mock.patch.dict(os.environ, {"HAULBAY_FFMPEG": env}), \
                mock.patch.object(platform, "SYSTEM", system), \
                mock.patch.object(spawn, "frozen", return_value=frozen), \
                mock.patch.object(tools, "_from_imageio", return_value=bundled), \
                mock.patch.object(tools.os.path, "isfile", return_value=True), \
                mock.patch.object(tools.shutil, "which", return_value="/path/ffmpeg"):
            return tools.find_tool("ffmpeg")

    def test_an_installed_windows_build_takes_its_own_ffmpeg_first(self):
        self.assertEqual(self.find("win32", True), "/bundled/ffmpeg")
        self.assertEqual(self.find("win32", True, bundled=None), "/path/ffmpeg")
        self.assertEqual(self.find("win32", False), "/path/ffmpeg", "from source: as before")
        self.assertEqual(self.find("linux", True), "/path/ffmpeg", "Linux: as before")
        self.assertEqual(self.find("win32", True, env="/mine/ffmpeg"), "/mine/ffmpeg")


if __name__ == "__main__":
    unittest.main()


class DoctorFooterTest(unittest.TestCase):
    def test_the_footer_names_the_channel_through_the_seam(self):
        # on Windows the footer showed a ".sock" file; it now asks
        # the channel seam how to name it (a named pipe there)
        import io
        import sys
        from unittest import mock
        from app import doctor, logging_setup, main as entry
        from app.platform import channel, paths
        from tests.helpers import sandbox_paths
        sandbox_paths(self)             # the one path seam (test_paths_guard)
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["haulbay", "--doctor"]), \
                mock.patch.object(doctor, "run_checks", return_value=[]), \
                mock.patch.object(doctor, "format_report", return_value=""), \
                mock.patch.object(logging_setup, "tail_log", return_value=""), \
                mock.patch.object(channel, "describe", side_effect=lambda p: f"PIPE<{p}>"), \
                mock.patch.object(sys, "stdout", out):
            entry.main()
        self.assertIn(f"Extension channel: PIPE<{paths.socket_path()}>", out.getvalue())

    @linux_only("the Linux seam: on Windows describe() is the Windows one")
    def test_on_linux_the_channel_is_its_socket_file(self):
        from app.platform import channel
        self.assertEqual(channel.describe("/run/x/haulbay.sock"), "/run/x/haulbay.sock")
