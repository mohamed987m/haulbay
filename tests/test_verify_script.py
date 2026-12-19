"""The verify gate must fail on a failing test and on a
failing doctor, even when the doctor output contains the old escape-hatch
phrase."""

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from tests.platform_skips import linux_only  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent

# the start of the deliberately crashing test file. Linux: PR_SET_DUMPABLE 0
# means no core dump, so the system crash reporter never sees the crash.
CRASH_PRELUDE = ("import ctypes, sys, threading, unittest\n"
                 "if sys.platform.startswith('linux'):\n"
                 "    ctypes.CDLL(None).prctl(4, 0, 0, 0, 0)\n")


class GateCase(unittest.TestCase):
    """A throw-away repo with a copy of verify.sh and fake steps."""

    def _repo(self, failing_test: bool, doctor_rc: int,
              min_tests: int = 2, undefined_name: bool = False) -> Path:
        root = Path(tempfile.mkdtemp(prefix="sg-verify-script-"))
        self.addCleanup(lambda: shutil.rmtree(root, ignore_errors=True))
        shutil.copy2(ROOT / "verify.sh", root / "verify.sh")
        (root / "verify.sh").chmod(0o755)
        (root / "app").mkdir()
        (root / "app" / "__init__.py").write_text("")
        (root / "tools").mkdir()
        shutil.copy2(ROOT / "tools" / "run_suite.py", root / "tools" / "run_suite.py")
        # the public-export step calls this; the fake one only
        # records that it ran and exits with FAKE_PUBLIC_RC
        check = root / "tools" / "check_public_export.sh"
        check.write_text("#!/usr/bin/env bash\n"
                         "echo ran >> \"$(dirname \"$0\")/public_check_ran\"\n"
                         "echo \"${HAULBAY_GATE_PROFILE:-}\" > \"$(dirname \"$0\")/profile_seen\"\n"
                         "echo 'public export output'\n"
                         "exit \"${FAKE_PUBLIC_RC:-0}\"\n")
        check.chmod(0o755)
        (root / "app" / "main.py").write_text(
            "import os, sys\n"
            "print('Haulbay self-check')\n"
            "print('Extension channel  OK  the app is not running right now')\n"
            "sys.exit(int(os.environ.get('FAKE_DOCTOR_RC', '0')))\n")
        (root / "tests").mkdir()
        (root / "tests" / "__init__.py").write_text("")
        (root / "tests" / "MIN_TESTS").write_text(f"{min_tests}\n")
        (root / "quickjs.py").write_text("")
        (root / "tests" / "test_ui_smoke.py").write_text(
            "import unittest\n"
            "class Smoke(unittest.TestCase):\n"
            "    def test_pass(self):\n"
            "        pass\n")
        (root / "tests" / "test_extension_background.py").write_text(
            "import unittest\n"
            "class Js(unittest.TestCase):\n"
            "    def test_pass(self):\n"
            "        pass\n")
        if undefined_name:
            (root / "app" / "broken.py").write_text(
                "def f():\n    return name_that_does_not_exist\n")
        if failing_test:
            (root / "tests" / "test_failing.py").write_text(
                "import unittest\n"
                "class Broken(unittest.TestCase):\n"
                "    def test_fails(self):\n"
                "        self.fail('intentional failure')\n")
        return root

    def _run(self, root: Path, doctor_rc: int, quiet: bool = False,
             extra_env: dict | None = None, extra_args=()):
        env = dict(os.environ)
        env.pop("HAULBAY_IN_PUBLIC_EXPORT_CHECK", None)
        env["FAKE_DOCTOR_RC"] = str(doctor_rc)
        env["QT_QPA_PLATFORM"] = "offscreen"
        env.update(extra_env or {})
        env.setdefault("HAULBAY_GATE_LOCK_FILE", str(root / "gate.lock"))  # never the real one
        args = ["bash", str(root / "verify.sh")]
        if quiet:
            args.append("--quiet")
        args += list(extra_args)
        return subprocess.run(
            args,
            capture_output=True, text=True, env=env, timeout=120,
            cwd=str(root))



class VerifyScriptTest(GateCase):
    @linux_only("verify.sh is a bash script")
    def test_failing_test_makes_verify_fail(self):
        p = self._run(self._repo(failing_test=True, doctor_rc=0), 0)
        self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("intentional failure", p.stdout)

    @linux_only("verify.sh is a bash script")
    def test_test_steps_never_see_the_real_home(self):
        # a test that forgot its own sandbox reached the
        # real home (and the user's systemd); the doctor still reads the real one
        root = self._repo(failing_test=False, doctor_rc=0)
        (root / "tests" / "test_where.py").write_text(
            "import os, unittest\n"
            "class Where(unittest.TestCase):\n"
            "    def test_note(self):\n"
            "        with open(os.path.join(os.path.dirname(__file__), 'seen'), 'a') as f:\n"
            "            f.write(os.environ.get('HOME', '') + '|' +\n"
            "                    os.environ.get('XDG_CONFIG_HOME', '') + '|' +\n"
            "                    os.environ.get('DBUS_SESSION_BUS_ADDRESS', '') + '\\n')\n")
        r = self._run(root, doctor_rc=0, extra_env={
            "HOME": "/the/real/hm", "XDG_CONFIG_HOME": "/the/real/hm/.config",
            "DBUS_SESSION_BUS_ADDRESS": "unix:path=/the/real/bus"})
        seen = (root / "tests" / "seen").read_text().splitlines()
        self.assertTrue(seen, r.stdout + r.stderr)
        for line in seen:
            home, config, bus = line.split("|")
            self.assertNotIn("/the/real", home + config + bus, line)
            self.assertTrue(home, line)

    @linux_only("verify.sh is a bash script")
    def test_failing_doctor_makes_verify_fail(self):
        p = self._run(self._repo(failing_test=False, doctor_rc=1), 1,
                      quiet=True)
        self.assertNotEqual(
            p.returncode, 0,
            "a non-zero doctor must never be excused by 'app is not running':\n"
            + p.stdout + p.stderr)
        self.assertIn("Haulbay self-check", p.stdout,
                      "a failing doctor report must be printed even with --quiet")

    @linux_only("verify.sh is a bash script")
    def test_test_count_floor_is_enforced(self):
        p = self._run(
            self._repo(failing_test=False, doctor_rc=0, min_tests=99), 0)
        self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("test-count floor", p.stdout)

    @linux_only("verify.sh is a bash script")
    def test_quiet_hides_a_passing_doctor_report(self):
        p = self._run(self._repo(failing_test=False, doctor_rc=0), 0,
                      quiet=True)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn("Haulbay self-check", p.stdout)
        self.assertIn("Ran 2 tests", p.stdout)


    @linux_only("verify.sh is a bash script")
    def test_undefined_name_makes_verify_fail(self):
        """Pyflakes is a gate step."""
        p = self._run(self._repo(failing_test=False, doctor_rc=0,
                                 undefined_name=True), 0, quiet=True)
        self.assertNotEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("name_that_does_not_exist", p.stdout)
        self.assertIn("FAIL", p.stdout)
        self.assertIn("pyflakes", p.stdout)

    @linux_only("verify.sh is a bash script")
    def test_public_export_step_runs_and_its_failure_fails_the_gate(self):
        """The gate runs tools/check_public_export.sh."""
        root = self._repo(failing_test=False, doctor_rc=0)
        p = self._run(root, 0, quiet=True)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("PASS   public export", p.stdout)
        self.assertTrue((root / "tools" / "public_check_ran").exists())
        p = self._run(root, 0, quiet=True, extra_env={"FAKE_PUBLIC_RC": "1"})
        self.assertNotEqual(p.returncode, 0, p.stdout)
        self.assertIn("FAIL   public export", p.stdout)
        self.assertIn("public export output", p.stdout)

    @linux_only("verify.sh is a bash script")
    def test_public_export_recursion_guard(self):
        root = self._repo(failing_test=False, doctor_rc=0)
        p = self._run(root, 0, quiet=True,
                      extra_env={"HAULBAY_IN_PUBLIC_EXPORT_CHECK": "1"})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertFalse((root / "tools" / "public_check_ran").exists(),
                         "the inner run started the export check again")
        self.assertIn("inside the public-export check", p.stdout)

    def test_real_check_script_exists_and_sets_the_guard(self):
        script = ROOT / "tools" / "check_public_export.sh"
        self.assertTrue(script.is_file())
        text = script.read_text()
        self.assertIn("HAULBAY_IN_PUBLIC_EXPORT_CHECK=1", text)
        self.assertIn("export_public.sh", text)
        self.assertIn("verify.sh --quiet", text)
        self.assertIn("git -C \"$ROOT\" archive HEAD", text)


@linux_only("verify.sh is a bash script (and prctl, Linux)")
class GateProfileTest(GateCase):
    """The slice profile (`--slice`) skips the second full suite
    inside the export copy; the default profile is the full gate; a crashed
    suite keeps its log with every thread's Python stack."""

    def test_the_default_profile_is_full_and_says_so(self):
        root = self._repo(failing_test=False, doctor_rc=0)
        p = self._run(root, 0, quiet=True)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("profile: full", p.stdout)
        self.assertEqual((root / "tools" / "profile_seen").read_text().strip(), "full")

    # steps c and e read the full suite's result for their
    # module instead of running it a second time
    def _counting(self, root, name, fail=False):
        (root / "tests" / f"{name}.py").write_text(
            "import os, unittest\n"
            "class T(unittest.TestCase):\n"
            "    def test_it(self):\n"
            f"        open(os.path.join({str(root)!r}, {name + '.runs'!r}), 'a').write('x')\n"
            + ("        self.fail('step module fails')\n" if fail else ""))

    def test_the_smoke_and_js_modules_run_once_and_their_steps_pass(self):
        root = self._repo(failing_test=False, doctor_rc=0)
        for name in ("test_ui_smoke", "test_extension_background"):
            self._counting(root, name)
        p = self._run(root, 0, quiet=True)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("PASS   tests/test_ui_smoke.py", p.stdout)
        self.assertIn("PASS   tests/test_extension_background.py", p.stdout)
        for name in ("test_ui_smoke", "test_extension_background"):
            self.assertEqual((root / f"{name}.runs").read_text(), "x", f"{name} ran once")

    def test_a_failing_smoke_or_js_module_fails_its_own_step(self):
        for name, label in (("test_ui_smoke", "tests/test_ui_smoke.py"),
                            ("test_extension_background", "tests/test_extension_background.py")):
            with self.subTest(name):
                root = self._repo(failing_test=False, doctor_rc=0)
                self._counting(root, name, fail=True)
                p = self._run(root, 0, quiet=True)
                self.assertNotEqual(p.returncode, 0)
                self.assertIn(f"FAIL   {label}", p.stdout)

    def _step_module(self, root, body):
        (root / "tests" / "test_ui_smoke.py").write_text("import os, unittest\n" + body)

    def test_a_crashed_group_fails_its_step_even_when_other_groups_finished(self):
        root = self._repo(failing_test=False, doctor_rc=0)
        self._step_module(root, "import signal\n"
                                "class T(unittest.TestCase):\n"
                                "    def test_it(self):\n"
                                "        os.kill(os.getpid(), signal.SIGKILL)\n")
        p = self._run(root, 0, quiet=True)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("FAIL   tests/test_ui_smoke.py (its group of the full suite did not finish)",
                      p.stdout)

    def test_a_failing_setupmodule_fails_its_step(self):
        root = self._repo(failing_test=False, doctor_rc=0)
        self._step_module(root, "def setUpModule():\n"
                                "    raise RuntimeError('module fixture')\n"
                                "class T(unittest.TestCase):\n"
                                "    def test_it(self):\n"
                                "        pass\n")
        p = self._run(root, 0, quiet=True)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("FAIL   tests/test_ui_smoke.py\n", p.stdout)

    def test_the_gate_never_opens_a_window_on_the_screen(self):
        # test windows popped up while they worked
        root = self._repo(failing_test=False, doctor_rc=0)
        self._step_module(root, "class T(unittest.TestCase):\n"
                                "    def test_it(self):\n"
                                f"        open({str(root / 'qpa')!r}, 'w').write("
                                "os.environ.get('QT_QPA_PLATFORM', '') + '|' + "
                                "os.environ.get('DBUS_SESSION_BUS_ADDRESS', ''))\n")
        p = self._run(root, 0, quiet=True, extra_env={
            "QT_QPA_PLATFORM": "xcb", "DBUS_SESSION_BUS_ADDRESS": "unix:path=/nowhere"})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual((root / "qpa").read_text(), "offscreen|")

    def test_slice_profile_reaches_the_export_check(self):
        root = self._repo(failing_test=False, doctor_rc=0)
        p = self._run(root, 0, quiet=True, extra_args=["--slice"])
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("profile: slice", p.stdout)
        self.assertEqual((root / "tools" / "profile_seen").read_text().strip(), "slice")
        self.assertIn("PASS   python -m unittest discover -s tests", p.stdout,
                      "the outer slice run keeps the full suite")

    def test_inside_the_export_the_slice_profile_skips_suite_and_floor(self):
        # a failing test and an impossible floor: neither may run there
        root = self._repo(failing_test=True, doctor_rc=0, min_tests=99)
        p = self._run(root, 0, quiet=True,
                      extra_env={"HAULBAY_IN_PUBLIC_EXPORT_CHECK": "1",
                                 "HAULBAY_GATE_PROFILE": "slice"})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn("discover -s tests", p.stdout)
        self.assertNotIn("test-count floor", p.stdout)
        self.assertIn("PASS   tests/test_ui_smoke.py", p.stdout)
        self.assertIn("python -m app.main --doctor", p.stdout)

    def test_an_unknown_argument_is_refused(self):
        root = self._repo(failing_test=False, doctor_rc=0)
        p = self._run(root, 0, quiet=True, extra_args=["--fast"])
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("--fast", p.stdout + p.stderr)

    def test_a_crashed_suite_keeps_its_log_with_every_thread(self):
        root = self._repo(failing_test=False, doctor_rc=0)
        (root / "tests" / "test_crash.py").write_text(
            CRASH_PRELUDE +
            "class Crash(unittest.TestCase):\n"
            "    def test_crash(self):\n"
            "        threading.Thread(target=threading.Event().wait, daemon=True,\n"
            "                         name='bystander').start()\n"
            "        ctypes.string_at(0)\n")
        keep = root / "kept"
        keep.mkdir()
        p = self._run(root, 0, quiet=True, extra_env={"TMPDIR": str(keep)})
        self.assertNotEqual(p.returncode, 0)
        logs = list(keep.glob("haulbay-verify-crash-*.log"))
        self.assertEqual(len(logs), 1, p.stdout + p.stderr)
        self.assertIn(str(logs[0]), p.stdout)
        text = logs[0].read_text()
        self.assertIn("Fatal Python error", text)
        # "Thread 0x.." for the bystander and "Current thread 0x.." (faulthandler);
        # Python 3.12 prints no thread names, so the bystander is found by its wait
        self.assertRegex(text, r"(?m)^Thread 0x[0-9a-f]+.*\n(  File .*\n)*  File .* in wait$",
                         "every thread's stack, not only the crashing one")
        self.assertIn("Current thread 0x", text)

    @unittest.skipUnless(sys.platform.startswith("linux"), "prctl is Linux-only")
    def test_the_deliberate_crash_makes_no_system_crash_report(self):
        # a dumpable crash reaches the system crash reporter, which saves a
        # report and shows an "internal error" popup on every gate run
        p = subprocess.run(
            [sys.executable, "-c",
             CRASH_PRELUDE + "print(ctypes.CDLL(None).prctl(3, 0, 0, 0, 0))\n"],
            capture_output=True, text=True, timeout=30)
        self.assertEqual(p.stdout.strip(), "0", "PR_GET_DUMPABLE " + p.stdout + p.stderr)


class GateLockTest(GateCase):
    """One gate at a time on the machine; a second one waits."""

    @linux_only("verify.sh is a bash script; flock is util-linux")
    def test_a_second_gate_waits_for_the_first_then_runs(self):
        root = self._repo(failing_test=False, doctor_rc=0)
        lock = root / "gate.lock"
        # its own process group, so `stop` ends flock AND its
        # sleep child, which holds the lock too (killing flock alone cost 57 s)
        holder = subprocess.Popen(["flock", str(lock), "sleep", "60"], start_new_session=True)

        def stop():
            try:
                os.killpg(holder.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            holder.wait()
        self.addCleanup(stop)
        while subprocess.run(["flock", "-n", str(lock), "true"]).returncode == 0:
            pass                                    # until the holder has it
        env = {k: v for k, v in os.environ.items() if k != "HAULBAY_GATE_LOCKED"}
        env.update(HAULBAY_GATE_LOCK_FILE=str(lock), QT_QPA_PLATFORM="offscreen",
                   FAKE_DOCTOR_RC="0")
        env.pop("HAULBAY_IN_PUBLIC_EXPORT_CHECK", None)
        waiting = subprocess.run(["timeout", "3", "bash", str(root / "verify.sh"), "--quiet"],
                                 capture_output=True, text=True, env=env, cwd=str(root))
        self.assertEqual(waiting.returncode, 124, waiting.stdout + waiting.stderr)
        self.assertIn("waiting for it to finish", waiting.stdout)
        self.assertFalse((root / "tools" / "public_check_ran").exists(), "it did not start")
        stop()
        p = subprocess.run(["bash", str(root / "verify.sh"), "--quiet"], capture_output=True,
                           text=True, env=env, cwd=str(root), timeout=120)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("profile: full", p.stdout)


if __name__ == "__main__":
    unittest.main()
