"""The title bar's light or dark look. Platform-specific: on Linux the desktop draws
the title bar and follows its own theme, so nothing is done here. Windows:
windows/titlebar.py (DWM dark mode)."""

from __future__ import annotations

from . import windows_overrides


def set_dark(window, dark: bool) -> None:
    """Make `window`'s (a QWindow) title bar dark or light."""


windows_overrides(globals(), "titlebar", ("set_dark",))
