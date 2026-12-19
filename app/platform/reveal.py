"""Show a saved file selected in its folder, or open a
folder (Settings > Support > Open logs folder: the same loading pointer).

`open_page` opens the download page in the browser (https only).

Platform-specific: Linux asks the file manager over D-Bus,
`org.freedesktop.FileManager1.ShowItems` (Nautilus, Dolphin, Thunar,
PCManFM-Qt), through `busctl --user`, the systemd tool power.py uses (no
QtDBus). Without it, or when the call fails, the folder opens with
`xdg-open`. Frozen, the child gets the system's LD_LIBRARY_PATH back
(PyInstaller puts its own folder first). A file opens with `xdg-open`, its
default app: Qt 6.12 sends it to the desktop portal, which asks "Open with"
every time. Windows: windows/reveal.py.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import threading
from pathlib import Path
from urllib.parse import urlsplit

from . import spawn, windows_overrides

log = logging.getLogger("haulbay")

_FILE_MANAGER = ("org.freedesktop.FileManager1", "/org/freedesktop/FileManager1",
                 "org.freedesktop.FileManager1")


def child_env() -> dict:
    """The environment for a system program: frozen, the LD_LIBRARY_PATH the
    app was started with (PyInstaller keeps it as LD_LIBRARY_PATH_ORIG)."""
    env = dict(os.environ)
    if spawn.frozen():
        orig = env.pop("LD_LIBRARY_PATH_ORIG", None)
        if orig is None:
            env.pop("LD_LIBRARY_PATH", None)
        else:
            env["LD_LIBRARY_PATH"] = orig
    return env


def _run(cmd: list[str], wait: bool = True) -> bool:
    """`wait`: the exit code says whether it worked (busctl); else only
    started, never stopped (an opener may stay with the window it opened)."""
    exe = shutil.which(cmd[0])         # through PATH only: a test's fake always wins
    if exe is None:
        return False
    quiet = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                 stderr=subprocess.DEVNULL, env=child_env(), **spawn.popen_kwargs())
    try:
        if not wait:
            subprocess.Popen([exe, *cmd[1:]], **quiet)
            return True
        return subprocess.run([exe, *cmd[1:]], timeout=10, **quiet).returncode == 0
    except (OSError, subprocess.TimeoutExpired) as e:
        log.info("%s failed: %s", cmd[0], e.__class__.__name__)
        return False


def _ask(method: str, path: Path) -> bool:
    return _run(["busctl", "--user", "call", *_FILE_MANAGER, method, "ass", "1",
                 path.as_uri(), ""])


def _show(path: str) -> None:
    if _ask("ShowItems", Path(path).absolute()):
        return
    log.info("the file manager could not select the file: the folder opens instead")
    _run(["xdg-open", str(Path(path).absolute().parent)], wait=False)


def _open(folder: str) -> None:
    if not _ask("ShowFolders", Path(folder).absolute()):
        _run(["xdg-open", str(Path(folder).absolute())], wait=False)


def open_file(path: str) -> threading.Thread:
    """Open `path` with its default app, off the window's thread."""
    thread = threading.Thread(target=_run, args=(["xdg-open", str(Path(path).absolute())], False),
                              daemon=True, name="open-file")
    thread.start()
    return thread


def show_in_folder(path: str) -> threading.Thread:
    """Ask the file manager to show `path` selected, off the window's thread."""
    thread = threading.Thread(target=_show, args=(path,), daemon=True, name="show-in-folder")
    thread.start()
    return thread


def open_folder(folder: str) -> threading.Thread:
    """Open `folder` in the file manager, off the window's thread."""
    thread = threading.Thread(target=_open, args=(folder,), daemon=True, name="open-folder")
    thread.start()
    return thread


def web_page(url) -> bool:
    """Only a plain https address with a host is ever opened."""
    if not isinstance(url, str) or any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url):
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return (parts.scheme == "https" and bool(parts.hostname)
            and parts.username is None and parts.password is None)


def open_page(url: str) -> threading.Thread | None:
    """Open a web page in the default browser, off the window's thread; None
    (nothing started) for anything but https. Not through Qt (the Qt
    6.12 portal trap) nor `webbrowser` (the frozen library path)."""
    if not web_page(url):
        return None
    thread = threading.Thread(target=_run, args=(["xdg-open", url], False),
                              daemon=True, name="open-page")
    thread.start()
    return thread


windows_overrides(globals(), "reveal", ("open_file", "show_in_folder", "open_folder",
                                        "open_page"))
