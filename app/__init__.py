"""Haulbay - Linux desktop download manager with a Firefox extension.

Downloads HLS video streams reusing the browser's session (no manual
headers), full video or a time range.
"""

__version__ = "0.8.2"

# ---------------------------------------------------------------------------
# Product identity - single source of truth.
#
# Every derived string (socket name, XDG folder names, log file name,
# environment prefix, native-messaging manifest and desktop entry names) is
# computed from here so the identity can never drift between the app, the
# extension manifest and the installer.
# ---------------------------------------------------------------------------

#: Product name shown in window titles, the tray, README and docs.
APP_NAME = "Haulbay"
#: Firefox add-on id - a random GUID in braces, generated once and never
#: changed. Firefox uses it to address this extension and to gate the
#: native-messaging host (FR-010). The id must never change once released.
ADDON_ID = "{97935a21-4dc9-4e83-9e7f-26c071b52467}"
#: The Chrome-family add-on's ids. The first is the local
#: test copy's (fixed by the test key in extension/chromium/public_key.txt);
#: it is public, so any copy loaded in developer mode with that key can reach
#: the app (no more than any program running as the user can). At publish the
#: Chrome Web Store id replaces it; store ids (Chrome, Edge, Opera) are added
#: as each store gives one and never removed. The connection file names them
#: all in allowed_origins.
CHROMIUM_ADDON_IDS: tuple[str, ...] = ("dhnplhamoijpccoiloiegihocgipnldl",)
#: Desktop entry id (file name without the .desktop suffix).
DESKTOP_ID = "haulbay"
#: Environment variable prefix (replaces HAULBAY_).
ENV_PREFIX = "HAULBAY"
#: XDG component names.
CONFIG_DIR_NAME = "haulbay"
STATE_DIR_NAME = "haulbay"
CACHE_DIR_NAME = "haulbay"
#: Application log file name inside the state dir.
LOG_FILE_NAME = "haulbay.log"
#: Native-messaging manifest file name (without the .json suffix).
NATIVE_HOST_MANIFEST_NAME = "haulbay"
#: Unix socket file name (without the .sock suffix).
SOCKET_NAME = "haulbay"
#: Single-instance lock file, next to the socket.
LOCK_FILE_NAME = "haulbay.lock"
# written while the app quits
QUIT_MARK_NAME = "haulbay.quitting"
