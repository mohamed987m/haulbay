"""Issue 5 tests for install.sh: virtualenv wiring, Firefox flavour detection
(classic / Flatpak / Snap) and the native-messaging host wrapper.

Runs the real script with a sandboxed HOME; skipped when bash is missing.
"""

import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from tests.platform_skips import linux_only  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
INSTALL = os.path.join(ROOT, "install.sh")
NAME = "haulbay.json"
EXT_ID = "{97935a21-4dc9-4e83-9e7f-26c071b52467}"

HAVE_BASH = bool(shutil.which("bash"))


def manifest_dirs(home):
    return {
        "classic": os.path.join(home, ".mozilla", "native-messaging-hosts", NAME),
        "classic_chrome": os.path.join(home, ".config", "chromium",
                                       "NativeMessagingHosts", NAME),
        "flatpak_config": os.path.join(
            home, ".var", "app", "org.mozilla.firefox", "config", "mozilla",
            "native-messaging-hosts", NAME),
        "flatpak_data": os.path.join(
            home, ".var", "app", "org.mozilla.firefox", "data", "mozilla",
            "native-messaging-hosts", NAME),
        "snap": os.path.join(home, "snap", "firefox", "current", ".mozilla",
                             "native-messaging-hosts", NAME),
    }


@linux_only("the from-source installer is a bash script (the Linux install)")
@unittest.skipUnless(HAVE_BASH, "bash not available")
class InstallScriptTest(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="sg-install-")
        self.runtime = os.path.join(self.home, "runtime")
        os.makedirs(self.runtime, mode=0o700)
        # pretend both a classic and a Flatpak/Snap Firefox are installed
        os.makedirs(os.path.join(self.home, ".mozilla"))
        os.makedirs(os.path.join(self.home, ".var", "app", "org.mozilla.firefox"))
        os.makedirs(os.path.join(self.home, "snap", "firefox", "current",
                                 ".mozilla", "native-messaging-hosts"))
        self.addCleanup(lambda: shutil.rmtree(self.home, ignore_errors=True))

    def _run(self, *args):
        env = dict(os.environ)
        env["HOME"] = self.home
        env["XDG_RUNTIME_DIR"] = self.runtime
        env.pop("HAULBAY_SOCK", None)
        # a sandboxed copy of the wrapper: the real repo file is never written
        self.wrapper = os.path.join(self.home, "run-haulbay.sh")
        cmd = ["bash", INSTALL, "--no-pip", "--no-desktop",
               "--host-js", self.wrapper, *args]
        return subprocess.run(cmd, capture_output=True, text=True, env=env,
                              timeout=300, cwd=ROOT)

    def _load(self, path):
        with open(path) as f:
            return json.load(f)

    def test_syntax_is_valid(self):
        r = subprocess.run(["bash", "-n", INSTALL], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_writes_only_the_classic_manifest(self):
        r = self._run()
        self.assertEqual(r.returncode, 0, r.stderr)
        out = r.stdout + r.stderr

        classic = manifest_dirs(self.home)["classic"]
        self.assertTrue(os.path.isfile(classic), out)
        data = self._load(classic)
        self.assertEqual(data["name"], "haulbay")
        self.assertEqual(data["type"], "stdio")
        self.assertEqual(data["allowed_extensions"], [EXT_ID])
        self.assertEqual(data["path"], self.wrapper,
                         "the manifest must point at the generated wrapper")
        self.assertTrue(os.path.isfile(data["path"]), data["path"])

        # no claims about sandboxed browsers: nothing written there
        for kind in ("flatpak_config", "flatpak_data", "snap"):
            self.assertFalse(os.path.exists(manifest_dirs(self.home)[kind]),
                             f"{kind} manifest was written, but it is unverified")

    def test_snap_verified_flatpak_unverified(self):
        r = self._run()
        self.assertEqual(r.returncode, 0, r.stderr)
        out = r.stdout + r.stderr
        self.assertIn("Flatpak", out)
        self.assertIn("UNVERIFIED", out)
        self.assertIn("Snap", out)
        self.assertIn("verified", out.lower())
        # the recommendation is Mozilla's own packaging
        self.assertIn(".deb", out)
        self.assertIn("tarball", out)
        self.assertIn("not supported", out.lower())

    def test_host_wrapper_points_at_the_venv(self):
        r = self._run()
        self.assertEqual(r.returncode, 0, r.stderr)
        wrapper = self.wrapper
        self.assertTrue(os.path.isfile(wrapper))
        self.assertTrue(os.access(wrapper, os.X_OK))
        with open(wrapper) as f:
            body = f.read()
        self.assertIn(".venv/bin/python", body,
                      "wrapper must prefer the project virtualenv")
        self.assertIn("HAULBAY_SOCK", body)
        self.assertIn("app/native_host.py", body)
        # no untested sandbox escaping claim
        self.assertNotIn("flatpak-spawn", body)

    def test_venv_mode_points_manifests_at_the_venv(self):
        venv = os.path.join(ROOT, ".venv")
        python_dir = os.path.join(venv, "bin")
        os.makedirs(python_dir, exist_ok=True)
        venv_python = os.path.join(python_dir, "python")
        with open(venv_python, "w") as f:
            f.write("#!/bin/sh\n")   # only its existence matters here
        os.chmod(venv_python, 0o755)
        self.addCleanup(lambda: shutil.rmtree(venv, ignore_errors=True))
        r = self._run()
        self.assertEqual(r.returncode, 0, r.stderr)
        data = self._load(manifest_dirs(self.home)["classic"])
        self.assertIn(".venv/bin/python", r.stdout)  # mentioned in the summary
        self.assertEqual(data["path"], self.wrapper)

    def test_never_writes_the_repo_wrapper(self):
        repo_wrapper = os.path.join(ROOT, "run-haulbay.sh")
        before = os.path.getmtime(repo_wrapper) if os.path.exists(repo_wrapper) else None
        self._run()
        after = os.path.getmtime(repo_wrapper) if os.path.exists(repo_wrapper) else None
        self.assertEqual(before, after,
                         "the installer must not rewrite the repo wrapper in tests")

    def test_dry_run_writes_nothing(self):
        r = self._run("--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr)
        for kind, path in manifest_dirs(self.home).items():
            self.assertFalse(os.path.exists(path),
                             f"{kind} manifest was written during --dry-run")

    def test_dry_run_installs_no_python_packages(self):
        # --dry-run still made the venv and ran pip
        # (network, and a --user install into the home); a fake python3
        # records the calls, so even the failing run reaches nothing
        fake_bin = os.path.join(self.home, "fakebin")
        os.makedirs(fake_bin)
        log = os.path.join(self.home, "py.log")
        fake = os.path.join(fake_bin, "python3")
        with open(fake, "w") as f:
            f.write(f'#!/bin/sh\necho "$@" >> "{log}"\nexit 1\n')
        os.chmod(fake, 0o755)
        env = dict(os.environ, HOME=self.home, XDG_RUNTIME_DIR=self.runtime,
                   PATH=fake_bin + os.pathsep + os.environ["PATH"])
        env.pop("HAULBAY_SOCK", None)
        subprocess.run(["bash", INSTALL, "--dry-run", "--no-desktop", "--host-js",
                        os.path.join(self.home, "w.sh")], capture_output=True, text=True,
                       env=env, timeout=120, cwd=ROOT)
        calls = open(log).read() if os.path.exists(log) else ""
        self.assertNotIn("venv", calls)
        self.assertNotIn("pip", calls)
        self.assertFalse(os.path.exists(os.path.join(ROOT, ".venv")))

    def test_wrapper_reports_app_not_running(self):
        """The wrapper resolves HAULBAY_SOCK the way the app expects and
        tells the extension when the app is not up (FR-011)."""
        r = self._run()
        self.assertEqual(r.returncode, 0, r.stderr)
        wrapper = self.wrapper
        env = dict(os.environ)
        env["XDG_RUNTIME_DIR"] = self.runtime  # no socket there yet
        env["HAULBAY_NO_AUTOSTART"] = "1"
        p = subprocess.run([wrapper], input=b"", capture_output=True, env=env,
                           timeout=120, cwd=ROOT)
        self.assertEqual(p.returncode, 1)
        raw = p.stdout
        self.assertGreaterEqual(len(raw), 4)
        (length,) = struct.unpack("<I", raw[:4])
        payload = raw[4:4 + length]
        self.assertEqual(json.loads(payload.decode())["error"], "app-not-running")


@linux_only("the from-source installer is a bash script (the Linux install)")
@unittest.skipUnless(HAVE_BASH, "bash not available")
class RealHomeFlagTest(unittest.TestCase):
    """--real must lift the real-home refusal wherever it appears: a fake getent makes the temp HOME look like the account home."""

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="sg-realflag-")
        self.addCleanup(lambda: shutil.rmtree(self.home, ignore_errors=True))
        self.bin = os.path.join(self.home, "bin")
        os.makedirs(self.bin)
        getent = os.path.join(self.bin, "getent")
        with open(getent, "w") as f:
            f.write("#!/bin/sh\necho \"user:x:1000:1000::$HOME:/bin/bash\"\n")
        os.chmod(getent, 0o755)
        self.repo_wrapper = os.path.join(ROOT, "run-haulbay.sh")
        self.wrapper_before = (os.path.getmtime(self.repo_wrapper)
                               if os.path.exists(self.repo_wrapper) else None)

    def _run(self, *args):
        env = dict(os.environ)
        env["HOME"] = getattr(self, "home_env", self.home)
        env["PATH"] = self.bin + os.pathsep + env.get("PATH", "")
        env["XDG_RUNTIME_DIR"] = self.home
        env.pop("HAULBAY_SOCK", None)
        r = subprocess.run(["bash", INSTALL, *args], capture_output=True,
                           text=True, env=env, timeout=300, cwd=ROOT)
        after = (os.path.getmtime(self.repo_wrapper)
                 if os.path.exists(self.repo_wrapper) else None)
        self.assertEqual(self.wrapper_before, after,
                         "the installer wrote the repo wrapper")
        return r

    def test_refuses_real_home_without_real_flag(self):
        r = self._run("--dry-run", "--no-pip", "--no-desktop")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("Refusing to run against the real home", r.stderr)

    def _getent(self, line):
        with open(os.path.join(self.bin, "getent"), "w") as f:
            f.write(f"#!/bin/sh\n{line}\n")

    def test_a_trailing_slash_is_still_the_real_home(self):
        # the guard compared the text of the paths
        self._getent(f'echo "user:x:1000:1000::{self.home}:/bin/bash"')
        self.home_env = self.home + "/"
        r = self._run("--dry-run", "--no-pip", "--no-desktop")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)

    def test_an_unknown_account_home_refuses_without_real(self):
        # no account entry skipped the guard entirely
        self._getent("exit 2")
        r = self._run("--dry-run", "--no-pip", "--no-desktop")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("Refusing", r.stderr, "it stopped without saying why")
        r = self._run("--real", "--dry-run", "--no-pip", "--no-desktop")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_real_flag_first_allows_run(self):
        r = self._run("--real", "--dry-run", "--no-pip", "--no-desktop")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("Refusing", r.stdout + r.stderr)

    def test_real_flag_after_other_flags_allows_run(self):
        r = self._run("--dry-run", "--no-pip", "--no-desktop", "--real")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("Refusing", r.stdout + r.stderr)



@linux_only("install.sh --uninstall is a bash script (the Linux install)")
@unittest.skipUnless(HAVE_BASH, "bash not available")
class UninstallTest(unittest.TestCase):
    """./install.sh --uninstall removes this user's setup
    (haulbay --unregister: the Firefox connection, start at login, the
    scheduled-start timer) and the wrapper; never downloads."""

    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="sg-uninstall-")
        self.addCleanup(lambda: shutil.rmtree(self.home, ignore_errors=True))
        self.env = dict(os.environ)
        for name, sub in (("HOME", ""), ("XDG_CONFIG_HOME", "config"),
                          ("XDG_STATE_HOME", "state"), ("XDG_CACHE_HOME", "cache"),
                          ("XDG_DATA_HOME", "data"), ("XDG_RUNTIME_DIR", "runtime")):
            path = os.path.join(self.home, sub)
            os.makedirs(path, mode=0o700, exist_ok=True)
            self.env[name] = path
        for name in ("HAULBAY_SOCK", "HAULBAY_STATE_DIR"):
            self.env.pop(name, None)
        self.wrapper = os.path.join(self.home, "run-haulbay.sh")
        self.manifest = manifest_dirs(self.home)["classic"]
        self.autostart = os.path.join(self.home, "config", "autostart", "haulbay.desktop")

    def _run(self, *args):
        return subprocess.run(["bash", INSTALL, "--no-pip", "--no-desktop",
                               "--host-js", self.wrapper, *args],
                              capture_output=True, text=True, env=self.env,
                              timeout=300, cwd=ROOT)

    def test_uninstall_removes_the_users_setup_and_keeps_downloads(self):
        self.assertEqual(self._run().returncode, 0)
        os.makedirs(os.path.dirname(self.autostart))
        with open(self.autostart, "w") as f:
            f.write("[Desktop Entry]\n")
        downloads = os.path.join(self.home, "Downloads")
        os.makedirs(downloads)
        open(os.path.join(downloads, "video.mp4"), "w").close()
        self.assertTrue(os.path.exists(self.manifest))
        done = self._run("--uninstall")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertFalse(os.path.exists(self.manifest))
        self.assertFalse(os.path.exists(self.autostart))
        self.assertFalse(os.path.exists(self.wrapper))
        self.assertTrue(os.path.exists(os.path.join(downloads, "video.mp4")))
        self.assertIn("downloads", done.stdout.lower())

    def test_dry_run_uninstall_removes_nothing(self):
        self.assertEqual(self._run().returncode, 0)
        done = self._run("--uninstall", "--dry-run")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(os.path.exists(self.manifest))
        self.assertTrue(os.path.exists(self.wrapper))


if __name__ == "__main__":
    unittest.main()
