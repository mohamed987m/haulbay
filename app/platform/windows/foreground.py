"""The windows a browser click opens, on Windows. Platform-specific (Windows): a window
owned by a minimized window stays hidden until its owner is restored, so
these windows have no owner (each gets its own taskbar button)."""

from __future__ import annotations

import ctypes
import logging
import sys
from ctypes import wintypes

from . import winapi

log = logging.getLogger("haulbay")
_last_grant = None       # the host says it again only when it changes

FLASHW_ALL, FLASHW_TIMERNOFG = 0x3, 0xC     # caption and taskbar button, until in front


class FLASHWINFO(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("hwnd", wintypes.HWND),
                ("dwFlags", wintypes.DWORD), ("uCount", ctypes.c_uint),
                ("dwTimeout", wintypes.DWORD)]


def owner(main):
    return None


def allow(conn) -> None:
    """The host was started by the browser at the click, so it may let one
    other process take the front: the app at the pipe's other end, never
    every process (ASFW_ANY). The right ends at the user's next input. A
    refusal is silent: the app then only flashes its taskbar button."""
    global _last_grant
    pid = ctypes.c_ulong(0)
    try:
        api = winapi.api()
        if api.GetNamedPipeServerProcessId(conn.handle, ctypes.byref(pid)) and pid.value:
            ok = api.AllowSetForegroundWindow(pid.value)
            # it fails silently when the host has no right itself;
            # stderr only (stdout carries the browser's messages)
            if sys.stderr is not None and bool(ok) is not _last_grant:
                _last_grant = bool(ok)
                sys.stderr.write("haulbay-host: the right to come to the front was "
                                 + ("passed on\n" if ok else
                                    f"not passed on (error {winapi.last_error()})\n"))
                sys.stderr.flush()
    except Exception:   # noqa: BLE001 - never stops the host or the window
        pass


def to_front(window) -> None:
    """Raise and activate (Qt asks Windows for the front, allowed with the
    host's grant); when Windows refuses, flash the taskbar button until the
    window is used, so the user sees that Haulbay is waiting."""
    window.raise_()
    window.activateWindow()
    hwnd = int(window.winId())
    try:
        api = winapi.api()
        if api.GetForegroundWindow() == hwnd:
            log.info("window front: in front")
        else:
            log.info("window front: Windows kept the browser in front; "
                     "the taskbar button flashes")
            info = FLASHWINFO(ctypes.sizeof(FLASHWINFO), hwnd,
                              FLASHW_ALL | FLASHW_TIMERNOFG, 0, 0)
            api.FlashWindowEx(ctypes.pointer(info))
    except Exception:   # noqa: BLE001 - never stops the host or the window
        pass
