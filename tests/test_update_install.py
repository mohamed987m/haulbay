"""How Haulbay was installed and how an update is installed.
Every system program is a fake on PATH
(the only PATH) that records what it was given; nothing is installed."""

from __future__ import annotations

import io
import os
import shutil
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from tests.platform_skips import linux_only  # noqa: E402

from app.platform import install_kind, update_install  # noqa: E402

FAKE = """#!/bin/sh
{{ for a in "$@"; do echo "arg:$a"; done; echo "ld:${{LD_LIBRARY_PATH-<unset>}}"; }} > "{out}"
{extra}
exit {code}
"""


@linux_only("an flock held by another open file stands in for the old copy")
class AfterUpdateLockTest(unittest.TestCase):
    """53 with the real lock: the new copy starts only once the old one let go."""

    def test_the_real_lock_held_by_the_old_copy_is_waited_for(self):
        import fcntl
        import threading
        from helpers import sandboxed_xdg
        from app import LOCK_FILE_NAME, main
        from app.platform import paths
        with sandboxed_xdg():
            paths.ensure_socket_dir()
            fd = os.open(str(paths.socket_path().parent / LOCK_FILE_NAME),
                         os.O_RDWR | os.O_CREAT, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            threading.Timer(0.4, lambda: os.close(fd)).start()
            start = time.monotonic()
            self.assertTrue(main.wait_for_old_copy(lambda a: "none", seconds=5, step=0.05))
            self.assertGreaterEqual(time.monotonic() - start, 0.35)
            self.assertTrue(main.take_instance_lock(), "given back after the probe")
            main.release_instance_lock()


class _Fakes(unittest.TestCase):
    def setUp(self):
        self.work = Path(tempfile.mkdtemp(prefix="hb-inst-"))
        self.addCleanup(shutil.rmtree, self.work, True)
        self.bin = self.work / "bin"
        self.bin.mkdir()
        env = mock.patch.dict(os.environ, {"PATH": str(self.bin)})
        env.start()
        self.addCleanup(env.stop)
        system = mock.patch.object(update_install, "SYSTEM_PATH", str(self.bin))
        system.start()
        self.addCleanup(system.stop)

    def fake(self, name, code=0, extra=""):
        prog = self.bin / name
        prog.write_text(FAKE.format(out=self.bin / f"{name}.out", code=code, extra=extra))
        prog.chmod(0o755)
        return prog

    def called(self, name):
        out = self.bin / f"{name}.out"
        return out.read_text().splitlines() if out.exists() else None


@linux_only("fake shell programs stand in for the system's tools")
class InstallKindTest(_Fakes):
    # 47
    def frozen_at(self, exe):
        return (mock.patch.object(sys, "frozen", True, create=True),
                mock.patch.object(sys, "executable", str(exe)))

    def kind_at(self, exe):
        a, b = self.frozen_at(exe)
        with a, b:
            return install_kind.kind()

    def test_from_source_there_is_no_file(self):
        self.assertIsNone(install_kind.kind())
        self.assertIsNone(install_kind.file_name(None, "9.0.0"))

    def test_the_package_that_owns_the_program(self):
        exe = Path("/opt/haulbay/haulbay")
        self.fake("dpkg-query", 0)
        self.assertEqual(self.kind_at(exe), "deb")
        self.assertEqual(self.called("dpkg-query")[:2], ["arg:-S", "arg:/opt/haulbay/haulbay"])
        self.fake("dpkg-query", 1)
        self.fake("rpm", 0)
        self.assertEqual(self.kind_at(exe), "rpm")
        self.fake("rpm", 1)
        self.fake("pacman", 0)
        self.assertEqual(self.kind_at(exe), "arch")
        self.fake("pacman", 1)
        self.assertIsNone(self.kind_at(exe), "no package owns it")

    def test_the_user_archive_and_windows(self):
        data = self.work / "data"
        with mock.patch.dict(os.environ, {"XDG_DATA_HOME": str(data)}):
            exe = data / "haulbay" / "app" / "haulbay"
            exe.parent.mkdir(parents=True)
            exe.write_text("")
            self.assertEqual(self.kind_at(exe), "archive")
            self.assertIsNone(self.kind_at(self.work / "elsewhere" / "haulbay"))
        with mock.patch.object(install_kind, "SYSTEM", "win32"):
            self.assertEqual(self.kind_at(Path("C:/Program Files/Haulbay/haulbay.exe")), "setup")

    def test_the_file_names_are_the_build_names(self):
        names = {k: install_kind.file_name(k, "0.8.2") for k in install_kind.FILE_NAMES}
        self.assertEqual(names, {
            "setup": "Haulbay-0.8.2-setup.exe", "deb": "haulbay_0.8.2-1_amd64.deb",
            "rpm": "haulbay-0.8.2-1.x86_64.rpm", "arch": "haulbay-0.8.2-1-x86_64.pkg.tar.zst",
            "archive": "haulbay-0.8.2-linux-x86_64.tar.gz"})


@linux_only("fake shell programs stand in for the system's tools")
class PackageInstallTest(_Fakes):
    # 52
    def setUp(self):
        super().setUp()
        self.file = self.work / "haulbay_9.0.0-1_amd64.deb"
        self.file.write_bytes(b"x")

    SUM = "ab" * 32

    def install(self, kind="deb"):
        return update_install.install_package(kind, self.file, "0.8.1", self.SUM)

    def test_the_exact_command_per_package_manager(self):
        self.fake("pkexec")
        self.fake("sh")
        for tool in ("apt-get", "dnf", "pacman"):
            self.fake(tool)
        b, f, n = str(self.bin), str(self.file), self.file.name
        head = [f"{b}/pkexec", f"{b}/sh", "-c", update_install.ROOT_SCRIPT, "haulbay-update"]
        for kind, tool, args in (("deb", "apt-get", ["install", "-y"]),
                                 ("rpm", "dnf", ["-y", "install"]),
                                 ("arch", "pacman", ["-U", "--noconfirm"])):
            self.assertEqual(update_install.package_command(kind, self.file, self.SUM),
                             [*head, f"{b}/{tool}", f, n, self.SUM, *args])
        self.assertIsNone(update_install.package_command("archive", self.file, self.SUM))
        for bad in ("", "AB" * 32, "ab" * 31, f"{self.SUM}; x"):
            self.assertIsNone(update_install.package_command("deb", self.file, bad), bad)

    def test_root_tools_never_come_from_the_users_path(self):
        user = self.work / "user-bin"
        user.mkdir()
        for name in ("pkexec", "sh", "apt-get"):
            (user / name).write_text("#!/bin/sh\nexit 0\n")
            (user / name).chmod(0o755)
        os.environ["PATH"] = f"{user}:{self.bin}"
        result = self.install()
        self.assertEqual(result.message, update_install.CANNOT_ASK)
        self.fake("pkexec")
        self.fake("sh")
        self.assertEqual(update_install.package_command("deb", self.file, self.SUM), None,
                         "apt-get only in the user's folder")

    def test_success_runs_pkexec_with_the_systems_library_path(self):
        self.fake("pkexec")
        self.fake("sh")
        self.fake("apt-get")
        with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.dict(os.environ, {"LD_LIBRARY_PATH": "/bundle",
                                             "LD_LIBRARY_PATH_ORIG": "/usr/lib/x"}):
            with self.assertLogs("haulbay", "INFO") as logs:
                result = self.install()
        self.assertTrue(result.ok)
        called = self.called("pkexec")     # (the fake's echo splits the script's \\n)
        self.assertEqual(called[:2], [f"arg:{self.bin}/sh", "arg:-c"])
        self.assertEqual(called[-8:], [
            "arg:haulbay-update", f"arg:{self.bin}/apt-get", f"arg:{self.file}",
            f"arg:{self.file.name}", f"arg:{self.SUM}", "arg:install", "arg:-y",
            "ld:/usr/lib/x"])
        self.assertNotIn(str(self.file), "".join(logs.output), "no path in the log")

    def test_every_failure_in_plain_words(self):
        self.fake("sh")
        self.fake("apt-get")
        self.fake("dnf")
        cases = [
            (126, "", "deb", update_install.CANCELLED, False),
            (127, "", "deb", update_install.NOT_ALLOWED, True),
            (127, "echo 'Error: No authentication agent found.' >&2", "deb",
             update_install.CANNOT_ASK, True),
            (200, "", "rpm", update_install.BUSY, False),
            (100, "echo 'E: Could not get lock /var/lib/dpkg/lock' >&2", "deb",
             update_install.BUSY, False),
            (1, "", "deb", "Installing the update failed. Haulbay 0.8.1 is unchanged.", True),
            (100, "echo 'E: could not unblock the clock' >&2", "deb",
             "Installing the update failed. Haulbay 0.8.1 is unchanged.", True),
            (97, "", "deb", update_install.CHANGED.format(v="0.8.1"), True),
        ]
        for code, extra, kind, message, page in cases:
            self.fake("pkexec", code, extra)
            with self.assertLogs("haulbay", "INFO") as logs:
                result = self.install(kind)
            self.assertEqual((result.ok, result.message, result.page), (False, message, page),
                             (code, extra))
            self.assertIn(f"update: failed (exit {code})", "\n".join(logs.output))

    def test_no_pkexec_or_no_package_tool_offers_the_download_page(self):
        result = self.install()
        self.assertEqual((result.message, result.page), (update_install.CANNOT_ASK, True))
        self.fake("pkexec")
        self.fake("sh")
        result = self.install("rpm")        # openSUSE: no dnf
        self.assertEqual((result.message, result.page), (update_install.NO_INSTALLER, True))
        self.assertIsNone(self.called("pkexec"))

    def test_the_root_script_installs_a_checked_copy_only(self):
        # the real script, run as this user with a fake package tool: the tool
        # gets a copy in a fresh folder (gone afterwards), never the user's file
        import hashlib
        import subprocess
        self.file.write_bytes(b"the package")
        good = hashlib.sha256(b"the package").hexdigest()
        tool = self.fake("apt-get", extra=f'cat "$3" > "{self.bin}/content"; '
                                          f'dirname "$3" > "{self.bin}/dir"')

        def run(digest):
            return subprocess.run(["/bin/sh", "-c", update_install.ROOT_SCRIPT, "haulbay-update",
                                   str(tool), str(self.file), self.file.name, digest,
                                   "install", "-y"], capture_output=True, timeout=30)

        self.assertEqual(run(good).returncode, 0)
        args = self.called("apt-get")
        self.assertEqual(args[:2], ["arg:install", "arg:-y"])
        self.assertNotEqual(args[2], f"arg:{self.file}")
        self.assertTrue(args[2].endswith("/" + self.file.name))
        self.assertEqual((self.bin / "content").read_bytes(), b"the package")
        self.assertFalse(Path((self.bin / "dir").read_text().strip()).exists(), "copy removed")
        (self.bin / "apt-get.out").unlink()
        self.assertEqual(run("0" * 64).returncode, update_install.COPY_CHANGED)
        self.assertIsNone(self.called("apt-get"), "a changed file is never installed")
        self.fake("apt-get", code=100)
        self.assertEqual(run(good).returncode, 100, "the tool's own exit code comes back")
        (self.bin / "apt-get.out").unlink()
        real = self.file.with_name("real.deb")
        self.file.rename(real)
        self.file.symlink_to(real)
        self.assertEqual(run(good).returncode, 96, "a link is never copied")
        self.assertIsNone(self.called("apt-get"))

    def test_never_the_systems_software_installer(self):
        source = Path(update_install.__file__).read_text()
        for name in ("gnome-software", "plasma-discover", "xdg-open", "packagekit", "pkcon"):
            self.assertNotIn(name, source.lower())


@linux_only("fake shell programs stand in for the system's tools")
class ArchiveInstallTest(_Fakes):
    # 54
    def archive(self, script="echo ran > \"$HOME_MARK\"\n", program=True, extra=None):
        path = self.work / "haulbay-9.0.0-linux-x86_64.tar.gz"
        with tarfile.open(path, "w:gz") as tar:
            def add(name, data, mode=0o755):
                info = tarfile.TarInfo(name)
                info.size, info.mode = len(data), mode
                tar.addfile(info, io.BytesIO(data))
            add("haulbay-9.0.0/install-user.sh", ("#!/bin/sh\npwd > \"$HOME_MARK.cwd\"\n" + script).encode())
            if program:
                add("haulbay-9.0.0/haulbay/haulbay", b"new program")
            for name in extra or ():
                add(name, b"x")
        return path

    def run_install(self, path):
        os.environ["PATH"] = f"{self.bin}:/usr/bin:/bin"       # bash for the script
        self.mark = self.work / "mark"
        with mock.patch.dict(os.environ, {"HOME_MARK": str(self.mark)}):
            return update_install.install_archive(path, self.work / "updates", "0.8.1")

    def test_the_new_archives_own_script_runs_in_its_folder(self):
        (self.work / "updates").mkdir()
        result = self.run_install(self.archive())
        self.assertTrue(result.ok, result.message)
        self.assertEqual(self.mark.read_text().strip(), "ran")
        self.assertEqual(Path(self.mark.with_suffix(".cwd").read_text().strip()),
                         (self.work / "updates" / "unpacked" / "haulbay-9.0.0").resolve())

    def test_a_failing_script_or_a_foreign_archive_changes_nothing(self):
        (self.work / "updates").mkdir()
        self.assertFalse(self.run_install(self.archive(script="exit 3\n")).ok)
        self.assertEqual(list((self.work / "updates").iterdir()), [], "the unpacked copy goes")
        bad = self.work / "bad.tar.gz"
        bad.write_bytes(b"\x1f\x8b\x08\x00" + b"\x00" * 6 + b"not deflate data at all")
        self.assertFalse(self.run_install(bad).ok)
        self.assertFalse(self.run_install(self.archive(program=False)).ok)
        result = self.run_install(self.archive(extra=["../escape.txt"]))
        self.assertFalse(result.ok)
        self.assertTrue(result.page)
        self.assertFalse((self.work / "updates" / "escape.txt").exists())


@linux_only("fake shell programs stand in for the system's tools")
class SetupTest(_Fakes):
    # 55 (the hand-over, simulated by a fake setup on Linux)
    def setup_program(self, behaviour):
        os.environ["PATH"] = f"{self.bin}:/usr/bin:/bin"       # sleep, touch
        prog = self.work / "Haulbay-9.0.0-setup.exe"
        prog.write_text("#!/bin/sh\n"
                        f"for a in \"$@\"; do echo \"$a\"; done > \"{self.work}/setup.args\"\n"
                        + behaviour)
        prog.chmod(0o755)
        return prog

    def test_haulbay_quits_only_after_the_setup_says_it_started(self):
        folder = self.work / "updates"
        folder.mkdir()
        prog = self.setup_program(f'sleep 0.3; touch "{folder}/started"; sleep 5\n')
        start = time.monotonic()
        result = update_install.start_setup(prog, folder, wait=5, poll=0.05)
        self.assertTrue(result.ok)
        self.assertLess(time.monotonic() - start, 3)
        self.assertEqual((self.work / "setup.args").read_text().splitlines(), [
            "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", f"/LOG={folder}/setup.log",
            f"/HAULBAYUPDATE={folder}"])

    def test_a_declined_prompt_or_no_start_keeps_haulbay_open(self):
        folder = self.work / "updates"
        folder.mkdir()
        result = update_install.start_setup(self.setup_program("exit 5\n"), folder, wait=5, poll=0.05)
        self.assertEqual((result.ok, result.message, result.page),
                         (False, update_install.SETUP_NOT_RUN, True))
        late = self.work / "late"
        result = update_install.start_setup(self.setup_program(f'sleep 1; touch "{late}"\n'),
                                            folder, wait=0.3, poll=0.05)
        self.assertFalse(result.ok)
        time.sleep(1.5)
        self.assertFalse(late.exists(), "a setup that did not start in time is ended")
        result = update_install.start_setup(self.work / "missing.exe", folder, wait=1, poll=0.05)
        self.assertFalse(result.ok)


@linux_only("fake shell programs stand in for the system's tools")
class RelaunchAndNoteTest(_Fakes):
    # 53, 55 (the note)
    def test_the_new_copy_is_started_with_after_update(self):
        prog = self.fake("haulbay")
        with mock.patch.object(sys, "executable", str(prog)):
            self.assertTrue(update_install.relaunch())
        for _ in range(100):
            if self.called("haulbay"):
                break
            time.sleep(0.05)
        self.assertEqual(self.called("haulbay")[0], "arg:--after-update")

    def test_the_pending_note_is_read_once(self):
        from helpers import sandbox_paths
        sandbox_paths(self, state=self.work / "state")
        self.assertIsNone(update_install.take_pending())
        update_install.write_pending("9.0.0")
        self.assertEqual(update_install.take_pending(), "9.0.0")
        self.assertIsNone(update_install.take_pending())
        update_install.pending_path().write_text("[1]")
        self.assertIsNone(update_install.take_pending())



class AfterUpdateStartTest(unittest.TestCase):
    """53: the new copy waits for the old one instead of exiting."""

    def test_the_new_copy_waits_until_the_old_one_stops_answering(self):
        from app import main
        answers = iter(["answered", "silent", "answered", "none"])
        asked = []
        self.assertTrue(main.wait_for_old_copy(lambda a: asked.append(a) or next(answers),
                                               seconds=5, step=0.01, lock_free=lambda: True))
        self.assertEqual(asked, ["ping"] * 4)

    def test_it_gives_up_after_the_limit(self):
        from app import main
        start = time.monotonic()
        self.assertFalse(main.wait_for_old_copy(lambda a: "answered", seconds=0.2, step=0.01,
                                                lock_free=lambda: True))
        self.assertLess(time.monotonic() - start, 2)

    def test_it_also_waits_for_the_instance_lock(self):
        from app import main
        free = iter([False, False, True])
        self.assertTrue(main.wait_for_old_copy(lambda a: "none", seconds=5, step=0.01,
                                               lock_free=lambda: next(free)))
        self.assertFalse(main.wait_for_old_copy(lambda a: "none", seconds=0.2, step=0.01,
                                                lock_free=lambda: False))

    def test_the_switch_exists_and_waits_before_the_first_ping(self):
        source = Path(update_install.__file__).resolve().parents[1].joinpath("main.py").read_text()
        self.assertIn('"--after-update"', source)
        self.assertLess(source.index("args.after_update and not wait_for_old_copy()"),
                        source.index('answer = _ask("ping")'))

if __name__ == "__main__":
    unittest.main()
