"""Task Scheduler tasks on Windows, with schtasks
faked: the Linux timer's calendar strings become daily and one-time
triggers; the XML is valid, UTF-16 with a BOM, per user, least privilege,
on battery too, with no time limit; the file is removed after use; the same
values are not applied twice; an empty list removes the task; a sandboxed
run never changes the real tasks; the on-demand start task has no trigger."""

import os
import unittest
import xml.etree.ElementTree as ET
from datetime import date
from types import SimpleNamespace
from unittest import mock

from app.platform import spawn as seam_spawn
from app.platform.windows import paths, start_timer

NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}


class FakeSchtasks:
    def __init__(self, code=0):
        self.code, self.calls, self.files, self.codes = code, [], [], {}

    def __call__(self, cmd, **kw):
        self.calls.append(cmd[1:])
        if "/XML" in cmd:
            path = cmd[cmd.index("/XML") + 1]
            with open(path, "rb") as f:
                self.files.append(f.read())
        code = self.codes.get(cmd[1], self.code)       # per verb; an exception is raised
        if isinstance(code, BaseException):
            raise code
        return SimpleNamespace(returncode=code)


class StartTimerTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeSchtasks()
        patches = [mock.patch.object(start_timer.subprocess, "run", self.fake),
                   mock.patch.object(paths, "is_sandboxed", return_value=False),
                   mock.patch.object(seam_spawn, "app_command",
                                     side_effect=lambda *a: [r"C:\P&Q\haulbay.exe", *a]),
                   mock.patch.object(seam_spawn, "program_dir", return_value=r"C:\P&Q")]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        start_timer.apply([])           # the public way to forget what was applied
        self.fake.calls.clear()
        self.addCleanup(start_timer.apply, [])

    def parse(self, raw: bytes):
        self.assertTrue(raw.startswith(b"\xff\xfe"), "UTF-16 LE with a BOM")
        return ET.fromstring(raw.decode("utf-16").split("?>", 1)[1])

    def test_calendar_strings_become_daily_and_one_time_triggers(self):
        xml = start_timer.triggers_xml(["*-*-* 07:59:00", "2026-12-01 08:00:00", "junk"],
                                       today=date(2026, 11, 17))
        root = ET.fromstring(f'<Triggers xmlns="{NS["t"]}">{xml}</Triggers>')
        daily, once = list(root)
        self.assertEqual(daily.tag, f"{{{NS['t']}}}CalendarTrigger")
        self.assertEqual(daily.find("t:StartBoundary", NS).text, "2026-11-17T07:59:00")
        self.assertEqual(daily.find("t:ScheduleByDay/t:DaysInterval", NS).text, "1")
        self.assertEqual(once.tag, f"{{{NS['t']}}}TimeTrigger")
        self.assertEqual(once.find("t:StartBoundary", NS).text, "2026-12-01T08:00:00")

    def test_apply_makes_a_per_user_task_from_a_utf16_file_then_removes_the_file(self):
        self.assertTrue(start_timer.apply(["2026-12-01 08:00:00"]))
        (call,) = self.fake.calls
        self.assertEqual(call[:3], ["/Create", "/TN", "Haulbay schedule"])
        self.assertEqual(call[-1], "/F")
        self.assertFalse(os.path.exists(call[call.index("/XML") + 1]), "temp file left behind")
        root = self.parse(self.fake.files[0])
        self.assertEqual(root.find("t:Principals/t:Principal/t:LogonType", NS).text,
                         "InteractiveToken")
        self.assertEqual(root.find("t:Principals/t:Principal/t:RunLevel", NS).text,
                         "LeastPrivilege")
        settings = root.find("t:Settings", NS)
        for name, value in (("DisallowStartIfOnBatteries", "false"),
                            ("StopIfGoingOnBatteries", "false"),
                            ("StartWhenAvailable", "true"), ("ExecutionTimeLimit", "PT0S")):
            self.assertEqual(settings.find(f"t:{name}", NS).text, value, name)
        exe = root.find("t:Actions/t:Exec", NS)
        self.assertEqual(exe.find("t:Command", NS).text, r"C:\P&Q\haulbay.exe")
        self.assertEqual(exe.find("t:Arguments", NS).text, "--tray --scheduled")
        self.assertEqual(exe.find("t:WorkingDirectory", NS).text, r"C:\P&Q")

    def test_the_same_values_are_not_applied_twice_and_empty_removes(self):
        start_timer.apply(["*-*-* 07:59:00"])
        start_timer.apply(["*-*-* 07:59:00"])
        self.assertEqual(len(self.fake.calls), 1)
        self.assertTrue(start_timer.apply([]))
        self.assertEqual(self.fake.calls[-1], ["/Delete", "/TN", "Haulbay schedule", "/F"])
        start_timer.apply(["*-*-* 07:59:00"])
        self.assertEqual(len(self.fake.calls), 3, "after a removal the task is made again")

    def test_a_refused_create_is_tried_again_next_time(self):
        self.fake.code = 1
        self.assertFalse(start_timer.apply(["*-*-* 07:59:00"]))
        self.fake.code = 0
        self.assertTrue(start_timer.apply(["*-*-* 07:59:00"]))
        self.assertEqual(len(self.fake.calls), 2)

    def test_a_sandboxed_run_never_touches_the_real_tasks(self):
        paths.is_sandboxed.return_value = True
        self.assertFalse(start_timer.apply(["*-*-* 07:59:00"]))
        self.assertFalse(start_timer.make_start_task())
        self.assertEqual(self.fake.calls, [])
        self.assertTrue(start_timer.make_start_task("haulbay-test-1 start"),
                        "a test name is allowed: the real tests use one")

    def test_removing_a_task_that_is_not_there_is_quiet(self):
        # every start removed the absent task and logged a warning;
        # schtasks says exit 1 for any error (its words follow the language)
        self.fake.codes = {"/Delete": 1, "/Query": 1}
        with self.assertNoLogs("haulbay", "WARNING"):
            self.assertTrue(start_timer.apply([]))
            self.assertFalse(start_timer.delete("Haulbay start"))

    def test_a_refused_removal_of_a_task_that_is_there_warns(self):
        self.fake.codes = {"/Delete": 1, "/Query": 0}
        with self.assertLogs("haulbay", "WARNING") as logs:
            self.assertFalse(start_timer.delete("Haulbay start"))
        self.assertIn("schtasks /Delete failed (exit 1)", "\n".join(logs.output))

    def test_a_refused_removal_warns_when_the_query_cannot_run(self):
        self.fake.codes = {"/Delete": 1, "/Query": OSError("schtasks did not start")}
        with self.assertLogs("haulbay", "WARNING") as logs:
            self.assertFalse(start_timer.delete("Haulbay start"))
        self.assertIn("schtasks /Delete failed (exit 1)", "\n".join(logs.output))

    def test_start_task_has_no_trigger_and_starts_hidden(self):
        self.assertTrue(start_timer.make_start_task())
        self.assertEqual(self.fake.calls[0][:3], ["/Create", "/TN", "Haulbay start"])
        root = self.parse(self.fake.files[0])
        self.assertEqual(list(root.find("t:Triggers", NS)), [])
        self.assertEqual(root.find("t:Actions/t:Exec/t:Arguments", NS).text, "--tray")


if __name__ == "__main__":
    unittest.main()
