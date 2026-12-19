"""The windows a browser click opens, brought where the user sees them.
Platform-specific:
on Linux the desktop brings them to the front.
Windows: windows/foreground.py."""

from __future__ import annotations

from . import windows_overrides


def owner(main):
    """The parent of a window a browser click opens: none, on every system.
    A window owned by the minimized main window stays hidden with it
    (checked by hand on Windows and Linux)."""
    return None


def allow(conn) -> None:
    """Host: before forwarding a browser message, let the app at the other
    end of `conn` come to the front (Windows only)."""


def to_front(window) -> None:
    """App: after a browser-click window is shown, bring it to the front
    (Windows only; the Linux desktop already does)."""


windows_overrides(globals(), "foreground", ("owner", "allow", "to_front"))
