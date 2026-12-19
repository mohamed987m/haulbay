"""The standard streams. Platform-specific spot:
on Linux both functions do nothing. On Windows
(app/platform/windows/console.py) the app is a windowed program, so
`--version`, `--register` and the rest print only after it attaches to
the terminal that started it; the native host must switch stdin/stdout to
binary mode before the first framed message.

A missing stream (None, a windowed program without a terminal) is safe
already: `print` and argparse skip it (tests/test_platform_seams.py).
"""

from __future__ import annotations

from . import windows_overrides


def attach_parent_console() -> None:
    """Show this program's output in the terminal that started it."""


def binary_stdio() -> None:
    """Make stdin/stdout carry raw bytes (the host's framed messages)."""


windows_overrides(globals(), "console", ("attach_parent_console", "binary_stdio"))
