"""The per-user Firefox registration and its removal.

Firefox starts the native host only through a manifest naming our add-on
(FR-010). Packages install a system one; the app also writes the user's own
at each start when it is missing or stale, because the snap Firefox reads
the user folder (verified) and a package must never write into homes.
`haulbay --register` / `--unregister [--purge]` do it by hand.

Platform-specific spot: Linux keeps the manifest in the
user's `.mozilla/native-messaging-hosts`; Windows
(app/platform/windows/register.py) writes the HKCU key and a manifest file.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
from pathlib import Path

from .. import (ADDON_ID, APP_NAME, CACHE_DIR_NAME, CHROMIUM_ADDON_IDS, CONFIG_DIR_NAME,
                NATIVE_HOST_MANIFEST_NAME, STATE_DIR_NAME)
from . import autostart, paths, spawn, start_timer, windows_overrides

log = logging.getLogger("haulbay")

WRAPPER = "run-haulbay.sh"      # written by install.sh for a from-source install


def user_manifest_path() -> Path:
    return (Path.home() / ".mozilla" / "native-messaging-hosts"
            / f"{NATIVE_HOST_MANIFEST_NAME}.json")


def host_path() -> Path | None:
    """The program Firefox should start: the frozen sibling `haulbay-host`,
    or install.sh's wrapper from source (None when there is none yet)."""
    if spawn.frozen():
        return spawn.program(spawn.HOST_PROGRAM)
    wrapper = spawn.program_dir() / WRAPPER
    return wrapper if wrapper.is_file() else None


def manifest(host: Path) -> dict:
    return {"name": NATIVE_HOST_MANIFEST_NAME,
            "description": f"{APP_NAME} native messaging host",
            "path": str(host), "type": "stdio", "allowed_extensions": [ADDON_ID]}


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _registered_host() -> str | None:
    """The host path our user manifest names now, or None."""
    data = _read(user_manifest_path())
    return data.get("path") if ADDON_ID in data.get("allowed_extensions", []) else None


def _write_json(path: Path, data: dict) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(data, indent=2) + "\n")
        os.chmod(tmp, 0o644)        # the browser (another process of this user) reads it
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return path


def _write_host(host: Path) -> Path:
    return _write_json(user_manifest_path(), manifest(host))


# ---- the Chrome family (Chrome, Chromium, Edge, Brave,
# Vivaldi). Linux only: each browser reads its own
# per-user folder; Windows (app/platform/windows/register.py) uses keys.
CHROMIUM_BROWSERS = ("google-chrome", "chromium", "microsoft-edge",
                     "BraveSoftware/Brave-Browser", "vivaldi")


def _config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")


def chromium_manifest_paths(installed_only: bool = True) -> list[Path]:
    """Each Chrome-family browser's connection file; by default only for a
    browser whose settings folder exists (it was run at least once)."""
    base = _config_home()
    return [base / b / "NativeMessagingHosts" / f"{NATIVE_HOST_MANIFEST_NAME}.json"
            for b in CHROMIUM_BROWSERS if not installed_only or (base / b).is_dir()]


def chromium_manifest(host: Path) -> dict:
    return {"name": NATIVE_HOST_MANIFEST_NAME,
            "description": f"{APP_NAME} native messaging host",
            "path": str(host), "type": "stdio",
            "allowed_origins": [f"chrome-extension://{i}/" for i in CHROMIUM_ADDON_IDS]}


def is_ours_chromium(data: dict) -> bool:
    """A connection file naming our Chrome-family ids and nobody else's (a
    file shared with another add-on is never ours to rewrite or remove)."""
    ours = {f"chrome-extension://{i}/" for i in CHROMIUM_ADDON_IDS}
    named = set(data.get("allowed_origins") or [])
    return bool(named) and named <= ours


def _chromium_step(host: Path) -> list[Path]:
    """The Chrome-family files; a failure there never costs Firefox's."""
    try:
        return write_chromium(host)
    except OSError as e:
        log.warning("the Chrome-family connection could not be written: %s",
                    e.strerror or e.__class__.__name__)
        return []


def write_chromium(host: Path) -> list[Path]:
    """Write each installed browser's file when missing or stale; never
    over a file naming only another add-on. [] without an id."""
    if not CHROMIUM_ADDON_IDS:
        return []
    want, written = chromium_manifest(host), []
    for path in chromium_manifest_paths():
        have = _read(path)
        if have == want or (path.exists() and not is_ours_chromium(have)):
            continue
        written.append(_write_json(path, want))
    return written


def remove_chromium() -> bool:
    """Remove our Chrome-family files (never another add-on's)."""
    removed = False
    for path in chromium_manifest_paths(installed_only=False):
        if path.is_file() and is_ours_chromium(_read(path)):
            path.unlink(missing_ok=True)
            removed = True
    return removed


def _remove_host() -> bool:
    """Remove our user manifest (never one naming another add-on)."""
    if _registered_host() is None:
        return False
    user_manifest_path().unlink(missing_ok=True)
    return True


def same_path(a, b) -> bool:
    """One file, however spelled (Windows: case and separators)."""
    return a is not None and (os.path.normcase(os.path.normpath(str(a)))
                              == os.path.normcase(os.path.normpath(str(b))))


def register() -> Path | None:
    """Write the user registration for this program; None without a host."""
    host = host_path()
    if host is None:
        return None
    path = _write_host(host)
    _chromium_step(host)
    return path


def ensure() -> bool:
    """At each start of the installed (frozen) app: register when missing or
    pointing elsewhere. From source install.sh owns it. True = written."""
    if not spawn.frozen():
        return False
    host = host_path()
    if not host.is_file():
        return False        # a broken install never points a browser at nothing
    written = not same_path(_registered_host(), host)
    if written:
        _write_host(host)
    if _chromium_step(host):
        log.info("Chrome-family connection registered for this user")
    return written          # still "the Firefox file was written"


def _purge_folder(folder: Path, name: str) -> bool:
    # only Haulbay's own folder: an override pointing elsewhere is never removed
    if folder.name != name or folder.is_symlink() or not folder.is_dir():
        return False
    shutil.rmtree(folder)
    return True


def unregister(purge: bool = False) -> list[str]:
    """Remove every per-user trace: the Firefox registration, the login
    autostart, the scheduled start. `purge` also removes settings, history
    and cache. Downloads are never touched. Returns what was removed."""
    done = []
    if _remove_host():
        done.append("the Firefox connection")
    if remove_chromium():
        done.append("the Chrome-family connection")
    if autostart.is_enabled():
        autostart.set_enabled(False)
        done.append("the start at login")
    if (start_timer.unit_dir() / f"{start_timer.NAME}.timer").exists():
        done.append("the scheduled start")
    start_timer.apply([])           # nothing to do when there is none
    if purge:
        for folder, name in ((paths.config_dir(), CONFIG_DIR_NAME),
                             (paths.state_dir(), STATE_DIR_NAME),
                             (paths.cache_dir(), CACHE_DIR_NAME)):
            if _purge_folder(folder, name):
                done.append(str(folder))
    return done


windows_overrides(globals(), "register", ("user_manifest_path", "_registered_host",
                                          "_write_host", "_remove_host",
                                          "write_chromium", "remove_chromium",
                                          "chromium_manifest_paths"))
