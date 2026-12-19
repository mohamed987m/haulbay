"""The standard streams on Windows (the seam is app/platform/console.py).
Platform-specific (Windows): the installed haulbay.exe is a windowed program,
so it has no stdout until it attaches to the terminal that started it; the
host's text mode would turn every 0x0A of a length prefix into 0x0D 0x0A."""

from __future__ import annotations

import os
import sys

from . import winapi


def attach_parent_console() -> None:
    """Print `--version`, `--register` and the rest in the starting terminal.
    A stream that already exists (python.exe, a redirect) is kept; nothing
    happens when no terminal started this program (Explorer, the Start menu).
    shortcut: cmd does not wait for a windowed program, so the text may come
    after the next prompt; scripts read the exit code (the install check does)."""
    missing = [name for name in ("stdout", "stderr") if getattr(sys, name) is None]
    if not missing or not winapi.api().AttachConsole(winapi.ATTACH_PARENT_PROCESS):
        return
    try:
        stream = open("CONOUT$", "w", encoding="utf-8", errors="replace")
    except OSError:
        return                          # no usable console after all: stay silent
    for name in missing:
        setattr(sys, name, stream)


def binary_stdio() -> None:
    msvcrt = winapi.msvcrt()
    for stream in (sys.stdin, sys.stdout):
        if stream is not None:          # a windowed program may have none
            msvcrt.setmode(stream.fileno(), os.O_BINARY)
