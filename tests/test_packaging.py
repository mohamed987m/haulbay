"""The freezing files agree with each other and with the app.
Static checks only: the real freeze
runs in tools/freeze_linux.sh (a container or the CI job)."""

from __future__ import annotations

import os
import re
import unittest
from pathlib import Path

from tests.platform_skips import linux_only

ROOT = Path(__file__).resolve().parent.parent
PACKAGING = ROOT / "packaging"


def requirement_names(path: Path) -> dict[str, str]:
    """name (lower case) -> the version part of each requirement line."""
    found = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip().rstrip("\\").strip()
        m = re.match(r"^([A-Za-z0-9_.-]+)\s*(.*)$", line)
        if m:
            found[m.group(1).lower().replace("_", "-")] = m.group(2).strip()
    return found


class RequirementsTest(unittest.TestCase):
    def test_the_app_and_the_build_use_pyside6_essentials_below_6_13(self):
        # Essentials only (QtCore, QtGui, QtWidgets); Qt 6.13 drops Windows 10
        for path in (ROOT / "requirements.txt", PACKAGING / "requirements-build.in"):
            names = requirement_names(path)
            self.assertNotIn("pyside6", names, path)
            self.assertEqual(names.get("pyside6-essentials"), ">=6.8,<6.13", path)

    def test_the_build_installs_every_runtime_dependency(self):
        runtime = set(requirement_names(ROOT / "requirements.txt")) - {"quickjs", "pyflakes"}
        self.assertEqual(runtime, set(requirement_names(PACKAGING / "requirements-build.in"))
                         - {"pyinstaller"})

    def test_every_pinned_build_requirement_is_exact_and_hashed(self):
        text = (PACKAGING / "requirements-build.txt").read_text(encoding="utf-8")
        pins = [b for b in re.split(r"\n(?=\S)", text) if re.match(r"^[A-Za-z]", b)]
        self.assertGreater(len(pins), 5)
        for block in pins:
            self.assertRegex(block.splitlines()[0], r"^[A-Za-z0-9_.-]+==[0-9]", block)
            self.assertIn("--hash=sha256:", block)
        names = requirement_names(PACKAGING / "requirements-build.txt")
        for needed in ("pyinstaller", "pyside6-essentials", "imageio-ffmpeg"):
            self.assertIn(needed, names)


    def test_both_builds_pin_yt_dlp_with_hashes(self):
        # the page reader (app/hls/page_reader.py)
        self.assertIn("yt-dlp", requirement_names(ROOT / "requirements.txt"))
        for name in ("requirements-build.txt", "requirements-build-windows.txt"):
            text = (PACKAGING / name).read_text(encoding="utf-8")
            block = re.search(r"^yt-dlp==\S+ \\\n(\s+--hash=sha256:\w+.*\n)+", text, re.M)
            self.assertIsNotNone(block, name)
        third = (PACKAGING / "THIRD_PARTY_LICENSES.txt").read_text(encoding="utf-8")
        self.assertIn("yt-dlp", third)



class SpecTest(unittest.TestCase):
    """One folder, two programs; the host carries no Qt (static reading
    of packaging/haulbay.spec; the real freeze is tools/freeze_linux.sh)."""

    def setUp(self):
        self.spec = (PACKAGING / "haulbay.spec").read_text(encoding="utf-8")

    def test_two_programs_in_one_folder(self):
        self.assertRegex(self.spec, r'name="haulbay",\s*console=not WINDOWS')
        self.assertRegex(self.spec, r'name="haulbay-host",\s*console=True')
        self.assertIn('COLLECT(', self.spec)
        self.assertIn('name="haulbay"', self.spec.split("COLLECT(", 1)[1])

    def test_the_host_excludes_qt_and_the_download_libraries(self):
        host = self.spec.split("host_a = Analysis(", 1)[1].split(")\n", 1)[0]
        for name in ("PySide6", "shiboken6", "requests", "cryptography"):
            self.assertIn(f'"{name}"', host)

    def test_the_fallback_ffmpeg_and_the_windows_seams_are_bundled(self):
        self.assertIn('collect_data_files("imageio_ffmpeg", subdir="binaries")', self.spec)
        self.assertIn('collect_submodules("app.platform"', self.spec)

    def test_desktop_libraries_come_from_the_system_never_the_build_base(self):
        # an old bundled libstdc++ or libxcb breaks a newer system's graphics
        # drivers; the PySide6 wheel takes these from the system too
        code = self.spec.split("# --- system libraries ---", 2)[1]
        ns = {"re": re, "Path": Path}
        exec(compile(code, "haulbay.spec", "exec"), ns)     # the filter only
        keep = ns["from_build_base"]
        for name in ("libstdc++.so.6", "libgcc_s.so.1", "libmvec.so.1", "libxcb.so.1",
                     "libxcb-xkb.so.1", "libX11.so.6", "libX11-xcb.so.1", "libfontconfig.so.1",
                     "libfreetype.so.6", "libglib-2.0.so.0", "libgio-2.0.so.0",
                     "libdbus-1.so.3", "libsystemd.so.0", "libEGL.so.1", "libGL.so.1",
                     "libxkbcommon.so.0", "libharfbuzz.so.0", "libreadline.so.8"):
            self.assertFalse(keep((name, "/usr/lib64/" + name, "BINARY")), name)
        for name in ("libpython3.12.so.1.0", "libssl.so.3", "libcrypto.so.3", "libffi.so.8",
                     "libz.so.1", "libsqlite3.so.0", "libQt6Core.so.6", "libexpat.so.1"):
            self.assertTrue(keep((name, "/usr/lib64/" + name, "BINARY")), name)
        self.assertIn('"readline"', self.spec)

    def test_the_entry_scripts_start_the_real_mains(self):
        self.assertIn("from app.main import main",
                      (PACKAGING / "launch_app.py").read_text(encoding="utf-8"))
        self.assertIn("from app.native_host import run",
                      (PACKAGING / "launch_host.py").read_text(encoding="utf-8"))

    def test_the_freeze_installs_only_hashed_packages_and_runs_the_smoke(self):
        script = (ROOT / "tools" / "freeze_linux.sh").read_text(encoding="utf-8")
        self.assertIn("--require-hashes", script)
        self.assertIn("Py_ENABLE_SHARED", script)
        self.assertIn("collect_licenses.py", script)
        self.assertIn("frozen_smoke.sh", script)
        self.assertIn("PIP_CACHE_DIR", script, "no cache in the real home")
        self.assertIn("system-libraries", script, "the bundled C libraries' licences")
        import os
        for name in ("freeze_linux.sh", "frozen_smoke.sh"):
            self.assertTrue(os.access(ROOT / "tools" / name, os.X_OK), name)

    def test_the_smoke_stays_in_its_sandbox_and_checks_the_bundled_ffmpeg(self):
        smoke = (ROOT / "tools" / "frozen_smoke.sh").read_text(encoding="utf-8")
        self.assertIn('case "$HOME" in "$SANDBOX"/*)', smoke)
        for name in ("DBUS_SESSION_BUS_ADDRESS", "DISPLAY", "WAYLAND_DISPLAY",
                     "HAULBAY_FFMPEG", "HAULBAY_LAUNCHER"):
            self.assertRegex(smoke, rf"unset [^\n]*\b{name}\b")
        self.assertIn("--enable-gpl", smoke)
        self.assertIn("THIRD_PARTY_LICENSES.txt", smoke)


class LicencesTest(unittest.TestCase):
    """Every bundled component's licence ships next to the programs."""

    def test_the_summary_names_ffmpeg_gpl_and_its_exact_source(self):
        text = (PACKAGING / "THIRD_PARTY_LICENSES.txt").read_text(encoding="utf-8")
        for needed in ("GPL-3.0", "--enable-gpl --enable-version3", "n9.0.2-17-g2a571b6068",
                       "https://git.ffmpeg.org/ffmpeg.git", "LGPL-3.0", "PySide6",
                       "Python Software Foundation", "PyInstaller", "system-libraries"):
            self.assertIn(needed, text)
        self.assertNotIn("BtbN", text, "no person's handle in a shipped file")

    def test_the_full_gpl_and_lgpl_texts_are_kept(self):
        self.assertIn("GNU GENERAL PUBLIC LICENSE",
                      (PACKAGING / "licenses" / "GPL-3.0.txt").read_text(encoding="utf-8"))
        self.assertIn("GNU LESSER GENERAL PUBLIC LICENSE",
                      (PACKAGING / "licenses" / "LGPL-3.0.txt").read_text(encoding="utf-8"))

    def test_collect_copies_each_licence_and_refuses_a_component_without_one(self):
        import importlib.util
        import io
        import tempfile
        from contextlib import redirect_stderr, redirect_stdout
        from unittest import mock

        spec = importlib.util.spec_from_file_location("collect_licenses",
                                                      PACKAGING / "collect_licenses.py")
        collect = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(collect)
        with tempfile.TemporaryDirectory() as tmp:
            site = Path(tmp, "site")
            (site / "good-1.0.dist-info").mkdir(parents=True)
            (site / "good-1.0.dist-info" / "LICENSE").write_text("good licence")

            class Dist:
                def __init__(self, name, files):
                    from email.message import Message
                    self.metadata, self.version, self.files = Message(), "1.0", files
                    self.metadata["Name"] = name

                def locate_file(self, f):
                    return site / f

            # real dist.files are PackagePath (always "/"); Path gives "\\" on Windows
            from pathlib import PurePosixPath
            good = Dist("good", [PurePosixPath("good-1.0.dist-info/LICENSE"),
                                 PurePosixPath("good/x.py")])
            bare = Dist("bare", [PurePosixPath("bare/x.py")])
            out = Path(tmp, "frozen")
            with mock.patch.object(collect.metadata, "distributions", return_value=[good]), \
                    redirect_stdout(io.StringIO()):
                self.assertEqual(collect.main(out), 0)
            self.assertEqual((out / "licenses" / "good-1.0" / "LICENSE").read_text(),
                             "good licence")
            self.assertTrue((out / "licenses" / "GPL-3.0.txt").is_file())
            self.assertTrue((out / "THIRD_PARTY_LICENSES.txt").is_file())
            err = io.StringIO()
            with mock.patch.object(collect.metadata, "distributions", return_value=[good, bare]), \
                    redirect_stderr(err):
                self.assertEqual(collect.main(out), 1)
            self.assertIn("bare", err.getvalue())
        self.assertNotIn("pyinstaller", collect.NOT_BUNDLED, "its bootloader is bundled")
        self.assertTrue(collect.not_bundled("PyInstaller_Hooks.Contrib"))

    def test_a_wheel_without_a_licence_file_uses_its_declared_licence(self):
        # PySide6-Essentials and shiboken6 wheels carry only metadata fields
        import importlib.util
        import io
        import tempfile
        from contextlib import redirect_stdout
        from email.message import Message
        from unittest import mock

        spec = importlib.util.spec_from_file_location("collect_licenses",
                                                      PACKAGING / "collect_licenses.py")
        collect = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(collect)
        meta = Message()
        meta["Name"] = "PySide6_Essentials"
        meta["License"] = "LGPL"
        meta["Classifier"] = "License :: OSI Approved :: GNU Lesser General Public License v3 (LGPLv3)"

        class Dist:
            metadata, version, files = meta, "6.12.0", []

        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()), \
                mock.patch.object(collect.metadata, "distributions", return_value=[Dist(), Dist()]):
            self.assertEqual(collect.main(Path(tmp)), 0)
            note = (Path(tmp) / "licenses" / "PySide6_Essentials-6.12.0"
                    / "LICENSE-declared.txt").read_text()
        self.assertIn("LGPLv3", note)
        self.assertIn("LGPL-3.0.txt", note)

    def test_python_licence_is_found_where_windows_python_keeps_it(self):
        # python.org's Windows Python keeps LICENSE.txt in its main folder
        # (sys.base_prefix), not in Lib\ (the build once stopped here)
        import importlib.util
        import tempfile
        from unittest import mock

        spec = importlib.util.spec_from_file_location("collect_licenses",
                                                      PACKAGING / "collect_licenses.py")
        collect = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(collect)
        with tempfile.TemporaryDirectory() as tmp:
            base, stdlib = Path(tmp, "python"), Path(tmp, "python", "Lib")
            stdlib.mkdir(parents=True)
            (base / "LICENSE.txt").write_text("python licence")
            with mock.patch.object(collect.sysconfig, "get_paths",
                                   return_value={"stdlib": str(stdlib)}), \
                    mock.patch.object(collect.sys, "base_prefix", str(base)):
                self.assertEqual(collect.python_licence(), base / "LICENSE.txt")



class LinuxPackageFilesTest(unittest.TestCase):
    """The files every Linux package installs."""

    LINUX = PACKAGING / "linux"

    def test_hicolor_icons_in_every_size_drawn_from_the_app_mark(self):
        import struct
        for size in (16, 22, 24, 32, 48, 64, 128, 256):
            png = self.LINUX / "icons" / "hicolor" / f"{size}x{size}" / "apps" / "haulbay.png"
            head = png.read_bytes()[:24]
            self.assertEqual(head[:8], b"\x89PNG\r\n\x1a\n", png)
            self.assertEqual(struct.unpack(">II", head[16:24]), (size, size), png)

    def test_the_system_manifest_is_the_apps_own_for_the_installed_host(self):
        import json
        from pathlib import PurePosixPath  # a Linux package's path on every system

        from app.platform import register
        data = json.loads((self.LINUX / "haulbay.json").read_text(encoding="utf-8"))
        self.assertEqual(data, register.manifest(PurePosixPath("/opt/haulbay/haulbay-host")))

    def test_the_menu_entry_starts_the_command_with_its_icon(self):
        entry = (self.LINUX / "haulbay.desktop").read_text(encoding="utf-8")
        for line in ("[Desktop Entry]", "Exec=haulbay", "Icon=haulbay", "Terminal=false",
                     "Type=Application"):
            self.assertIn(line + "\n", entry)

    def test_one_nfpm_config_for_three_formats_and_both_manifest_folders(self):
        cfg = (self.LINUX / "nfpm.yaml").read_text(encoding="utf-8")
        self.assertIn("version: ${HAULBAY_VERSION}", cfg)
        self.assertIn("src: ${HAULBAY_FROZEN}\n    dst: /opt/haulbay\n    type: tree", cfg)
        self.assertIn("dst: /usr/lib/mozilla/native-messaging-hosts/haulbay.json", cfg)
        self.assertRegex(cfg, r"dst: /usr/lib64/mozilla/native-messaging-hosts/haulbay.json"
                              r"\n(?:    .*\n)*?    packager: rpm")
        self.assertIn("preremove: packaging/linux/prerm", cfg)
        # the xcb plugin's library, once per family (research section 2)
        for name in ("- libxcb-cursor0", "- libxcb-cursor.so.0()(64bit)", "- xcb-util-cursor"):
            self.assertIn(name, cfg)
        self.assertEqual(cfg.count("- ffmpeg"), 3, "recommended in every format")
        # every installed file has an explicit mode (a builder's umask never leaks)
        for size in (16, 22, 24, 32, 48, 64, 128, 256):
            self.assertIn(f"dst: /usr/share/icons/hicolor/{size}x{size}/apps/haulbay.png\n"
                          "    file_info: {mode: 0644}", cfg)
        self.assertNotIn("dst: /usr/share/icons/hicolor\n", cfg)
        script = (ROOT / "tools" / "build_linux.sh").read_text(encoding="utf-8")
        self.assertIn('chmod -R u=rwX,go=rX "$stage"', script)

    @linux_only("prerm is a sh script of the Linux packages")
    def test_prerm_only_talks_and_never_on_an_upgrade(self):
        import subprocess
        for arg, says in (("remove", True), ("0", True), ("upgrade", False), ("1", False)):
            done = subprocess.run(["sh", str(self.LINUX / "prerm"), arg],
                                  capture_output=True, text=True, timeout=10)
            self.assertEqual(done.returncode, 0)
            self.assertEqual("--unregister" in done.stdout, says, arg)
        text = (self.LINUX / "prerm").read_text(encoding="utf-8")
        self.assertNotRegex(text, r"\brm\b|systemctl --user (?!disable --now haulbay)")

    def test_the_build_script_pins_nfpm_and_reads_the_one_version(self):
        script = (ROOT / "tools" / "build_linux.sh").read_text(encoding="utf-8")
        self.assertRegex(script, r'NFPM_SHA256="[0-9a-f]{64}"')
        self.assertIn("sha256sum -c", script)
        self.assertIn("app/__init__.py", script)
        for packager in ("deb", "rpm", "archlinux"):
            self.assertIn(packager, script)


@linux_only("install-user.sh is the Linux archive's bash installer")
class UserInstallTest(unittest.TestCase):
    """install-user.sh in a sandboxed HOME, with a stand-in
    frozen folder whose `haulbay` records --register / --unregister."""

    def setUp(self):
        import os
        import shutil
        import tempfile
        self.tmp = Path(tempfile.mkdtemp(prefix="hb-user-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.archive = self.tmp / "haulbay-9.9.9"
        app = self.archive / "haulbay"
        app.mkdir(parents=True)
        self.calls = self.tmp / "calls"
        fake = app / "haulbay"
        fake.write_text("#!/bin/sh\necho \"$*\" >> \"%s\"\n"
                        "[ \"$1\" = --unregister ] && [ -e \"%s\" ] && exit 1\nexit 0\n"
                        % (self.calls, self.tmp / "running"))
        fake.chmod(0o755)
        (app / "haulbay-host").write_text("host")
        icons = self.archive / "icons" / "hicolor" / "48x48" / "apps"
        icons.mkdir(parents=True)
        (icons / "haulbay.png").write_bytes(b"png")
        shutil.copy(PACKAGING / "linux" / "install-user.sh", self.archive / "install-user.sh")
        os.chmod(self.archive / "install-user.sh", 0o755)
        self.data = self.home / ".local" / "share"

    def run_script(self, *args):
        import os
        import subprocess
        env = {"HOME": str(self.home), "PATH": os.environ["PATH"]}
        return subprocess.run(["bash", str(self.archive / "install-user.sh"), *args], env=env,
                              capture_output=True, text=True, timeout=60)

    def test_install_puts_everything_in_the_users_own_folders_and_registers(self):
        done = self.run_script()
        self.assertEqual(done.returncode, 0, done.stderr)
        app = self.data / "haulbay" / "app"
        self.assertTrue((app / "haulbay-host").is_file())
        link = self.home / ".local" / "bin" / "haulbay"
        self.assertEqual(link.resolve(), (app / "haulbay").resolve())
        entry = (self.data / "applications" / "haulbay.desktop").read_text()
        self.assertIn(f'Exec="{app}/haulbay"\n', entry)
        self.assertTrue((self.data / "icons" / "hicolor" / "48x48" / "apps" / "haulbay.png").is_file())
        self.assertEqual(self.calls.read_text(), "--register\n")

    def test_a_second_install_updates_in_place(self):
        self.run_script()
        (self.archive / "haulbay" / "new-file").write_text("v2")
        done = self.run_script()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue((self.data / "haulbay" / "app" / "new-file").is_file())
        self.assertEqual(sorted(p.name for p in (self.data / "haulbay").iterdir()), ["app"])

    def test_uninstall_unregisters_first_and_removes_only_its_own_files(self):
        downloads = self.home / "Downloads"
        downloads.mkdir()
        (downloads / "video.mp4").write_text("v")
        self.run_script()
        done = self.run_script("--uninstall", "--purge")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.calls.read_text().splitlines(), ["--register", "--unregister --purge"])
        self.assertFalse((self.data / "haulbay").exists())
        self.assertFalse((self.home / ".local" / "bin" / "haulbay").exists())
        self.assertFalse((self.data / "applications" / "haulbay.desktop").exists())
        self.assertFalse((self.data / "icons" / "hicolor" / "48x48" / "apps" / "haulbay.png").exists())
        self.assertTrue((downloads / "video.mp4").exists())

    def test_uninstall_stops_when_haulbay_cannot_unregister(self):
        self.run_script()
        (self.tmp / "running").write_text("")
        done = self.run_script("--uninstall")
        self.assertNotEqual(done.returncode, 0)
        self.assertTrue((self.data / "haulbay" / "app" / "haulbay").exists(), "nothing removed")


class DistroSmokeTest(unittest.TestCase):
    """The install check per distribution (T3 targets)."""

    TARGETS = ("ubuntu:22.04", "ubuntu:24.04", "ubuntu:26.04", "debian:12", "debian:13",
               "linuxmintd/mint22-amd64", "fedora:", "opensuse/leap:15.6",
               "opensuse/tumbleweed", "archlinux:")

    @linux_only("distro_smoke.sh is a bash script run in Linux containers")
    def test_it_refuses_to_install_outside_a_container_or_as_a_user(self):
        import os
        import subprocess
        env = {"PATH": os.environ["PATH"], "HOME": "/nonexistent"}
        done = subprocess.run(["bash", str(ROOT / "tools" / "distro_smoke.sh"), "x.deb"],
                              env=env, capture_output=True, text=True, timeout=30)
        self.assertNotEqual(done.returncode, 0)
        self.assertRegex(done.stderr, r"root|container")

    def test_the_checks_need_only_bash_and_coreutils(self):
        # bare images: Tumbleweed has no awk; Fedora 42+ links /usr/sbin to bin
        for name in ("distro_smoke.sh", "frozen_smoke.sh"):
            text = (ROOT / "tools" / name).read_text(encoding="utf-8")
            self.assertNotRegex(text, r"\b(awk|gawk|perl)\b", name)
        smoke = (ROOT / "tools" / "distro_smoke.sh").read_text(encoding="utf-8")
        self.assertIn('readlink -f "$(command -v haulbay)"', smoke)

    def test_the_local_matrix_and_the_ci_job_cover_every_target(self):
        matrix = (ROOT / "tools" / "distro_matrix.sh").read_text(encoding="utf-8")
        build = (ROOT / ".github" / "workflows" / "build.yml").read_text(encoding="utf-8")
        for target in self.TARGETS:
            self.assertIn(target, matrix)
            self.assertIn(target, build)
        self.assertIn("tools/distro_smoke.sh", build)
        self.assertRegex(build, r"needs: linux")

    def test_the_build_job_packs_with_the_build_script(self):
        build = (ROOT / ".github" / "workflows" / "build.yml").read_text(encoding="utf-8")
        self.assertIn("tools/build_linux.sh packages --frozen dist/haulbay", build)


class WorkflowsTest(unittest.TestCase):
    """T16 and RESEARCH_17 section 6: every action pinned by its full commit,
    a read-only token, and the package build started by hand or by a tag."""

    def workflows(self):
        return sorted((ROOT / ".github" / "workflows").glob("*.yml"))

    def test_every_action_is_pinned_by_commit(self):
        for path in self.workflows():
            for line in path.read_text(encoding="utf-8").splitlines():
                m = re.search(r"uses:\s*([^\s#]+)", line)
                if m:
                    self.assertRegex(m.group(1), r"^[\w.-]+/[\w.-]+@[0-9a-f]{40}$",
                                     f"{path.name}: {line.strip()}")

    def test_every_workflow_has_a_read_only_token(self):
        for path in self.workflows():
            self.assertRegex(path.read_text(encoding="utf-8"),
                             r"(?m)^permissions:\n\s+contents: read\s*$", path.name)

    def test_the_build_runs_by_hand_or_on_a_tag_and_freezes_on_the_oldest_base(self):
        text = (ROOT / ".github" / "workflows" / "build.yml").read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch:", text)
        self.assertRegex(text, r"tags:\s*\[\s*\"v\*\"\s*\]")
        self.assertRegex(text, r"container: almalinux:9@sha256:[0-9a-f]{64}")
        self.assertIn("persist-credentials: false", text)
        self.assertIn("tools/freeze_linux.sh", text)
        self.assertIn("retention-days: 14", text)
        self.assertNotIn("pull_request_target", text)

    def test_a_version_tag_must_be_v_plus_the_app_version(self):
        # every job of both tag-started workflows
        # waits for the tag job, which runs tools/check_tag.sh on a tag
        for name in ("build.yml", "release.yml"):
            text = (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
            jobs = re.findall(r"(?m)^  ([\w-]+):\n((?:    .*\n|\n)*)", text.split("\njobs:\n", 1)[1])
            names = [job for job, _ in jobs]
            self.assertEqual(names[0], "tag", name)
            self.assertIn("if: github.ref_type == 'tag'", jobs[0][1])
            self.assertIn("run: bash tools/check_tag.sh", jobs[0][1])
            for job, body in jobs[1:]:
                self.assertRegex(body, r"needs: (tag|\[tag, \w+\]|linux)", f"{name}: {job}")

    @linux_only("runs a bash script")
    def test_the_tag_check_passes_the_right_tag_only(self):
        import subprocess
        from app import __version__

        def check(ref):
            return subprocess.run(["bash", "tools/check_tag.sh"], cwd=ROOT, capture_output=True,
                                  text=True, env={**os.environ, "GITHUB_REF_NAME": ref})

        self.assertEqual(check(f"v{__version__}").returncode, 0)
        for wrong in ("v9.9.9", __version__, f"v{__version__}-rc1", "", "latest"):
            run = check(wrong)
            self.assertNotEqual(run.returncode, 0, wrong)
            self.assertIn("::error::", run.stdout)

    def test_the_old_deb_placeholder_is_gone(self):
        self.assertNotIn("deb packaging TODO",
                         (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
