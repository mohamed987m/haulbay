"""On real Windows: the registry key, the Run value
and Task Scheduler, each under a `haulbay-test-<random>` name that the test
removes. Never the real Haulbay entries."""

import json
import subprocess
import sys
import unittest
import uuid
from pathlib import Path

if sys.platform != "win32":
    raise unittest.SkipTest("Windows only")

from app.platform.windows import (autostart, paths, register, spawn,  # noqa: E402
                                  start_timer, winapi)


def task_exists(name: str) -> bool:
    done = subprocess.run([spawn.system_tool("schtasks.exe"), "/Query", "/TN", name],
                          capture_output=True, **spawn.popen_kwargs())
    return done.returncode == 0


class RealAccountTest(unittest.TestCase):
    def setUp(self):
        self.name = f"haulbay-test-{uuid.uuid4().hex[:12]}"
        self.task = f"{self.name} start"
        self.addCleanup(start_timer.delete, self.task)
        self.addCleanup(autostart.set_enabled, False, self.name)

    def test_task_create_run_and_delete_as_a_standard_user(self):
        cmd = [spawn.system_tool("cmd.exe"), "/c", "exit", "0"]
        self.assertTrue(start_timer.create(self.task, cmd), "schtasks /Create /XML refused")
        self.assertTrue(task_exists(self.task))
        self.assertTrue(spawn.run_task(self.task))
        self.assertTrue(start_timer.delete(self.task))
        self.assertFalse(task_exists(self.task))

    def test_a_scheduled_task_with_triggers_is_accepted(self):
        triggers = start_timer.triggers_xml(["*-*-* 03:00:00", "2099-01-01 03:00:00"])
        cmd = [spawn.system_tool("cmd.exe"), "/c", "exit", "0"]
        self.assertTrue(start_timer.create(self.task, cmd, triggers))
        self.assertTrue(task_exists(self.task))

    def test_launch_detached_starts_a_program_outside_this_process(self):
        cmd = [spawn.system_tool("cmd.exe"), "/c", "exit", "0"]
        start_timer.create(self.task, cmd)
        self.assertTrue(spawn.launch_detached(cmd, task=self.task))

    def test_run_value_set_and_removed(self):
        self.assertTrue(autostart.set_enabled(True, self.name))
        self.assertTrue(autostart.is_enabled(self.name))
        self.assertTrue(autostart.set_enabled(False, self.name))
        self.assertFalse(autostart.is_enabled(self.name))

    def test_registration_key_manifest_and_removal(self):
        host = Path(r"D:\haulbay-test\haulbay-host.exe")
        # verify_windows.py runs with a throw-away %LOCALAPPDATA%: the manifest lands there
        self.assertTrue(paths.is_sandboxed())
        path = register.write_host(host, self.name, self.task)
        self.addCleanup(register.remove_host, self.name, self.task, self.name)
        self.assertEqual(register.registered_host(self.name), str(host))
        reg = winapi.winreg()
        key = rf"{register.NM_KEY}\{self.name}"
        with reg.OpenKey(reg.HKEY_CURRENT_USER, key) as k:
            self.assertEqual(reg.QueryValueEx(k, "")[0], str(path))
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["path"], str(host))
        self.assertTrue(task_exists(self.task))
        self.assertTrue(register.remove_host(self.name, self.task, self.name))
        with self.assertRaises(OSError):
            reg.OpenKey(reg.HKEY_CURRENT_USER, key)
        self.assertFalse(task_exists(self.task))

if __name__ == "__main__":
    unittest.main()
