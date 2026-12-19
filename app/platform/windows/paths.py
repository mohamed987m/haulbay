"""Windows folders. Platform-specific (Windows).

The base folders of the seam app/platform/paths.py, which appends
`haulbay` to each: config in %APPDATA%, state in %LOCALAPPDATA%, cache in
%LOCALAPPDATA%\\cache (kept apart from the state folder for --purge). An
absolute value of those variables wins (a sandboxed run sets them), else the
Known Folder. Nothing here creates a folder.
"""

from __future__ import annotations

import os
from pathlib import Path

from . import winapi

_KINDS = {"DOWNLOAD": "Downloads", "VIDEOS": "Videos", "MUSIC": "Music",
          "DOCUMENTS": "Documents"}       # the Linux user-dirs keys
_ENV = {"APPDATA": "RoamingAppData", "LOCALAPPDATA": "LocalAppData"}


def _base(env: str) -> Path:
    value = os.environ.get(env, "")
    if os.path.isabs(value):
        return Path(value)
    return Path(winapi.known_folder(winapi.FOLDERID[_ENV[env]]) or Path.home())


def config_home() -> Path:
    return _base("APPDATA")


def state_home() -> Path:
    return _base("LOCALAPPDATA")


def cache_home() -> Path:
    return _base("LOCALAPPDATA") / "cache"


def is_sandboxed() -> bool:
    """True when %APPDATA% or %LOCALAPPDATA% points away from the account's
    own folder (a test or sandbox run), or Windows cannot name that folder:
    then nothing touches the account's registry, Run value or tasks."""
    for env, folder in _ENV.items():
        real = winapi.known_folder(winapi.FOLDERID[folder])
        if not real:
            return True
        value = os.environ.get(env, "")
        if os.path.isabs(value) and (os.path.normcase(os.path.normpath(value))
                                     != os.path.normcase(os.path.normpath(real))):
            return True
    return False


def user_dir(kind: str) -> str:
    """The account's own folder of a kind (Linux user-dirs keys), or "" when
    it is missing, unknown, or the run is sandboxed. Never creates it."""
    folder = _KINDS.get(kind)
    if folder is None or is_sandboxed():
        return ""
    found = winapi.known_folder(winapi.FOLDERID[folder])
    return found if found and os.path.isdir(found) else ""


# the names the seam app/platform/paths.py takes (windows_overrides)
_config_home, _state_home, _cache_home, _user_dir = config_home, state_home, cache_home, user_dir
