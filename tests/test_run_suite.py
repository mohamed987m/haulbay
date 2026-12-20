"""The gate's suite runs in parallel groups, so it takes
about a quarter of the time: every test module runs once,
each group in its own process with its own throw-away HOME and XDG folders,
and the combined log reads like one unittest run (Ran, OK/FAILED, skipped=)."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import run_suite  # noqa: E402


class PartitionTest(unittest.TestCase):
    def test_every_module_is_in_exactly_one_group_and_the_groups_are_balanced(self):
        times = {"a": 60.0, "b": 30.0, "c": 30.0, "d": 10.0, "e": 10.0, "f": 10.0}
        groups = run_suite.partition(sorted(times), times, 3)
        self.assertEqual(sorted(n for g in groups for n in g), sorted(times))
        loads = [sum(times[n] for n in g) for g in groups]
        self.assertEqual(max(loads), 60.0)

    def test_never_more_groups_than_modules_and_unknown_modules_still_run(self):
        groups = run_suite.partition(["x", "y"], {}, 6)
        self.assertEqual(sorted(n for g in groups for n in g), ["x", "y"])
        self.assertLessEqual(len(groups), 2)


class SummaryTest(unittest.TestCase):
    def test_counts_add_up_and_skips_are_always_named(self):
        ok, text = run_suite.summary([
            (0, "...\nRan 3 tests in 1.0s\n\nOK\n"),
            (0, "...\nRan 2 tests in 1.0s\n\nOK (skipped=1)\n")], 2.5)
        self.assertTrue(ok)
        self.assertIn("Ran 5 tests in 2.500s", text)
        self.assertTrue(text.rstrip().endswith("OK (skipped=1)"), text)

    def test_one_failing_group_fails_the_run(self):
        ok, text = run_suite.summary([
            (0, "Ran 3 tests in 1.0s\n\nOK\n"),
            (1, "Ran 2 tests in 1.0s\n\nFAILED (failures=1, errors=2)\n")], 1.0)
        self.assertFalse(ok)
        self.assertIn("FAILED (failures=1, errors=2, skipped=0)", text)

    def test_the_failed_test_names_come_just_before_the_summary(self):
        ok, text = run_suite.summary([
            (1, "FAIL: test_x (test_a.T.test_x)\n...\nRan 2 tests in 1.0s\n\nFAILED (failures=1)\n"),
            (0, "Ran 1 test in 1.0s\n\nOK\n")], 1.0)
        self.assertIn("=== failed tests ===\nFAIL: test_x (test_a.T.test_x)", text)

    def test_each_failed_name_carries_its_error_line(self):
        # the gate shows only the tail: without the reason a CI log is a guess
        bar, line = "=" * 70, "-" * 70
        log = (f"{bar}\nFAIL: test_x (test_a.T.test_x)\n{line}\n"
               "Traceback (most recent call last):\n  File \"t.py\", line 3, in test_x\n"
               "    self.assertEqual(job.state, \"paused\")\n"
               "AssertionError: 'failed' != 'paused'\n- failed\n+ paused\n\n"
               f"{bar}\nERROR: test_y (test_a.T.test_y)\n{line}\n"
               "Traceback (most recent call last):\n  File \"t.py\", line 9, in test_y\n"
               "    open(p)\n    ^^^^^^^\nOSError: no such file\n\n"
               f"{line}\nRan 2 tests in 1.0s\n\nFAILED (failures=1, errors=1)\n")
        ok, text = run_suite.summary([(1, log)], 1.0)
        self.assertIn("FAIL: test_x (test_a.T.test_x)\n    AssertionError: 'failed' != 'paused'\n"
                      "ERROR: test_y (test_a.T.test_y)\n    OSError: no such file\n", text)

    def test_a_group_that_crashed_leaves_no_ran_line(self):
        # as one crashed discover run: no "Ran", so the gate's count floor fails
        ok, text = run_suite.summary([
            (0, "Ran 3 tests in 1.0s\n\nOK\n"),
            (-11, "Fatal Python error: Segmentation fault\n")], 1.0)
        self.assertFalse(ok)
        self.assertNotIn("Ran ", text)

    def test_only_the_last_ran_line_of_a_group_counts(self):
        # a test may print a nested run's output; the group's own line is last
        ok, text = run_suite.summary([(0, "Ran 99 tests in 0.1s\nRan 4 tests in 1.0s\n\nOK\n")], 1.0)
        self.assertIn("Ran 4 tests", text)


class RunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="hb-run-suite-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "tests").mkdir()
        self.out = self.tmp / "homes"
        self.out.mkdir()
        for n in range(3):
            (self.tmp / "tests" / f"test_m{n}.py").write_text(
                "import os, unittest\n"
                "class T(unittest.TestCase):\n"
                "    def test_home(self):\n"
                f"        open(os.path.join({str(self.out)!r}, 'm{n}'), 'w').write(os.environ['HOME'])\n")

    def run_suite(self, *extra):
        env = {k: v for k, v in os.environ.items() if k != "HAULBAY_GATE_JOBS"}
        return subprocess.run([sys.executable, str(ROOT / "tools" / "run_suite.py"),
                               "--jobs", "3", *extra], cwd=self.tmp, env=env,
                              capture_output=True, text=True, timeout=120)

    def test_each_group_runs_in_its_own_home(self):
        p = self.run_suite()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("Ran 3 tests", p.stdout)
        homes = {f.read_text() for f in self.out.iterdir()}
        self.assertEqual(len(homes), 3)
        self.assertNotIn(os.environ.get("HOME", ""), homes)

    def test_a_failing_module_fails_the_run(self):
        (self.tmp / "tests" / "test_bad.py").write_text(
            "import unittest\n"
            "class B(unittest.TestCase):\n"
            "    def test_bad(self):\n"
            "        self.fail('no')\n")
        p = self.run_suite()
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("FAILED (failures=1, errors=0, skipped=0)", p.stdout)

    def test_time_tests_prints_suite_times_lines_each_in_its_own_home(self):
        # the timing runner (tools/time_tests.py): its lines read back as SUITE_TIMES
        env = dict(os.environ, QT_QPA_PLATFORM="xcb")   # the real screen: never used
        p = subprocess.run([sys.executable, str(ROOT / "tools" / "time_tests.py"), "--jobs", "3"],
                           cwd=self.tmp, capture_output=True, text=True, timeout=120, env=env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        times_file = self.tmp / "times"
        times_file.write_text(p.stdout)
        self.assertEqual(sorted(run_suite.read_times(times_file)), ["test_m0", "test_m1", "test_m2"])
        self.assertIn("# not 0: none", p.stdout)
        self.assertEqual(len({f.read_text() for f in self.out.iterdir()}), 3)

    def test_time_tests_never_opens_a_window_on_the_screen(self):
        # test windows popped up while they worked
        (self.tmp / "tests" / "test_qpa.py").write_text(
            "import os, unittest\n"
            "class Q(unittest.TestCase):\n"
            "    def test_qpa(self):\n"
            f"        open(os.path.join({str(self.out)!r}, 'qpa'), 'w').write("
            "os.environ.get('QT_QPA_PLATFORM', '') + '|' + os.environ.get('DBUS_SESSION_BUS_ADDRESS', ''))\n")
        env = dict(os.environ, QT_QPA_PLATFORM="xcb", DBUS_SESSION_BUS_ADDRESS="unix:path=/nowhere")
        p = subprocess.run([sys.executable, str(ROOT / "tools" / "time_tests.py"), "--jobs", "4"],
                           cwd=self.tmp, capture_output=True, text=True, timeout=120, env=env)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual((self.out / "qpa").read_text(), "offscreen|")


if __name__ == "__main__":
    unittest.main()
