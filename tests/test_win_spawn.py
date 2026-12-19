"""Child processes on Windows, with subprocess and
the Win32 door faked (app/platform/windows/spawn.py): no console window on any child, ffmpeg below normal
priority, the app started by breakaway from Firefox's job and through the
"Haulbay start" task only when Windows refuses it (error 5); tools come
from System32, never from PATH; the host's stdio in binary mode."""

import os
import subprocess
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

from app.platform import spawn as seam_spawn
from app.platform.windows import console, spawn, winapi as w


class SpawnTest(unittest.TestCase):
    def test_every_child_has_no_window_and_ffmpeg_runs_below_normal(self):
        self.assertEqual(spawn.popen_kwargs(), {"creationflags": w.CREATE_NO_WINDOW})
        self.assertEqual(spawn.popen_kwargs(low=True)["creationflags"],
                         w.CREATE_NO_WINDOW | w.BELOW_NORMAL_PRIORITY_CLASS)
        self.assertEqual(spawn.low_priority(["ffmpeg", "-i", "x"]), ["ffmpeg", "-i", "x"])

    def test_breakaway_start_is_detached_and_needs_no_task(self):
        with mock.patch.object(spawn.subprocess, "Popen") as popen, \
                mock.patch.object(spawn, "run_task") as task:
            self.assertTrue(spawn.launch_detached(["haulbay.exe", "--tray"]))
        flags = popen.call_args.kwargs["creationflags"]
        for flag in (w.CREATE_BREAKAWAY_FROM_JOB, w.DETACHED_PROCESS,
                     w.CREATE_NEW_PROCESS_GROUP, w.CREATE_NO_WINDOW):
            self.assertTrue(flags & flag, hex(flag))
        self.assertIs(popen.call_args.kwargs["stdin"], subprocess.DEVNULL)
        self.assertTrue(popen.call_args.kwargs["close_fds"])
        self.assertEqual(popen.call_args.kwargs["cwd"], str(seam_spawn.program_dir()))
        task.assert_not_called()

    def test_refused_breakaway_runs_the_start_task(self):
        refused = PermissionError(13, "denied")
        refused.winerror = w.ERROR_ACCESS_DENIED
        with mock.patch.object(spawn.subprocess, "Popen", side_effect=refused), \
                mock.patch.object(spawn, "run_task", return_value=True) as task:
            self.assertTrue(spawn.launch_detached(["haulbay.exe"]))
        task.assert_called_once_with("Haulbay start")

    def test_any_other_start_failure_is_not_retried_through_the_task(self):
        with mock.patch.object(spawn.subprocess, "Popen", side_effect=FileNotFoundError(2, "x")), \
                mock.patch.object(spawn, "run_task") as task:
            self.assertFalse(spawn.launch_detached(["missing.exe"]))
        task.assert_not_called()

    def test_run_task_uses_schtasks_from_system32_without_a_window(self):
        with mock.patch.dict(os.environ, {"SystemRoot": r"C:\Windows"}), \
                mock.patch.object(spawn.subprocess, "run",
                                  return_value=SimpleNamespace(returncode=0)) as run:
            self.assertTrue(spawn.run_task("Haulbay start"))
        cmd = run.call_args.args[0]
        self.assertTrue(cmd[0].endswith("schtasks.exe") and "System32" in cmd[0], cmd[0])
        self.assertEqual(cmd[1:], ["/Run", "/TN", "Haulbay start"])
        self.assertEqual(run.call_args.kwargs["creationflags"], w.CREATE_NO_WINDOW)
        with mock.patch.object(spawn.subprocess, "run",
                               return_value=SimpleNamespace(returncode=1)):
            self.assertFalse(spawn.run_task("Haulbay start"))


class StdioTest(unittest.TestCase):
    def test_host_stdin_and_stdout_become_binary(self):
        fake = mock.Mock()
        with mock.patch.object(w, "msvcrt", return_value=fake), \
                mock.patch.object(os, "O_BINARY", 0x8000, create=True), \
                mock.patch.object(sys, "stdin", SimpleNamespace(fileno=lambda: 0)), \
                mock.patch.object(sys, "stdout", SimpleNamespace(fileno=lambda: 1)):
            console.binary_stdio()
        fds = [c.args for c in fake.setmode.call_args_list]
        self.assertEqual(fds, [(0, 0x8000), (1, 0x8000)])


    def test_a_missing_stream_is_left_alone(self):
        """Review fix: a host without stdin or stdout does not crash here."""
        fake = mock.Mock()
        with mock.patch.object(w, "msvcrt", return_value=fake), \
                mock.patch.object(os, "O_BINARY", 0x8000, create=True), \
                mock.patch.object(sys, "stdin", None), \
                mock.patch.object(sys, "stdout", SimpleNamespace(fileno=lambda: 1)):
            console.binary_stdio()
        self.assertEqual([c.args for c in fake.setmode.call_args_list], [(1, 0x8000)])


class AttachConsoleTest(unittest.TestCase):
    """The windowed haulbay.exe prints --version and the rest in the terminal
    that started it (the console seam)."""

    def test_a_windowed_program_attaches_and_prints_to_the_console(self):
        api, opened = mock.Mock(), mock.Mock()
        api.AttachConsole.return_value = 1
        with mock.patch.object(w, "api", return_value=api), \
                mock.patch.object(console, "open", return_value=opened, create=True) as op, \
                mock.patch.object(sys, "stdout", None), mock.patch.object(sys, "stderr", None):
            console.attach_parent_console()
            self.assertIs(sys.stdout, opened)
            self.assertIs(sys.stderr, opened)
        api.AttachConsole.assert_called_once_with(w.ATTACH_PARENT_PROCESS)
        self.assertEqual(op.call_args.args, ("CONOUT$", "w"))

    def test_started_without_a_terminal_it_stays_silent(self):
        api = mock.Mock()
        api.AttachConsole.return_value = 0
        with mock.patch.object(w, "api", return_value=api), \
                mock.patch.object(console, "open", create=True) as op, \
                mock.patch.object(sys, "stdout", None):
            console.attach_parent_console()
            self.assertIsNone(sys.stdout)
        op.assert_not_called()

    def test_existing_streams_are_kept(self):
        api, out, err = mock.Mock(), SimpleNamespace(), SimpleNamespace()
        with mock.patch.object(w, "api", return_value=api), \
                mock.patch.object(sys, "stdout", out), mock.patch.object(sys, "stderr", err):
            console.attach_parent_console()
            self.assertIs(sys.stdout, out)
            self.assertIs(sys.stderr, err)
        api.AttachConsole.assert_not_called()

    def test_a_redirected_stdout_stays_and_only_stderr_goes_to_the_console(self):
        """Review: `haulbay.exe --version > file` keeps the file; the error
        text still reaches the terminal."""
        api, out, opened = mock.Mock(), SimpleNamespace(), mock.Mock()
        api.AttachConsole.return_value = 1
        with mock.patch.object(w, "api", return_value=api), \
                mock.patch.object(console, "open", return_value=opened, create=True), \
                mock.patch.object(sys, "stdout", out), mock.patch.object(sys, "stderr", None):
            console.attach_parent_console()
            self.assertIs(sys.stdout, out)
            self.assertIs(sys.stderr, opened)

    def test_a_console_that_cannot_be_opened_is_skipped_quietly(self):
        api = mock.Mock()
        api.AttachConsole.return_value = 1
        with mock.patch.object(w, "api", return_value=api), \
                mock.patch.object(console, "open", side_effect=OSError, create=True), \
                mock.patch.object(sys, "stdout", None), mock.patch.object(sys, "stderr", None):
            console.attach_parent_console()
            self.assertIsNone(sys.stdout)


if __name__ == "__main__":
    unittest.main()
