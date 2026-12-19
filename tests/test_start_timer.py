"""The one systemd USER timer that starts
Haulbay a minute before a scheduled queue. Sandboxed XDG_CONFIG_HOME and a
fake `systemctl` first on PATH that records its calls: the real one is
never called by a test."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.platform import paths, spawn, start_timer  # noqa: E402
from tests.helpers import sandboxed_xdg  # noqa: E402
from tests.platform_skips import linux_only  # noqa: E402


class FakeSystemctlCase(unittest.TestCase):
    def setUp(self):
        self.bin = tempfile.mkdtemp(prefix="haulbay-fake-bin-")
        self.log = Path(self.bin, "calls.log")
        fake = Path(self.bin, "systemctl")
        fake.write_text(f'#!/bin/sh\necho "$@" >> "{self.log}"\n')
        fake.chmod(0o755)
        env = mock.patch.dict(os.environ, {"PATH": self.bin + os.pathsep + os.environ["PATH"]})
        env.start()
        self.addCleanup(env.stop)

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []


class SandboxGuardTest(FakeSystemctlCase):
    def test_a_sandboxed_config_never_reaches_the_users_own_systemd(self):
        # units went to the sandbox, but systemctl --user spoke to the
        # real user's systemd (daemon-reload, enable, disable by name)
        with sandboxed_xdg():
            self.assertFalse(start_timer.apply(["2026-11-12 00:59:00"]))
            self.assertEqual(self.calls(), [])

    @linux_only("the passwd entry (pwd) of a systemd timer")
    def test_no_account_entry_means_no_timer_and_no_error(self):
        # review: some containers have no passwd entry for the user
        with sandboxed_xdg(), mock.patch("pwd.getpwuid", side_effect=KeyError(0)):
            self.assertFalse(start_timer.apply(["2026-11-12 00:59:00"]))
            self.assertEqual(self.calls(), [])


@linux_only("the systemd user timer; Windows: tests/test_win_start_timer.py")
class StartTimerTest(FakeSystemctlCase):
    def setUp(self):
        super().setUp()
        own = mock.patch.object(start_timer, "_system_unit_dir",
                                side_effect=lambda: start_timer.unit_dir())
        own.start()             # these tests stand in for the user's own config
        self.addCleanup(own.stop)

    def test_a_start_writes_the_timer_and_the_service_and_enables_them(self):
        with sandboxed_xdg():
            self.assertTrue(start_timer.apply(["2026-11-12 00:59:00", "*-*-* 23:29:00"]))
            folder = paths.config_dir().parent / "systemd" / "user"
            timer = (folder / "haulbay-schedule.timer").read_text()
            self.assertIn("OnCalendar=2026-11-12 00:59:00\n", timer)
            self.assertIn("OnCalendar=*-*-* 23:29:00\n", timer)
            self.assertIn("Persistent=true\n", timer)
            service = (folder / "haulbay-schedule.service").read_text()
            self.assertIn(" -m app.main --tray --scheduled", service)
            self.assertEqual(self.calls(), ["--user daemon-reload",
                                            "--user enable --now haulbay-schedule.timer"])

    def test_the_same_times_again_change_nothing(self):
        with sandboxed_xdg():
            start_timer.apply(["2026-11-12 00:59:00"])
            start_timer.apply(["2026-11-12 00:59:00"])
            self.assertEqual(len(self.calls()), 2)

    def test_a_moved_start_rewrites_the_timer(self):
        with sandboxed_xdg():
            start_timer.apply(["2026-11-12 00:59:00"])
            start_timer.apply(["2026-11-12 01:29:00"])
            folder = paths.config_dir().parent / "systemd" / "user"
            self.assertIn("01:29:00", (folder / "haulbay-schedule.timer").read_text())
            self.assertEqual(len(self.calls()), 4)

    def test_no_start_left_removes_both_files(self):
        with sandboxed_xdg():
            start_timer.apply(["2026-11-12 00:59:00"])
            self.assertTrue(start_timer.apply([]))
            folder = paths.config_dir().parent / "systemd" / "user"
            self.assertFalse((folder / "haulbay-schedule.timer").exists())
            self.assertFalse((folder / "haulbay-schedule.service").exists())
            self.assertIn("--user disable --now haulbay-schedule.timer", self.calls())
            start_timer.apply([])            # nothing there: no call at all
            self.assertEqual(len(self.calls()), 4)

    def test_a_failed_enable_is_tried_again_next_time(self):
        # the files matched, so a failed enable was never retried
        failing = Path(self.bin, "systemctl")
        failing.write_text(f'#!/bin/sh\necho "$@" >> "{self.log}"\nexit 1\n')
        with sandboxed_xdg():
            self.assertFalse(start_timer.apply(["2026-11-12 00:59:00"]))
            failing.write_text(f'#!/bin/sh\necho "$@" >> "{self.log}"\n')
            self.assertTrue(start_timer.apply(["2026-11-12 00:59:00"]))
            self.assertEqual(self.calls()[-1], "--user enable --now haulbay-schedule.timer")

    def test_percent_and_dollar_are_escaped_for_systemd(self):
        with sandboxed_xdg(), mock.patch.object(sys, "executable",
                                                "/opt/py%3/$bin/python"):
            start_timer.apply(["2026-11-12 00:59:00"])
            service = (paths.config_dir().parent / "systemd" / "user"
                       / "haulbay-schedule.service").read_text()
            self.assertIn('ExecStart="/opt/py%%3/$$bin/python" -m app.main', service)

    def test_percent_in_the_program_folder_is_escaped_too(self):
        # systemd expands % in WorkingDirectory as well
        with sandboxed_xdg(), mock.patch.object(spawn, "program_dir", return_value=Path("/opt/hb%h")):
            start_timer.apply(["2026-11-12 00:59:00"])
            service = (paths.config_dir().parent / "systemd" / "user"
                       / "haulbay-schedule.service").read_text()
            self.assertIn("WorkingDirectory=/opt/hb%%h\n", service)

    def test_a_failed_write_is_one_plain_log_line_not_an_error(self):
        # a full or read-only disk raised out of the timer thread
        with sandboxed_xdg(), mock.patch.object(Path, "write_text",
                                                side_effect=OSError(28, "No space left")):
            with self.assertLogs("haulbay", "WARNING") as logs:
                self.assertFalse(start_timer.apply(["2026-11-12 00:59:00"]))
            self.assertIn("could not be written", "\n".join(logs.output))
            self.assertEqual(self.calls(), [])

    def test_without_systemctl_it_says_so_and_writes_nothing(self):
        with sandboxed_xdg(), mock.patch.dict(os.environ, {"PATH": tempfile.mkdtemp()}):
            with self.assertLogs("haulbay", "WARNING") as logs:
                self.assertFalse(start_timer.apply(["2026-11-12 00:59:00"]))
            self.assertIn("systemctl", "\n".join(logs.output))
            folder = paths.config_dir().parent / "systemd" / "user"
            self.assertFalse((folder / "haulbay-schedule.timer").exists())


class RefreshOrderTest(unittest.TestCase):
    def test_the_last_schedule_change_wins(self):
        # two quick changes could leave the older timer set
        import threading
        import time

        from app import main
        from app.core import schedule
        state, applied, newer = ["old"], [], threading.Event()

        def fake_apply(calendar):
            if calendar == ["old"]:
                newer.wait(1)           # the older one is slow to reach the system
            else:
                newer.set()
            applied.append(calendar[0])
        app = mock.Mock()
        app.queues.on_changed = []
        with mock.patch.object(start_timer, "apply", side_effect=fake_apply), \
                mock.patch.object(schedule, "timer_calendar",
                                  side_effect=lambda queues, now: [state[0]]), \
                mock.patch("app.core.scheduler.Ticker"):
            main.start_schedule(app, catch_up=False)      # at start: the old schedule
            state[0] = "new"
            app.queues.on_changed[0]()                     # the user's change
            end = time.monotonic() + 5
            while len(applied) < 2 and time.monotonic() < end:
                time.sleep(0.02)
        self.assertEqual(applied[-1], "new", applied)


if __name__ == "__main__":
    unittest.main()
