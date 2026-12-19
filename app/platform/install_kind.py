"""How this Haulbay was installed, so Download update takes the right file.
Platform-specific: Windows' setup;
on Linux the package that owns the program under /opt/haulbay (dpkg, rpm,
pacman) or the user archive in ~/.local/share/haulbay/app; from source none.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import SYSTEM, spawn

PACKAGE_DIR = Path("/opt/haulbay")
# the package-owner queries, in the order tried (exit 0: the package owns the file)
OWNERS = (("deb", "dpkg-query", "-S"), ("rpm", "rpm", "-qf"), ("arch", "pacman", "-Qo"))

FILE_NAMES = {
    "setup": "Haulbay-{v}-setup.exe",
    "deb": "haulbay_{v}-1_amd64.deb",
    "rpm": "haulbay-{v}-1.x86_64.rpm",
    "arch": "haulbay-{v}-1-x86_64.pkg.tar.zst",
    "archive": "haulbay-{v}-linux-x86_64.tar.gz",
}

FROM_SOURCE = ("You run Haulbay from its source code: update it with git, or install "
               "it from the download page.")


def user_app_dir() -> Path:
    """Where install-user.sh puts the program (the script's own rule)."""
    data = os.environ.get("XDG_DATA_HOME", "")
    if not data.startswith("/"):
        data = os.path.join(os.path.expanduser("~"), ".local", "share")
    return Path(data, "haulbay", "app")


def _owned(tool: str, flag: str, exe: Path) -> bool:
    from .reveal import child_env       # the frozen build's library-path trap

    found = shutil.which(tool)
    if found is None:
        return False
    try:
        return subprocess.run([found, flag, str(exe)], stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              env=child_env(), timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def kind() -> str | None:
    """"setup", "deb", "rpm", "arch", "archive", or None (source, or unknown)."""
    if not spawn.frozen():
        return None
    if SYSTEM == "win32":
        return "setup"
    exe = Path(sys.executable).resolve()
    if exe.is_relative_to(PACKAGE_DIR):
        for name, tool, flag in OWNERS:
            if _owned(tool, flag, exe):
                return name
        return None
    if exe.is_relative_to(user_app_dir().resolve()):
        return "archive"
    return None


def file_name(install: str | None, version: str) -> str | None:
    """The release file for this kind of install, built here, never read
    from the server."""
    pattern = FILE_NAMES.get(install or "")
    return pattern.format(v=version) if pattern else None
