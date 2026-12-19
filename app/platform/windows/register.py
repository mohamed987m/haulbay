"""Native-messaging registration on Windows.
Platform-specific (Windows); the seam app/platform/register.py keeps the
shared register / ensure / unregister logic and takes the four hooks below.

Installed (T21, machine-wide): the installer's key
HKLM\\Software\\Mozilla\\NativeMessagingHosts\\haulbay names the manifest in
the program folder (its host path relative to it, as Windows allows); the
app only reads it, and makes the per-user parts (the start task) as the
user. From source: the manifest lives in the state folder
(%LOCALAPPDATA%\\haulbay) and the per-user key
HKCU\\Software\\Mozilla\\NativeMessagingHosts\\haulbay points at it. Firefox
reads HKCU first, then HKLM (the 32-bit view, then the 64-bit one), and so
does `registered_host`. Writing makes the on-demand "Haulbay start" task
(the host's fallback, T9); removing removes that task and Task Manager's
login note. A test or sandbox run writes its own manifest file but never
the account's key or tasks."""

from __future__ import annotations

import json
import logging
import os
import tempfile
from pathlib import Path, PureWindowsPath

from ... import ADDON_ID, NATIVE_HOST_MANIFEST_NAME
from . import autostart, paths, spawn, start_timer, winapi

log = logging.getLogger("haulbay")

NM_KEY = r"Software\Mozilla\NativeMessagingHosts"
HOST = NATIVE_HOST_MANIFEST_NAME


def _key(name: str) -> str:
    return f"{NM_KEY}\\{name}"


def _account_ok(name: str) -> bool:
    return name != HOST or not paths.is_sandboxed()


def user_manifest_path(name: str = HOST) -> Path:
    from .. import paths as seam    # the seam: the state folder in use
    return seam.state_dir() / f"{name}.json"


def _key_target(name: str) -> str | None:
    """The manifest path the key names, or None when there is no key."""
    reg = winapi.winreg()
    try:
        with reg.OpenKey(reg.HKEY_CURRENT_USER, _key(name)) as key:
            return reg.QueryValueEx(key, "")[0]
    except OSError:
        return None


def _machine_target(name: str) -> str | None:
    """The manifest path the installer's HKLM key names (read only), or None."""
    reg = winapi.winreg()
    for view in (reg.KEY_WOW64_32KEY, reg.KEY_WOW64_64KEY):     # Firefox's order
        try:
            with reg.OpenKey(reg.HKEY_LOCAL_MACHINE, _key(name), 0, reg.KEY_READ | view) as key:
                return reg.QueryValueEx(key, "")[0]
        except OSError:
            continue
    return None


def _read(target: str) -> dict | None:
    """The manifest, {} when it is missing or broken, None when it is not ours."""
    try:
        data = json.loads(Path(target).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return data if ADDON_ID in data.get("allowed_extensions", []) else None


def _host_of(target: str | None) -> str | None:
    """The host a manifest names, a relative one taken from its folder."""
    data = _read(target) if target else None
    host = data.get("path") if data else None
    if host and not PureWindowsPath(host).is_absolute():   # Windows rules on any system
        host = str(Path(target).parent / host)
    return host or None


def _same(a: str | None, b) -> bool:
    return a is not None and os.path.normcase(os.path.normpath(a)) == \
        os.path.normcase(os.path.normpath(str(b)))


def registered_host(name: str = HOST) -> str | None:
    """The host Firefox would start: our HKCU key's, else the installer's."""
    target = _key_target(name)
    return _host_of(target if target is not None else _machine_target(name))


def _drop_user_key(name: str) -> None:
    reg = winapi.winreg()
    try:
        reg.DeleteKey(reg.HKEY_CURRENT_USER, _key(name))
    except FileNotFoundError:
        pass
    user_manifest_path(name).unlink(missing_ok=True)


def write_host(host: Path, name: str = HOST, task: str = spawn.START_TASK) -> Path:
    """Write the manifest, point the key at it, make the start task. When
    the installer's HKLM entry already names `host`, only this user's start
    task is made, and our own older per-user key goes (it would hide HKLM)."""
    from .. import register as seam     # the seam: the one manifest text
    machine = _machine_target(name) if _account_ok(name) else None
    if machine is not None and _same(_host_of(machine), host):
        target = _key_target(name)
        if target is not None and _read(target) is not None:
            _drop_user_key(name)
        if not start_timer.make_start_task(task):
            log.warning("the start task was not made: the app starts only by breakaway")
        return Path(machine)
    path = user_manifest_path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(dict(seam.manifest(host), name=name), indent=2) + "\n")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    if not _account_ok(name):
        log.warning("a test or sandbox run: the Firefox key and the start task are not changed")
        return path
    reg = winapi.winreg()
    with reg.CreateKey(reg.HKEY_CURRENT_USER, _key(name)) as key:
        reg.SetValueEx(key, "", 0, reg.REG_SZ, str(path))
    if not start_timer.make_start_task(task):
        log.warning("the start task was not made: the app starts only by breakaway")
    return path


def remove_host(name: str = HOST, task: str = spawn.START_TASK,
                run_value: str = autostart.VALUE) -> bool:
    """Remove our key (also one whose manifest is gone), the manifest, the
    start task and Task Manager's login note; never a key whose manifest
    names another add-on. True when there was one."""
    if not _account_ok(name):
        return False
    target = _key_target(name)
    if target is not None and _read(target) is None:
        return False            # a key of another add-on
    if target is None:
        machine = _machine_target(name)
        if machine is None or _read(machine) is None:
            return False        # nothing of ours (the HKLM key is the uninstaller's)
    else:
        _drop_user_key(name)
    start_timer.delete(task)
    autostart.forget_approval(run_value)
    return True


def ensure_view(name: str = HOST) -> str | None:
    """`registered_host` as the seam's ensure() sees it: the installed
    program counts as registered for this user only once this user's start
    task exists, so each account's first start makes its own."""
    host = registered_host(name)
    if (host and _key_target(name) is None and _account_ok(name)
            and not start_timer.exists(spawn.START_TASK)):
        return None
    return host


# the names the seam app/platform/register.py takes (windows_overrides)
_registered_host, _write_host, _remove_host = ensure_view, write_host, remove_host


# ---- the Chrome family (Chrome, Chromium, Edge, Brave).
# Windows only: each browser reads its HKCU key, which
# names one connection file in the state folder; Edge also falls back to
# Chrome's key. The installer's HKLM entry stays Firefox's alone.
CHROMIUM_KEYS = (r"Software\Google\Chrome\NativeMessagingHosts",
                 r"Software\Chromium\NativeMessagingHosts",
                 r"Software\Microsoft\Edge\NativeMessagingHosts",
                 r"Software\BraveSoftware\Brave-Browser\NativeMessagingHosts")
CHROMIUM_FILE = f"{HOST}-chromium"


def _hkcu_value(subkey: str) -> str | None:
    reg = winapi.winreg()
    try:
        with reg.OpenKey(reg.HKEY_CURRENT_USER, subkey) as key:
            return reg.QueryValueEx(key, "")[0]
    except OSError:
        return None


def _json(target: str | Path) -> dict:
    try:
        data = json.loads(Path(target).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _our_key(target: str | None, path: Path, seam) -> bool:
    """A key naming our file, a file of ours, or our file's name where it is
    gone (the state folder moved): ours to repair or remove."""
    if target is None:
        return False
    if _same(target, path) or seam.is_ours_chromium(_json(target)):
        return True
    return Path(target).name == path.name and not Path(target).exists()


def chromium_manifest_paths(installed_only: bool = True) -> list[Path]:
    """Our Chrome-family connection file, when it exists (for --doctor)."""
    path = user_manifest_path(CHROMIUM_FILE)
    return [path] if path.is_file() else []


def write_chromium(host: Path) -> list[Path]:
    """The file and the four keys, when missing or stale; never a key of
    another add-on; no key at all in a test or sandbox run. [] without an id."""
    from .. import register as seam     # the seam: the ids and the manifest text
    if not seam.CHROMIUM_ADDON_IDS:
        return []
    path, want, written = user_manifest_path(CHROMIUM_FILE), seam.chromium_manifest(host), []
    if _json(path) != want:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=f".{path.name}-", dir=path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(json.dumps(want, indent=2) + "\n")
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        written.append(path)
    if paths.is_sandboxed():
        return written
    reg = winapi.winreg()
    for base in CHROMIUM_KEYS:
        subkey = f"{base}\\{HOST}"
        target = _hkcu_value(subkey)
        if target is not None and not _our_key(target, path, seam):
            continue            # another add-on's key
        if target is None or not _same(target, path):
            with reg.CreateKey(reg.HKEY_CURRENT_USER, subkey) as key:
                reg.SetValueEx(key, "", 0, reg.REG_SZ, str(path))
            written.append(Path(subkey))
    return written


def remove_chromium() -> bool:
    """Our keys and file go; another add-on's key stays."""
    from .. import register as seam
    path, removed = user_manifest_path(CHROMIUM_FILE), False
    if not paths.is_sandboxed():
        reg = winapi.winreg()
        for base in CHROMIUM_KEYS:
            subkey = f"{base}\\{HOST}"
            target = _hkcu_value(subkey)
            if _our_key(target, path, seam):
                try:
                    reg.DeleteKey(reg.HKEY_CURRENT_USER, subkey)
                except FileNotFoundError:
                    pass
                removed = True
    if path.is_file() and seam.is_ours_chromium(_json(path)):
        path.unlink(missing_ok=True)
        removed = True
    return removed

