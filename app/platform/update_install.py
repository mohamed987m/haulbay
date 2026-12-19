"""Installing a downloaded and checked update,
only from "Restart to apply the update". Platform-specific:
- Linux packages through `pkexec` (the desktop's password window), never the
  system's software installer;
- the Linux user archive through its own install-user.sh (no root);
- Windows: the setup started as the normal user (it raises the administrator
  prompt itself); Haulbay quits only once the elevated setup has written its
  `started` file into the updates folder (packaging/windows/haulbay.iss).
Every function here blocks: the window runs them off its thread.
"""

from __future__ import annotations

import gzip
import json
import logging
import re
import shutil
import subprocess
import sys
import tarfile
import time
import zlib
from dataclasses import dataclass
from pathlib import Path

from . import paths, spawn

log = logging.getLogger("haulbay")

CANCELLED = "Installing needs your password; it was cancelled. Nothing changed."
NOT_ALLOWED = "Installing was not allowed or could not start. Nothing changed."
CANNOT_ASK = "Haulbay cannot ask for the password needed to install here."
NO_INSTALLER = "Haulbay cannot install this update here. Install it from the download page."
BUSY = "Another program is installing software right now. Try again in a few minutes."
FAILED = "Installing the update failed. Haulbay {v} is unchanged."
SETUP_NOT_RUN = ("The update was not installed (the administrator prompt was declined, "
                 "or the setup stopped). Nothing changed.")
CHANGED = ("The update file changed after it was checked, so it was not installed. "
           "Haulbay {v} is unchanged.")
SETUP_WAIT = 3600           # the setup still running: the administrator prompt is open
SYSTEM_PATH = "/usr/sbin:/usr/bin:/sbin:/bin"   # root's tools never come from the user's PATH
# Run as root after the password (plan 6.6): the file is copied into a folder
# only root can write, checked there against the SIGNED hash, and that copy is
# installed, so nothing running as the user can swap it during the password
# window. Fixed text with positional arguments: nothing is built into it.
ROOT_SCRIPT = (
    'PATH=/usr/sbin:/usr/bin:/sbin:/bin; tool="$1"; file="$2"; name="$3"; sum="$4"; shift 4; '
    '[ -f "$file" ] && [ ! -L "$file" ] || exit 96; '
    'dir=$(TMPDIR=/tmp mktemp -d) || exit 96; trap \'rm -rf "$dir"\' EXIT; '
    'cp -- "$file" "$dir/$name" || exit 96; '
    'printf "%s  %s\\n" "$sum" "$dir/$name" | sha256sum -c --status - || exit 97; '
    'chmod 755 "$dir"; chmod 644 "$dir/$name"; '      # the package tool's own user reads it
    '"$tool" "$@" "$dir/$name"')
COPY_CHANGED = 97
PENDING_NAME = "update-pending.json"
AFTER_UPDATE = "--after-update"


@dataclass(frozen=True)
class Outcome:
    ok: bool
    message: str = ""
    page: bool = False          # offer Open download page


def _system(name: str) -> str | None:
    return shutil.which(name, path=SYSTEM_PATH)


def package_command(kind: str, path, digest: str) -> list[str] | None:
    """The exact pkexec command for this kind of package: ROOT_SCRIPT with
    the package tool, the file, its name and its signed hash; every program
    by its absolute path in the system folders; None when a part is missing.
    openSUSE (no dnf) gets the download page: zypper may refuse our unsigned
    .rpm."""
    tools = {"deb": ("apt-get", ["install", "-y"]), "rpm": ("dnf", ["-y", "install"]),
             "arch": ("pacman", ["-U", "--noconfirm"])}
    if kind not in tools or not re.fullmatch(r"[0-9a-f]{64}", digest or ""):
        return None
    name, args = tools[kind]
    pkexec, shell, tool = _system("pkexec"), _system("sh"), _system(name)
    if pkexec is None or shell is None or tool is None:
        return None
    file = Path(path).absolute()
    return [pkexec, shell, "-c", ROOT_SCRIPT, "haulbay-update", tool, str(file), file.name,
            digest, *args]


def install_package(kind: str, path, running: str, digest: str) -> Outcome:
    from .reveal import child_env       # the frozen build's library-path trap

    if _system("pkexec") is None:
        return Outcome(False, CANNOT_ASK, page=True)
    cmd = package_command(kind, path, digest)
    if cmd is None:
        return Outcome(False, NO_INSTALLER, page=True)
    log.info("update: installer started (pkexec %s)", kind)
    try:
        run = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True,
                             env=child_env(), timeout=3600)
    except (OSError, subprocess.TimeoutExpired):
        log.info("update: failed (could not run)")
        return Outcome(False, FAILED.format(v=running), page=True)
    if run.returncode == 0:
        log.info("update: installed (pkexec %s)", kind)
        return Outcome(True)
    log.info("update: failed (exit %d)", run.returncode)
    said = (run.stdout + run.stderr).decode("utf-8", "replace").lower()
    if run.returncode == 126:                       # the password window was dismissed
        return Outcome(False, CANCELLED)
    if "authentication agent" in said:              # no password window on this desktop
        return Outcome(False, CANNOT_ASK, page=True)
    if run.returncode == 127:
        return Outcome(False, NOT_ALLOWED, page=True)
    if run.returncode == COPY_CHANGED:
        return Outcome(False, CHANGED.format(v=running), page=True)
    if (kind == "rpm" and run.returncode == 200) or re.search(r"\block(ed)?\b", said):
        return Outcome(False, BUSY)
    return Outcome(False, FAILED.format(v=running), page=True)


def install_archive(path, folder, running: str) -> Outcome:
    """Unpack the user archive into `folder`/unpacked and run ITS
    install-user.sh (it swaps app.new / app.old itself); the unpacked copy
    goes afterwards."""
    dest = Path(folder) / "unpacked"
    try:
        return _install_archive(path, dest, running)
    finally:
        shutil.rmtree(dest, ignore_errors=True)


def _install_archive(path, dest: Path, running: str) -> Outcome:
    from .reveal import child_env

    try:
        shutil.rmtree(dest, ignore_errors=True)
        dest.mkdir(mode=0o700)
        with gzip.open(path, "rb") as raw, tarfile.TarFile(fileobj=raw) as tar:
            tar.extractall(dest, filter="data")     # no links out, no absolute paths
        tops = list(dest.iterdir())
        top = tops[0] if len(tops) == 1 else None
        script = top / "install-user.sh" if top else None
        if (script is None or top.is_symlink() or not script.is_file() or script.is_symlink()
                or not (top / "haulbay" / "haulbay").is_file()):
            log.info("update: failed (the archive is not a Haulbay archive)")
            return Outcome(False, FAILED.format(v=running), page=True)
        bash = shutil.which("bash")
        if bash is None:
            return Outcome(False, NO_INSTALLER, page=True)
        log.info("update: installer started (user archive)")
        run = subprocess.run([bash, str(script)], cwd=top, stdin=subprocess.DEVNULL,
                             capture_output=True, env=child_env(), timeout=600)
    except (OSError, EOFError, zlib.error, tarfile.TarError, shutil.Error,
            subprocess.TimeoutExpired):
        log.info("update: failed (the archive could not be unpacked or run)")
        return Outcome(False, FAILED.format(v=running), page=True)
    if run.returncode != 0:
        log.info("update: failed (exit %d)", run.returncode)
        return Outcome(False, FAILED.format(v=running), page=True)
    log.info("update: installed (user archive)")
    return Outcome(True)


def start_setup(path, folder, wait: float = SETUP_WAIT, poll: float = 0.5) -> Outcome:
    """Windows: start the setup as the normal user (never elevated here, so
    its relaunch of Haulbay stays the user's); `folder` is the work folder
    (its log, the `started` file), not the checked one. True only once the
    elevated setup wrote `started`; the process ending first means it never
    ran: Haulbay stays open. While it runs the administrator prompt is open,
    so it is waited for; after `wait` seconds it is ended."""
    folder = Path(folder)
    started = folder / "started"
    started.unlink(missing_ok=True)
    cmd = [str(Path(path).absolute()), "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
           f"/LOG={folder / 'setup.log'}", f"/HAULBAYUPDATE={folder}"]
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, **spawn.popen_kwargs())
    except OSError:
        log.info("update: failed (the setup could not start)")
        return Outcome(False, SETUP_NOT_RUN, page=True)
    log.info("update: installer started (setup)")
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        if started.exists():
            return Outcome(True)
        code = proc.poll()
        if code is not None:
            if started.exists():
                return Outcome(True)
            log.info("update: failed (exit %d)", code)   # a decline looks like any failure
            return Outcome(False, SETUP_NOT_RUN, page=True)
        time.sleep(poll)
    proc.kill()             # never left to install later while Haulbay runs
    log.info("update: failed (the setup did not start in time)")
    return Outcome(False, SETUP_NOT_RUN, page=True)


def relaunch() -> bool:
    """Linux, after a package or archive install: start the installed copy
    (the same program path, now the new files) with --after-update; it
    waits for this one to let go of the instance lock."""
    from .reveal import child_env

    try:
        subprocess.Popen([sys.executable, AFTER_UPDATE], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         env=child_env(), start_new_session=True, **spawn.popen_kwargs())
    except OSError:
        log.info("update: the new version could not be started")
        return False
    return True


# ---- the "update pending" note (plan 6.6 Windows 1 and 5; also used on Linux)

def pending_path() -> Path:
    return paths.state_dir() / PENDING_NAME


def write_pending(version: str) -> None:
    path = pending_path()
    paths.ensure_private_dir(path.parent)
    path.write_text(json.dumps({"version": version}), encoding="utf-8")


def take_pending() -> str | None:
    """The version an update was started for, once; the note goes."""
    path = pending_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    finally:
        path.unlink(missing_ok=True)
    version = data.get("version") if isinstance(data, dict) else None
    return version if isinstance(version, str) and len(version) <= 20 else None
