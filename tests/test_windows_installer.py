"""The Windows installer script, read as text (it is
built on Windows only). Machine-wide: admin and 64-bit mode, so it goes to
C:\\Program Files\\Haulbay; the Firefox entry is the installer's HKLM key
naming a manifest in the program folder; per-user parts (the start task)
are made by the app as the original user; the AppId never changes; the
version is passed in, never written in the script."""

import json
import re
import unittest
from pathlib import Path

from app import ADDON_ID, NATIVE_HOST_MANIFEST_NAME
from app.platform import register, spawn
from app.platform.windows import lock

ROOT = Path(__file__).resolve().parent.parent
ISS = ROOT / "packaging" / "windows" / "haulbay.iss"
MANIFEST = ROOT / "packaging" / "windows" / "haulbay.json"
APP_ID = "{{3B0A11B0-C437-49EE-88F6-198DC68441D3}"


def setup_value(text: str, name: str) -> str | None:
    m = re.search(rf"^{name}=(.*)$", text, re.M)
    return m.group(1).strip() if m else None


def section(text: str, name: str) -> list[str]:
    m = re.search(rf"^\[{name}\]\n(.*?)(?=^\[|\Z)", text, re.M | re.S)
    lines = m.group(1).splitlines() if m else []
    return [ln for ln in lines if ln.strip() and not ln.lstrip().startswith(";")]


class InstallerScriptTest(unittest.TestCase):
    def setUp(self):
        self.text = ISS.read_text(encoding="utf-8")

    def test_machine_wide_in_64_bit_mode(self):
        self.assertEqual(setup_value(self.text, "PrivilegesRequired"), "admin")
        self.assertEqual(setup_value(self.text, "ArchitecturesAllowed"), "x64compatible")
        self.assertEqual(setup_value(self.text, "ArchitecturesInstallIn64BitMode"), "x64compatible")
        self.assertEqual(setup_value(self.text, "DefaultDirName"), r"{autopf}\Haulbay")

    def test_the_app_id_and_the_mutex_never_change(self):
        self.assertEqual(setup_value(self.text, "AppId"), APP_ID)
        self.assertEqual(setup_value(self.text, "AppMutex"), lock.MUTEX_NAME)

    def test_the_version_is_passed_in_never_written(self):
        from app import __version__
        self.assertEqual(setup_value(self.text, "AppVersion"), "{#AppVersion}")
        self.assertNotIn(__version__, self.text, "the app's version written in the script")

    def test_the_firefox_entry_is_the_installers_hklm_key(self):
        rows = section(self.text, "Registry")
        self.assertEqual(len(rows), 1, rows)
        row = rows[0]
        self.assertIn("Root: HKLM;", row)
        self.assertIn(rf'Subkey: "Software\Mozilla\NativeMessagingHosts\{NATIVE_HOST_MANIFEST_NAME}"',
                      row)
        self.assertIn('ValueName: ""', row)
        self.assertIn(rf'ValueData: "{{app}}\{NATIVE_HOST_MANIFEST_NAME}.json"', row)
        self.assertIn("uninsdeletekey", row)
        files = section(self.text, "Files")
        self.assertTrue(any(f'Source: "{MANIFEST.name}"' in f and 'DestDir: "{app}"' in f
                            for f in files), files)

    def test_the_manifest_is_the_apps_own_with_the_host_beside_it(self):
        data = json.loads(MANIFEST.read_text(encoding="utf-8"))
        want = register.manifest(Path(spawn.HOST_PROGRAM + ".exe"))
        self.assertEqual(data, want)
        self.assertEqual(data["path"], "haulbay-host.exe", "relative to the manifest (MDN, Windows)")
        self.assertEqual(data["allowed_extensions"], [ADDON_ID])

    def test_per_user_parts_run_as_the_original_user(self):
        register_run = [r for r in section(self.text, "Run") if '"--register"' in r]
        self.assertEqual(len(register_run), 1)
        self.assertIn("runasoriginaluser", register_run[0])
        self.assertNotIn("HKCU", self.text)

    def test_update_mode_hands_over_and_relaunches_as_the_user(self):
        # /HAULBAYUPDATE=<folder> from the app;
        # the elevated setup writes `started` there, then waits (bounded) for
        # Haulbay's mutex BEFORE Inno's own AppMutex check (which would abort
        # a silent run), and relaunches Haulbay as the original user
        run = section(self.text, "Run")
        relaunch = [line for line in run if "--after-update" in line]
        self.assertEqual(len(relaunch), 1)
        for flag in ("postinstall", "runasoriginaluser", "nowait"):
            self.assertIn(flag, relaunch[0])
        self.assertNotIn("skipifsilent", relaunch[0])
        self.assertIn("Check: IsUpdateMode", relaunch[0])
        start = [line for line in run if 'Description: "Start Haulbay"' in line]
        self.assertIn("skipifsilent", start[0], "the normal start stays out of a silent run")
        code = "\n".join(section(self.text, "Code"))
        self.assertIn("ExpandConstant('{param:HAULBAYUPDATE|}')", code)
        self.assertIn("function InitializeSetup(): Boolean;", code)
        self.assertIn("SaveStringToFile(AddBackslash(Folder) + 'started'", code)
        self.assertIn("CheckForMutexes('Local\\Haulbay-instance')", code)
        self.assertRegex(code, r"Waited < 600")
        self.assertRegex(code, r"could not write the started file'\);\s*Result := False;")
        self.assertEqual(setup_value(self.text, "AppMutex"), "Local\\Haulbay-instance")

    def test_no_home_paths_or_names(self):
        for text in (self.text, MANIFEST.read_text(encoding="utf-8")):
            self.assertNotRegex(text, r"(?i)[a-z]:\\users\\|/home/|\\appdata\\")


class UninstallInUseTest(unittest.TestCase):
    """Firefox keeps haulbay-host.exe running from the
    program folder, so the uninstall first deals with Haulbay's own running
    programs: only haulbay.exe and haulbay-host.exe, and only those whose
    file is under {app}; never Firefox or any other program."""

    def setUp(self):
        self.text = ISS.read_text(encoding="utf-8")
        self.code = self.text.split("[Code]", 1)[1]

    def test_only_haulbays_own_programs_under_the_program_folder_are_matched(self):
        queries = re.findall(r"ExecQuery\('([^']*(?:''[^']*)*)'\)", self.code)
        self.assertEqual(queries, ["SELECT ProcessId, ExecutablePath FROM Win32_Process WHERE "
                                   "Name = ''haulbay.exe'' OR Name = ''haulbay-host.exe''"])
        self.assertIn("Dir := Lowercase(AddBackslash(ExpandConstant('{app}')));", self.code)
        self.assertIn("(Pos(Dir, Lowercase(Path)) = 1)", self.code)
        # the one Terminate sits behind both checks; no taskkill, no Firefox by name
        self.assertEqual(self.code.count(".Terminate"), 1)
        self.assertLess(self.code.index("(Pos(Dir, Lowercase(Path)) = 1)"),
                        self.code.index(".Terminate"))
        self.assertNotIn("taskkill", self.text.lower())
        self.assertNotRegex(self.code.lower(), r"name\s*=\s*''firefox")

    def test_the_still_in_use_message_names_no_single_browser(self):
        # it named only Firefox, but a Chrome-family browser keeps
        # the helper open the same way
        start = self.code.index("Haulbay is still in use.")
        message = self.code[start:self.code.index("MB_RETRYCANCEL", start)]
        self.assertNotIn("Firefox", message)
        self.assertNotIn("Chrome", message)

    def test_the_user_is_asked_to_close_firefox_and_a_silent_uninstall_ends_them(self):
        start = self.code.index("function InitializeUninstall(): Boolean;")
        body = self.code[start:self.code.index("end;\n\nprocedure", start)]
        self.assertIn("Close your browser and Haulbay", body)
        self.assertIn("MB_RETRYCANCEL", body)
        self.assertIn("RunningPrograms(True)", body)          # silent: end them
        # ...again on each wait: Firefox may start a new host after the first end (review)
        self.assertNotIn("RunningPrograms(False) > 0) and (Waited", body)
        self.assertLess(body.index("RunningPrograms"), body.index("Also remove your Haulbay settings"))

    def test_a_file_still_in_use_is_deleted_at_the_next_restart(self):
        for line in re.findall(r"(?m)^Source: .*$", self.text):
            self.assertIn("uninsrestartdelete", line)


class WindowsIconTest(unittest.TestCase):
    """The programs and setup.exe carry Haulbay's mark, an
    .ico drawn by tools/build_icons.py --windows from the app's own mark."""

    ICO = ROOT / "packaging" / "windows" / "haulbay.ico"
    SIZES = (16, 24, 32, 48, 64, 128, 256)

    def test_the_ico_holds_every_size_as_a_png_of_that_size(self):
        import struct
        data = self.ICO.read_bytes()
        reserved, kind, count = struct.unpack("<HHH", data[:6])
        self.assertEqual((reserved, kind), (0, 1), "an icon, not a cursor")
        self.assertEqual(count, len(self.SIZES), "Qt's own writer keeps one image only")
        seen = []
        for i in range(count):
            w, h, _colours, _res, _planes, _bpp, size, offset = struct.unpack(
                "<BBBBHHII", data[6 + 16 * i:22 + 16 * i])
            png = data[offset:offset + size]
            self.assertEqual(len(png), size, "entry inside the file")
            self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
            px = struct.unpack(">II", png[16:24])
            self.assertEqual(px, (w or 256, h or 256), "0 in the directory means 256")
            seen.append(px[0])
        self.assertEqual(sorted(seen), list(self.SIZES))

    def test_both_programs_and_the_installer_use_it(self):
        spec = (ROOT / "packaging" / "haulbay.spec").read_text(encoding="utf-8")
        compile(spec, "haulbay.spec", "exec")   # still valid Python
        self.assertEqual(spec.count("icon=ICON"), 2, "haulbay and haulbay-host")
        self.assertIn('"windows" / "haulbay.ico"', spec)
        iss = ISS.read_text(encoding="utf-8")
        self.assertRegex(iss, r"(?m)^SetupIconFile=haulbay\.ico$")
        script = (ROOT / "tools" / "build_icons.py").read_text(encoding="utf-8")
        self.assertIn("--windows", script)


class HoldHostTest(unittest.TestCase):
    """The install check's stand-in for Firefox,
    `tools/host_hello.py --hold`, keeps a real host running from its folder,
    linked to a private stand-in app (never the real one), until it is ended."""

    def setUp(self):
        import importlib.util
        import os
        import tempfile
        from unittest import mock
        spec = importlib.util.spec_from_file_location("host_hello", ROOT / "tools" / "host_hello.py")
        self.hello = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.hello)
        tmp = tempfile.TemporaryDirectory(prefix="hb-hold-")
        self.addCleanup(tmp.cleanup)
        env = {name: os.path.join(tmp.name, name) for name in
               ("HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME", "XDG_RUNTIME_DIR",
                "APPDATA", "LOCALAPPDATA")}
        for path in env.values():
            os.makedirs(path, mode=0o700)
        env["PYTHONPATH"] = str(ROOT)          # the source host, from any working folder
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        import sys
        self.host = [sys.executable, "-m", "app.native_host"]

    def test_a_host_ended_from_outside_is_reported(self):
        import io
        from contextlib import redirect_stdout
        out = io.StringIO()
        with redirect_stdout(out):
            code = self.hello.hold(self.host, timeout=30, started=lambda proc: proc.terminate())
        self.assertEqual(code, 0, out.getvalue())
        self.assertIn("the host was ended", out.getvalue())

    def test_a_host_nobody_ends_is_reported_and_stopped(self):
        import io
        from contextlib import redirect_stdout
        seen = []
        with redirect_stdout(io.StringIO()):
            code = self.hello.hold(self.host, timeout=1, started=seen.append)
        self.assertEqual(code, 1)
        self.assertIsNotNone(seen[0].poll(), "the held host is stopped at the end")


class BuildScriptTest(unittest.TestCase):
    """tools/build_windows.ps1 with the spec (read as text): the exact,
    hashed Windows build tools, the licence texts beside the programs."""

    def setUp(self):
        self.text = (ROOT / "tools" / "build_windows.ps1").read_text(encoding="utf-8")

    def test_the_build_tools_are_the_hashed_windows_list(self):
        self.assertIn(r"packaging\requirements-build-windows.txt", self.text)
        install = next(ln for ln in self.text.splitlines() if "pip install" in ln and "-r" in ln)
        self.assertIn("--require-hashes", install)
        self.assertIn("--no-deps", install)

    def test_the_licences_are_collected_into_the_frozen_folder(self):
        command = r"& $py packaging\collect_licenses.py $source"
        self.assertGreater(self.text.index(command), self.text.index("PyInstaller --noconfirm"))

    def test_caches_stay_in_the_build_folder(self):
        for name in ("PIP_CACHE_DIR", "PYINSTALLER_CONFIG_DIR"):
            self.assertRegex(self.text, rf"\$env:{name} = .*\$venv")


class InstallCheckTest(unittest.TestCase):
    """tools/check_windows_install.ps1 (read as text)."""

    def setUp(self):
        self.text = (ROOT / "tools" / "check_windows_install.ps1").read_text(encoding="utf-8")

    def test_a_missing_task_is_an_answer_not_a_stop(self):
        """Windows PowerShell 5.1 turns a native program's error text into a
        stopping error under ErrorActionPreference Stop: the "no task left"
        checks would end the script instead of passing."""
        body = re.search(r"function TaskExists.*?\n\}", self.text, re.S).group(0)
        self.assertIn('$ErrorActionPreference = "Continue"', body)

    def test_the_app_runs_in_throw_away_folders_put_back_before_the_uninstall(self):
        """Review: the check's --no-ui run must not leave settings in the real
        profile; the uninstaller's --unregister needs the real folders back
        (in a sandbox it refuses to touch the real start task)."""
        start = self.text.index('"--no-ui"')
        before, after = self.text[:start], self.text[start:]
        for name in ("APPDATA", "LOCALAPPDATA"):
            self.assertRegex(before, rf"\$env:{name} = .*\$scratch")
            self.assertRegex(after[:after.index("unins000.exe")], rf"\$env:{name} = \$real{name}")

    def test_the_setup_log_path_is_quoted(self):
        """Windows PowerShell 5.1 joins -ArgumentList unquoted: a TEMP with a space."""
        self.assertIn('"/LOG=`"$env:TEMP\\haulbay-setup.log`""', self.text)

    def test_the_uninstall_is_waited_for_until_the_program_is_gone(self):
        """unins000.exe starts a copy of itself and ends at once, so -Wait alone
        returns before anything is removed."""
        after = self.text[self.text.index("unins000.exe"):]
        self.assertRegex(after, r"while \(.*Test-Path.*haulbay\.exe")


class InstallCheckHeldHostTest(unittest.TestCase):
    """The running host as a real check: the install check uninstalls while a
    host from the program folder still runs (host_hello.py --hold)."""

    def test_the_uninstall_runs_with_a_held_host_and_must_end_it(self):
        text = (ROOT / "tools" / "check_windows_install.ps1").read_text(encoding="utf-8")
        hold = text.index('"--hold"')
        self.assertLess(hold, text.index("$uninstaller = "))
        self.assertIn("$hold.Handle", text)                  # PowerShell 5.1: keeps ExitCode readable
        # the host must be linked up and alive when the uninstall starts, not just "ended" later
        self.assertIn('-match "holding the host"', text)
        self.assertLess(text.index('Check "the host is held running before the uninstall"'),
                        text.index("$uninstaller = "))
        self.assertIn('Check "the uninstall ended the host left running', text)
        self.assertIn("the host was ended", text)          # read from its output, not its exit code
        self.assertLess(text.index("Remove-Item -Recurse -Force $scratch"),
                        text.index("RESULT: PASS"))
        self.assertGreater(text.index("Remove-Item -Recurse -Force $scratch"),
                           text.index("$uninstaller = "), "the held host's folder outlives it")


class WindowsJobTest(unittest.TestCase):
    """The windows job of .github/workflows/build.yml: the tests with the
    Windows runner, the build script, the install check, the installer kept 14
    days. Pins and the read-only token: tests/test_packaging.py WorkflowsTest."""

    def setUp(self):
        text = (ROOT / ".github" / "workflows" / "build.yml").read_text(encoding="utf-8")
        m = re.search(r"(?ms)^  windows:\n(.*?)(?=^  \w|\Z)", text)
        self.assertIsNotNone(m, "no windows job in build.yml")
        self.job = m.group(1)

    def test_runs_the_windows_tests_builds_and_checks_the_installer(self):
        self.assertIn("runs-on: windows-2025", self.job)
        self.assertRegex(self.job, r"python-version: \"3\.12\"")
        order = [self.job.index(step) for step in (
            "tools/verify_windows.py", "tools/build_windows.ps1", "tools/check_windows_install.ps1")]
        self.assertEqual(order, sorted(order))

    def test_keeps_the_installer_and_its_hash_for_14_days(self):
        self.assertIn("name: haulbay-windows", self.job)
        self.assertIn("dist/Haulbay-*-setup.exe", self.job)
        self.assertIn("dist/Haulbay-*-setup.exe.sha256", self.job)
        self.assertIn("retention-days: 14", self.job)
        self.assertIn("persist-credentials: false", self.job)


if __name__ == "__main__":
    unittest.main()
