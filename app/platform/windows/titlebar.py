"""The title bar on Windows. Platform-specific (Windows): Qt darkens a frame only when Windows'
scheme and the palette agree at the moment it checks, which missed Haulbay's
dark theme in the 0.7.0 test; this sets DWM's dark-mode attribute itself."""

from __future__ import annotations

from . import winapi

DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_USE_IMMERSIVE_DARK_MODE_OLD = 19      # Windows 10 before version 2004


def set_dark(window, dark: bool) -> None:
    hwnd = int(window.winId())
    for attribute in (DWMWA_USE_IMMERSIVE_DARK_MODE, DWMWA_USE_IMMERSIVE_DARK_MODE_OLD):
        if winapi.set_window_attribute(hwnd, attribute, 1 if dark else 0):
            return
