"""--doctor report format and diagnostics.

Runs the real checks against a sandboxed HOME (so the manifest check fails the
way it does on a fresh machine) and against a registered install.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.store import settings as cfg
from app import doctor
from tests.platform_skips import linux_only  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


class FormatReportTest(unittest.TestCase):
    def test_report_shape(self):
        checks = [
            doctor.Check("ffmpeg", True, "ffmpeg 7.0.2 at /usr/bin/ffmpeg"),
            doctor.Check("Output folder", False, "'/x' is not writable (EACCES). "
                                          "Fix: choose another folder."),
        ]
        text = doctor.format_report(checks)
        lines = text.splitlines()
        self.assertEqual(lines[0], "Haulbay self-check")
        self.assertIn("ffmpeg", lines[2])
        self.assertIn("OK", lines[2])
        self.assertIn("/usr/bin/ffmpeg", lines[2])
        self.assertIn("FAIL", lines[3])
        self.assertIn("Fix:", text)
        self.assertEqual(lines[-1], "Result: 1 of 2 checks passed.")


class DoctorChecksTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="sg-doc-")
        self.runtime = os.path.join(self.home, "runtime")
        os.makedirs(self.runtime, mode=0o700)
        self.addCleanup(lambda: shutil.rmtree(self.home, ignore_errors=True))
        env = dict(os.environ)
        env["HOME"] = self.home
        env["XDG_RUNTIME_DIR"] = self.runtime
        env.pop("HAULBAY_SOCK", None)
        env["PATH"] = os.environ.get("PATH", "")
        self.env = env

    def _run_cli(self, *extra):
        return subprocess.run(
            [sys.executable, "-m", "app.main", "--doctor", *extra],
            capture_output=True, text=True, env=self.env, timeout=200,
            cwd=str(ROOT))

    @linux_only("the Linux doctor lines (manifest, socket wrapper, Firefox build); Windows: test_doctor.WindowsDoctorTest")
    def test_missing_manifest_and_wrapper_are_reported_with_fixes(self):
        # a sandboxed HOME without the native-messaging host registered
        p = self._run_cli()
        self.assertEqual(p.returncode, 1)
        lines = {l.split("  ")[0]: l for l in p.stdout.splitlines()
                 if l and not l.startswith(" ")}
        manifest_line = next(l for l in p.stdout.splitlines()
                             if l.startswith("Native messaging"))
        self.assertIn("FAIL", manifest_line)
        self.assertIn("is missing", manifest_line)
        self.assertIn("./install.sh", manifest_line)
        channel_line = next(l for l in p.stdout.splitlines()
                           if l.startswith("Extension channel"))
        self.assertIn("FAIL", channel_line)
        self.assertIn("install.sh", channel_line)
        ffmpeg_line = next(l for l in p.stdout.splitlines() if l.startswith("ffmpeg"))
        self.assertIn("OK", ffmpeg_line)
        pyside_line = next(l for l in p.stdout.splitlines()
                           if l.startswith("Python + PySide6"))
        self.assertIn("OK", pyside_line)
        folder_line = next(l for l in p.stdout.splitlines()
                           if l.startswith("Output folder"))
        self.assertIn("OK", folder_line)

    def test_output_folder_check_writes_nothing(self):
        missing = os.path.join(self.home, "new", "nested")
        check = next(c for c in doctor.run_checks(
            cfg.Settings(output_dir=missing)) if c.name == "Output folder")
        self.assertTrue(check.ok, check.detail)
        self.assertIn("will be created", check.detail)
        self.assertFalse(Path(missing).exists(),
                         "--doctor must not create the output folder")

        existing = os.path.join(self.home, "existing")
        os.makedirs(existing)
        check = next(c for c in doctor.run_checks(
            cfg.Settings(output_dir=existing)) if c.name == "Output folder")
        self.assertTrue(check.ok, check.detail)
        self.assertEqual(os.listdir(existing), [],
                         "--doctor must not leave a probe file")

    def test_doctor_leaves_home_and_state_untouched(self):
        fake_home = tempfile.mkdtemp(prefix="sg-doc-home-")
        self.addCleanup(lambda: shutil.rmtree(fake_home, ignore_errors=True))
        planted = {
            ".mozilla/native-messaging-hosts/haulbay.json":
                '{"name":"haulbay","path":"/missing/wrapper"}\n',
            ".local/state/haulbay/jobs/keep-me/job.json":
                '{"title":"CANARY-JOB"}\n',
            ".local/state/haulbay/history.db": "CANARY-HISTORY\n",
            ".config/haulbay/settings.json":
                '{"output_dir":"%s/Videos"}\n' % fake_home,
            ".cache/haulbay/canary.txt": "CANARY-CACHE\n",
            "sentinel.txt": "do not touch\n",
        }
        for rel, text in planted.items():
            path = Path(fake_home, rel)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

        def snapshot():
            out = {}
            for root, dirs, files in os.walk(fake_home):
                for name in dirs + files:
                    p = Path(root, name)
                    rel = str(p.relative_to(fake_home))
                    if p.is_file():
                        out[rel] = ("file", p.read_bytes(), p.stat().st_mtime_ns)
                    else:
                        out[rel] = ("dir",)
            return out

        env = dict(os.environ)
        env["HOME"] = fake_home
        env["XDG_RUNTIME_DIR"] = os.path.join(fake_home, "runtime")
        os.makedirs(env["XDG_RUNTIME_DIR"], exist_ok=True)
        before = snapshot()
        for key in ("XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME",
                    "HAULBAY_STATE_DIR", "HAULBAY_SOCK"):
            env.pop(key, None)
        p = subprocess.run(
            [sys.executable, "-m", "app.main", "--doctor"],
            capture_output=True, text=True, env=env, timeout=200,
            cwd=str(ROOT))
        self.assertIn("Haulbay self-check", p.stdout)
        self.assertEqual(snapshot(), before,
                         "--doctor wrote inside HOME or state dirs")

    @linux_only("a folder made read-only with chmod 0500 (Windows ignores a folder's read-only flag)")
    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0,   # no geteuid on Windows
                     "running as root: a 0500 folder is still writable")
    def test_read_only_output_folder_fails_with_fix(self):
        readonly = os.path.join(self.home, "locked")
        os.makedirs(readonly)
        os.chmod(readonly, 0o500)
        self.addCleanup(lambda: os.chmod(readonly, 0o700))
        check = next(c for c in doctor.run_checks(
            cfg.Settings(output_dir=readonly)) if c.name == "Output folder")
        self.assertFalse(check.ok)
        self.assertIn("Fix:", check.detail)

    @linux_only("the Linux doctor lines (manifest, socket wrapper, Firefox build); Windows: test_doctor.WindowsDoctorTest")
    def test_cli_exit_code_and_format(self):
        p = self._run_cli()
        self.assertEqual(p.returncode, 1)   # manifest + channel FAIL here
        text = p.stdout
        self.assertIn("Haulbay self-check", text)
        self.assertIn("Result:", text)
        self.assertIn("Native messaging manifest", text)
        self.assertIn("FAIL", text)
        self.assertIn("install.sh", text)

    def _repo_wrapper_state(self):
        repo_wrapper = ROOT / "run-haulbay.sh"
        if not repo_wrapper.exists():
            return None
        st = repo_wrapper.stat()
        return (st.st_mtime_ns, st.st_size)

    @linux_only("registers the host with the bash from-source installer (the Linux install)")
    def test_registered_install_reports_ok(self):
        # register the host exactly like install.sh would, then re-check;
        # the repo's run-haulbay.sh is never rewritten
        repo_before = self._repo_wrapper_state()
        p = subprocess.run(["bash", str(ROOT / "install.sh"),
                            "--no-pip", "--no-desktop", "--dry-run"],
                           capture_output=True, text=True, env=self.env,
                           timeout=200, cwd=str(ROOT))
        self.assertEqual(p.returncode, 0, p.stderr)
        # a temp wrapper: the repo's generated run-haulbay.sh stays untouched
        p = subprocess.run(["bash", str(ROOT / "install.sh"),
                            "--no-pip", "--no-desktop", "--host-js",
                            str(Path(self.home, "run-haulbay.sh"))],
                           capture_output=True, text=True, env=self.env,
                           timeout=200, cwd=str(ROOT))
        self.assertEqual(p.returncode, 0, p.stderr)
        manifest = Path(self.home, ".mozilla", "native-messaging-hosts",
                        "haulbay.json")
        self.assertTrue(manifest.is_file())
        data = json.loads(manifest.read_text())
        wrapper = Path(data["path"])
        self.assertTrue(wrapper.is_file())
        self.assertTrue(os.access(wrapper, os.X_OK))

        p = self._run_cli()
        out = p.stdout
        self.assertIn("Native messaging manifest", out)
        manifest_line = next(l for l in out.splitlines()
                             if l.startswith("Native messaging"))
        self.assertIn("OK", manifest_line)
        channel_line = next(l for l in out.splitlines()
                            if l.startswith("Extension channel"))
        self.assertIn("OK", channel_line)
        # the wrapper answering "app not running" counts as a working channel
        self.assertEqual(p.returncode, 0, out)
        self.assertEqual(self._repo_wrapper_state(), repo_before,
                         "the test rewrote the repo's run-haulbay.sh")

    @linux_only("registers the host with the bash from-source installer (the Linux install)")
    def test_registered_install_points_at_a_temp_wrapper(self):
        """The doctor's install fixture registers a
        wrapper inside the temp HOME, never the repo's run-haulbay.sh."""
        repo_before = self._repo_wrapper_state()
        temp_wrapper = Path(self.home, "run-haulbay.sh")
        p = subprocess.run(["bash", str(ROOT / "install.sh"), "--no-pip",
                            "--no-desktop", "--host-js", str(temp_wrapper)],
                           capture_output=True, text=True, env=self.env,
                           timeout=200, cwd=str(ROOT))
        self.assertEqual(p.returncode, 0, p.stderr)
        manifest = Path(self.home, ".mozilla", "native-messaging-hosts",
                        "haulbay.json")
        self.assertEqual(json.loads(manifest.read_text())["path"], str(temp_wrapper))
        self.assertTrue(temp_wrapper.is_file())
        self.assertEqual(self._repo_wrapper_state(), repo_before)


class FolderLinesTest(unittest.TestCase):
    """One line per distinct save folder, named
    by its categories, and the doctor creates nothing (read-only)."""

    def test_one_line_per_folder_named_by_its_categories(self):
        from app.core.categories import CATEGORIES
        work = Path(tempfile.mkdtemp(prefix="hb-doc-dirs-"))
        self.addCleanup(shutil.rmtree, work, True)
        (work / "rest").mkdir()
        dirs = {c: str(work / "rest") for c in CATEGORIES}
        dirs["Video"] = str(work / "not-yet" / "videos")
        from tests.helpers import sandboxed_xdg
        with sandboxed_xdg():           # the other checks look at HOME
            checks = [c for c in doctor.run_checks(cfg.Settings(category_dirs=dirs))
                      if c.name == "Output folder"]
        self.assertEqual(len(checks), 2)
        video = next(c for c in checks if c.detail.startswith("Video: "))
        self.assertIn("will be created on the first download", video.detail)
        rest = next(c for c in checks if not c.detail.startswith("Video: "))
        self.assertTrue(rest.detail.startswith(", ".join(c for c in CATEGORIES if c != "Video")))
        self.assertTrue(all(c.ok for c in checks))
        self.assertFalse((work / "not-yet").exists(), "the doctor created a folder")


class FirefoxTypeCheckTest(unittest.TestCase):
    """--doctor names the Firefox build and warns for the unverified
    ones. detect_firefox_types is mocked so the assertions hold everywhere."""

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="sg-doc-ff-")
        self.addCleanup(lambda: shutil.rmtree(self.home, ignore_errors=True))
        self._old_home = os.environ.get("HOME")

        def restore():
            if self._old_home is not None:
                os.environ["HOME"] = self._old_home

        self.addCleanup(restore)
        os.environ["HOME"] = self.home
        os.environ.pop("HAULBAY_SOCK", None)

    def _run_cli(self, *extra):
        return subprocess.run(
            [sys.executable, "-m", "app.main", "--doctor", *extra],
            capture_output=True, text=True, env=dict(os.environ), timeout=200,
            cwd=str(ROOT))

    def test_clean_profile_is_reported_as_the_supported_build(self):
        with mock.patch.object(doctor, "detect_firefox_types",
                               return_value=[]):
            check = doctor.check_firefox_type()
            self.assertTrue(check.ok, check.detail)
            self.assertFalse(check.warn)
            self.assertIn("deb/tarball", check.detail)
            self.assertIn("supported", check.detail)
            report = doctor.format_report([check])
            self.assertIn("OK", report)

    def test_snap_is_informational_not_a_warning(self):
        with mock.patch.object(doctor, "detect_firefox_types",
                               return_value=["snap"]):
            check = doctor.check_firefox_type()
            self.assertTrue(check.ok, "snap must not fail the doctor")
            self.assertFalse(check.warn, "snap is verified, not a warning")
            self.assertIn("Snap", check.detail)
            self.assertIn("verified", check.detail.lower())
            self.assertIn("Firefox 155 snap", check.detail)
            report = doctor.format_report([check])
            self.assertIn("OK", report)
            self.assertNotIn("WARN", report)

    def test_flatpak_still_warns_as_unverified(self):
        with mock.patch.object(doctor, "detect_firefox_types",
                               return_value=["flatpak"]):
            check = doctor.check_firefox_type()
            self.assertTrue(check.ok, "a warning must not fail the doctor")
            self.assertTrue(check.warn)
            self.assertIn("Flatpak", check.detail)
            self.assertIn("unverified", check.detail.lower())
            self.assertIn("not supported", check.detail.lower())
            self.assertIn(".deb", check.detail)
            report = doctor.format_report([check])
            self.assertIn("WARN", report)

    def test_snap_plus_flatpak_warns_for_flatpak_only(self):
        with mock.patch.object(doctor, "detect_firefox_types",
                               return_value=["snap", "flatpak"]):
            check = doctor.check_firefox_type()
            self.assertTrue(check.ok, "a warning must not fail the doctor")
            self.assertTrue(check.warn)
            self.assertIn("Snap", check.detail)
            self.assertIn("Flatpak", check.detail)
            report = doctor.format_report([check])
            self.assertIn("WARN", report)

    def test_report_contains_the_firefox_type_line(self):
        report = doctor.format_report([
            doctor.Check("Firefox build", True, "classic deb/tarball profile"),
        ])
        self.assertIn("Firefox build", report)
        self.assertIn("deb/tarball", report)

    @linux_only("the doctor's wrapper check is Linux-only (a script run directly, select on a pipe, the Linux manifest folders); a Windows doctor check is an open item")
    def test_wrapper_check_sends_hello_and_accepts_welcome(self):
        from app import doctor

        root = tempfile.mkdtemp(prefix="sg-doc-hello-")
        self.addCleanup(lambda: __import__("shutil").rmtree(root, ignore_errors=True))
        wrapper = Path(root) / "wrapper.py"
        wrapper.write_text(
            "#!/usr/bin/env python3\n"
            "import json, struct, sys\n"
            "n = struct.unpack('<I', sys.stdin.buffer.read(4))[0]\n"
            "msg = json.loads(sys.stdin.buffer.read(n))\n"
            "assert msg['type'] == 'hello', msg\n"
            "assert msg['protocol'] == 2, msg\n"
            "out = json.dumps({'v': 2, 'type': 'welcome'}).encode()\n"
            "sys.stdout.buffer.write(struct.pack('<I', len(out)) + out)\n"
            "sys.stdout.buffer.flush()\n")
        wrapper.chmod(0o755)
        manifest = Path(root) / "haulbay.json"
        manifest.write_text(json.dumps({"path": str(wrapper)}))
        with mock.patch.object(doctor, "manifest_candidates",
                               return_value=[manifest]):
            check = doctor._check_wrapper()
        self.assertTrue(check.ok, check.detail)
        self.assertIn("answered", check.detail)

    def _run_cli_with_kinds(self, kinds):
        """Run the real --doctor entry point with detection mocked, so the
        result never depends on the machine running the tests."""
        script = (
            "import sys\n"
            "from app import doctor, main\n"
            f"doctor.detect_firefox_types = lambda: {kinds!r}\n"
            "sys.argv = ['app.main', '--doctor']\n"
            "raise SystemExit(main.main())\n"
        )
        return subprocess.run([sys.executable, "-c", script],
                              capture_output=True, text=True, timeout=200,
                              env=dict(os.environ), cwd=str(ROOT))

    @linux_only("the Linux doctor lines (manifest, socket wrapper, Firefox build); Windows: test_doctor.WindowsDoctorTest")
    def test_cli_reports_snap_as_verified(self):
        p = self._run_cli_with_kinds(["snap"])
        line = next((l for l in p.stdout.splitlines()
                     if l.startswith("Firefox build")), None)
        self.assertIsNotNone(line, p.stdout)
        self.assertIn("OK", line)
        self.assertIn("Snap", line)
        self.assertIn("verified", line.lower())

    @linux_only("the Linux doctor lines (manifest, socket wrapper, Firefox build); Windows: test_doctor.WindowsDoctorTest")
    def test_cli_warns_for_flatpak(self):
        p = self._run_cli_with_kinds(["flatpak"])
        line = next((l for l in p.stdout.splitlines()
                     if l.startswith("Firefox build")), None)
        self.assertIsNotNone(line, p.stdout)
        self.assertIn("WARN", line)
        self.assertIn("unverified", line.lower())

    @linux_only("the Linux doctor lines (manifest, socket wrapper, Firefox build); Windows: test_doctor.WindowsDoctorTest")
    def test_cli_reports_the_supported_build(self):
        p = self._run_cli_with_kinds([])
        line = next((l for l in p.stdout.splitlines()
                     if l.startswith("Firefox build")), None)
        self.assertIsNotNone(line, p.stdout)
        self.assertIn("OK", line)
        self.assertIn("deb/tarball", line)


class WindowsDoctorTest(unittest.TestCase):
    """On Windows the doctor read the Linux ~/.mozilla manifest,
    ran the socket wrapper and named snap/flatpak. Its Windows lines: the
    registry entry Firefox reads, the app's named pipe, no Firefox build line,
    ffmpeg's fix in Windows words. Runs on every system (fakes)."""

    def setUp(self):
        from app.platform.windows import winapi
        from tests.win_fakes import FakeWinreg
        self.reg = FakeWinreg()
        patch = mock.patch.object(winapi, "winreg", return_value=self.reg)
        patch.start()
        self.addCleanup(patch.stop)
        self.folder = Path(tempfile.mkdtemp(prefix="sg-doctor-win-"))
        self.addCleanup(shutil.rmtree, self.folder, True)

    def install(self):
        # what the installer writes: the manifest beside a relative host, HKLM
        from app import ADDON_ID
        manifest = self.folder / "haulbay.json"
        manifest.write_text(json.dumps({"name": "haulbay", "path": "haulbay-host.exe",
                                        "type": "stdio", "allowed_extensions": [ADDON_ID]}),
                            encoding="utf-8")
        self.reg.set_machine(r"Software\Mozilla\NativeMessagingHosts\haulbay", str(manifest))

    def test_firefox_connection_reads_the_registry_entry_and_its_host(self):
        check = doctor.check_windows_firefox()
        self.assertEqual(check.name, "Firefox connection")
        self.assertFalse(check.ok)
        self.assertIn("reinstall Haulbay", check.detail)
        self.install()                       # the host program is missing
        check = doctor.check_windows_firefox()
        self.assertFalse(check.ok)
        self.assertIn("reinstall Haulbay", check.detail)
        (self.folder / "haulbay-host.exe").write_bytes(b"MZ")
        check = doctor.check_windows_firefox()
        self.assertTrue(check.ok, check.detail)
        self.assertIn("haulbay-host.exe", check.detail)

    def channel(self, outcome):
        from app.platform import channel
        with mock.patch.object(channel, "connect", side_effect=outcome):
            return doctor.check_windows_channel()

    def test_the_channel_answers_or_the_app_is_simply_not_running(self):
        conn = mock.Mock()
        check = self.channel([conn])
        self.assertEqual(check.name, "Extension channel")
        self.assertTrue(check.ok, check.detail)
        conn.close.assert_called_once_with()
        check = self.channel(FileNotFoundError(2, "no pipe"))   # the add-on starts it
        self.assertTrue(check.ok, check.detail)
        self.assertIn("not running", check.detail)
        check = self.channel(PermissionError(5, "another account"))
        self.assertFalse(check.ok)
        self.assertIn("another account", check.detail)
        check = self.channel(TimeoutError("busy"))   # running, every instance in use
        self.assertTrue(check.ok, check.detail)
        self.assertIn("busy", check.detail)
        check = self.channel(OSError(231, "broken"))
        self.assertFalse(check.ok)
        self.assertIn("Fix:", check.detail)

    def test_the_windows_lines_replace_the_linux_ones(self):
        import app.platform as system
        from app.media import tools
        stub = doctor.Check("stub", True, "")
        with mock.patch.object(system, "SYSTEM", "win32"), \
                mock.patch.object(doctor, "_check_output_dirs", return_value=[]), \
                mock.patch.object(doctor, "check_chromium",
                                  return_value=doctor.Check("Chrome-family connection", True, "")), \
                mock.patch.object(doctor, "check_windows_channel",
                                  return_value=doctor.Check("Extension channel", True, "")), \
                mock.patch.object(doctor, "check_page_reader", return_value=stub), \
                mock.patch.object(tools, "find_tool", return_value=None):
            checks = doctor.run_checks(cfg.Settings())
        self.assertEqual([c.name for c in checks],
                         ["Python + PySide6", "ffmpeg", "stub", "Firefox connection",
                          "Chrome-family connection", "Extension channel"])
        ffmpeg = checks[1].detail
        self.assertIn("reinstall Haulbay", ffmpeg)
        self.assertNotIn("apt", ffmpeg)


class ManifestWrapperTest(unittest.TestCase):
    """A manifest whose wrapper is gone is a FAIL, and
    main() runs the checks only once."""

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="sg-doc-manifest-")
        self.addCleanup(lambda: shutil.rmtree(self.home, ignore_errors=True))
        self.manifest = Path(self.home, "native-messaging-hosts", "haulbay.json")
        self.manifest.parent.mkdir(parents=True)
        self.wrapper = Path(self.home, "run-haulbay.sh")

    def _check(self):
        with mock.patch.object(doctor, "manifest_candidates",
                               return_value=[self.manifest]):
            return doctor._check_manifest()

    def test_manifest_with_missing_wrapper_fails(self):
        self.manifest.write_text(json.dumps({"path": str(self.wrapper)}))
        check = self._check()
        self.assertFalse(check.ok, check.detail)
        self.assertIn("does not exist", check.detail)
        self.assertIn("run ./install.sh in the project folder", check.detail)

    def test_manifest_with_wrapper_ok(self):
        self.wrapper.write_text("#!/bin/sh\n")
        self.manifest.write_text(json.dumps({"path": str(self.wrapper)}))
        check = self._check()
        self.assertTrue(check.ok, check.detail)

    def test_main_runs_checks_once(self):
        import contextlib
        import io

        calls = []

        def fake_checks():
            calls.append(1)
            return [doctor.Check("ffmpeg", True, "fake")]

        with mock.patch.object(doctor, "run_checks", side_effect=fake_checks), \
                contextlib.redirect_stdout(io.StringIO()):
            rc = doctor.main([])
        self.assertEqual(rc, 0)
        self.assertEqual(len(calls), 1, "run_checks ran more than once")


if __name__ == "__main__":
    unittest.main()
