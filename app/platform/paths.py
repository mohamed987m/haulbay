"""Filesystem locations (XDG-based): the Linux implementation.

Platform-specific (Linux/XDG): the one place that knows where config, state,
cache and the socket live. Includes the restorable test seam (use_paths).
"""

from __future__ import annotations

import os
from contextlib import contextmanager
from pathlib import Path

from .. import (
    CACHE_DIR_NAME, CONFIG_DIR_NAME, ENV_PREFIX, LOCK_FILE_NAME, QUIT_MARK_NAME,
    SOCKET_NAME, STATE_DIR_NAME)
from . import private, windows_overrides


def _xdg(name: str, default: str) -> Path:
    """An XDG folder; an empty or relative value is ignored, as the XDG spec
    says (cleanup: "XDG_CONFIG_HOME=" meant the folder Haulbay started in)."""
    value = os.environ.get(name, "")
    return Path(value) if os.path.isabs(value) else Path.home() / default


def _config_home() -> Path:
    return _xdg("XDG_CONFIG_HOME", ".config")


def _state_home() -> Path:
    return _xdg("XDG_STATE_HOME", ".local/state")


def _cache_home() -> Path:
    return _xdg("XDG_CACHE_HOME", ".cache")


# Path seam: while use_paths() is active every path below
# comes from this mapping; tests use it instead of replacing module functions.
_paths_override: dict | None = None


def _override(name: str):
    return None if _paths_override is None else _paths_override.get(name)


def config_dir() -> Path:
    return _override("config") or _config_home() / CONFIG_DIR_NAME


def state_dir() -> Path:
    if _override("state"):
        return _override("state")
    override = os.environ.get(f"{ENV_PREFIX}_STATE_DIR")
    if override:
        return Path(override)
    return _state_home() / STATE_DIR_NAME


def cache_dir() -> Path:
    return _override("cache") or _cache_home() / CACHE_DIR_NAME


def settings_path() -> Path:
    return _override("settings") or config_dir() / "settings.json"


# Every function above and below only computes a path: none of them creates
# a folder. Folders are made by the explicit ensure_*()
# calls where a file is about to be written.

def db_path() -> Path:
    return _override("db") or state_dir() / "history.db"


def socket_path() -> Path:
    if _override("runtime"):
        return _override("runtime") / f"{SOCKET_NAME}.sock"
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if runtime and Path(runtime).is_dir():
        return Path(runtime) / f"{SOCKET_NAME}.sock"
    return state_dir() / f"{SOCKET_NAME}.sock"


def quit_mark_path() -> Path:
    """The "shutting down" mark, next to the socket."""
    return socket_path().parent / QUIT_MARK_NAME


def ensure_private_dir(path) -> Path:
    """Create `path` (and its parents) when it is missing; a folder made here
    is 0700. An existing folder is left as it is."""
    path = Path(path)
    if not path.is_dir():
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            private.chmod(path, 0o700)
        except OSError:
            pass
    return path


def ensure_socket_dir() -> Path:
    """Create the folder of socket_path() before the app binds it or takes
    the instance lock. The state-folder fallback (no XDG_RUNTIME_DIR) is
    always made private, as before."""
    folder = socket_path().parent
    ensure_private_dir(folder)
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if not _override("runtime") and not (runtime and Path(runtime).is_dir()):
        try:
            private.chmod(folder, 0o700)
        except OSError:
            pass
    return folder


def _user_dir(name: str) -> str:
    """Linux (Windows reads Known
    Folders instead): the folder `XDG_<name>_DIR` of
    `$XDG_CONFIG_HOME/user-dirs.dirs` ("$HOME/x" or an absolute path) when
    it is an existing folder other than the home folder itself (which means
    "none"); else "". Never creates anything."""
    home = Path.home()
    try:
        lines = (_config_home() / "user-dirs.dirs").read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return ""
    for line in lines:
        key, sep, value = line.strip().partition("=")
        if not sep or key != f"XDG_{name}_DIR":
            continue
        value = value.strip().strip('"')
        if value.startswith("$HOME"):
            value = str(home) + value[len("$HOME"):]
        if value.startswith("/") and os.path.isdir(value) and Path(value) != home:
            return value
    return ""


def downloads_dir() -> str:
    """The system's Downloads folder (XDG_DOWNLOAD_DIR; on
    Windows the Known Folder), else `~/Downloads`, even before it exists
    (never the home folder itself). Never creates it."""
    return _user_dir("DOWNLOAD") or str(Path.home() / "Downloads")


def system_dir(category: str) -> str:
    """Where a category goes when the user chose no folder:
    `<Downloads>/<category>` (Video, Audio, ... Other), made by the first
    download, never by asking. The seam's "videos" override is the folder of
    every category in the tests."""
    if _override("videos"):
        return str(_override("videos"))
    return os.path.join(downloads_dir(), category)


def nearest_existing(folder: str) -> str:
    """Review: the folder itself, else its nearest existing parent
    (a folder window opened on Downloads/Video before the first download
    starts in Downloads); "" stays "". Never creates anything."""
    if not folder:
        return ""
    path = Path(folder)
    while not path.is_dir() and path != path.parent:
        path = path.parent
    return str(path)


def default_output_dir() -> str:
    """The base folder of a new install (the system Downloads folder;
    a saved folder is kept by Settings). The seam's "videos" override is
    the base folder of the tests."""
    if _override("videos"):
        return str(_override("videos"))
    return downloads_dir()


def current_paths() -> dict:
    """Every path the app derives, as it would be used right now."""
    sock = socket_path()
    return {"config": config_dir(), "state": state_dir(), "cache": cache_dir(),
            "runtime": sock.parent, "socket": sock,
            "lock": sock.parent / LOCK_FILE_NAME, "settings": settings_path(),
            "db": db_path(),
            "videos": Path(default_output_dir())}


@contextmanager
def use_paths(root, **overrides):
    """Put every derived path under `root` (config, state, cache, runtime with
    the socket and lock, videos) until the block ends - also when it raises.
    Keyword overrides (config, state, cache, runtime, videos, settings, db)
    pin single paths. Used by the tests; production never calls it."""
    global _paths_override
    root = Path(root)
    layout = {"config": root / "config" / CONFIG_DIR_NAME,
              "state": root / "state" / STATE_DIR_NAME,
              "cache": root / "cache" / CACHE_DIR_NAME,
              "runtime": root / "runtime",
              "videos": root / "Videos"}
    layout.update({k: Path(v) for k, v in overrides.items()})
    unknown = set(layout) - {"config", "state", "cache", "runtime", "videos",
                             "settings", "db"}
    if unknown:
        raise ValueError(f"unknown path names: {sorted(unknown)}")
    for name in ("config", "state", "cache", "runtime", "videos"):
        layout[name].mkdir(parents=True, exist_ok=True)
    private.chmod(layout["runtime"], 0o700)
    previous = _paths_override
    _paths_override = layout
    try:
        yield current_paths()
    finally:
        _paths_override = previous


windows_overrides(globals(), "paths", ("_config_home", "_state_home", "_cache_home", "_user_dir"))
