"""Login autostart via the XDG autostart directory."""

from __future__ import annotations

import os
from pathlib import Path

from .. import DESKTOP_ID
from . import paths, spawn, windows_overrides

MARKER = "X-Haulbay-Autostart=true"


def entry_path() -> Path:
    return paths.config_dir().parent / "autostart" / f"{DESKTOP_ID}.desktop"


def quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def command_line(*args: str) -> str:
    """The app's start command for a desktop entry or a unit file: the
    program quoted, the arguments as they are."""
    program, *rest = spawn.app_command(*args)
    return " ".join([quote(program), *rest])


def entry_text() -> str:
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=Haulbay\n"
        "Comment=Download HLS video streams with your browser session\n"
        f"Exec={command_line('--tray')}\n"
        f"Path={spawn.program_dir()}\n"
        "Icon=video-x-generic\n"
        "Terminal=false\n"
        "Categories=Network;FileTransfer;\n"
        "StartupNotify=false\n"
        f"{MARKER}\n"
    )


def is_enabled() -> bool:
    return entry_path().is_file()


def set_enabled(enabled: bool) -> Path:
    path = entry_path()
    if enabled:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".desktop.tmp")
        tmp.write_text(entry_text(), encoding="utf-8")
        os.replace(tmp, path)
    else:
        try:
            path.unlink()
        except FileNotFoundError:
            pass
    return path


windows_overrides(globals(), "autostart", ("entry_path", "is_enabled", "set_enabled"))
