"""The three connection indicators (App, Browser, Extension) as plain text; a live
connection always wins over the add-on file facts (split from view_model)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Connection:
    app: str
    browser: str
    extension: str
    explain: str           # one line under the indicators ("" when fine)
    extension_ok: bool


def connection_text(live: dict, files: dict) -> Connection:
    """`live`: {"connected": bool, "version": str} from the channel's hello;
    `files`: {"firefox_running": bool | None, "addon": one of "enabled",
    "installed_inactive", "user_disabled", "app_disabled", "not found",
    "unknown"} from the Firefox profile. A live connection ALWAYS wins."""
    connected = bool(live.get("connected"))
    version = str(live.get("version") or "").strip()
    running = files.get("firefox_running")
    addon = files.get("addon") or "unknown"
    if connected:
        # the hello does not say which browser (the Chrome add-on
        # was shown as Firefox's), so the words name none
        ext = f"Extension: browser add-on {version} connected" if version \
            else "Extension: browser add-on connected"
        return Connection("App: running", "Browser: open", ext, "", True)
    browser = ("Browser: Firefox is open" if running else
               "Browser: Firefox is not open" if running is False else
               "Browser: unknown")
    if addon in ("enabled", "installed_inactive"):
        ext = "Extension: installed, not running"
        explain = ("The Haulbay extension is installed in Firefox but has not "
                   "connected. Reload the video page; if that does not help, "
                   "restart Firefox.")
    elif addon in ("user_disabled", "app_disabled"):
        ext = "Extension: turned off in Firefox"
        explain = "Turn the Haulbay extension on in Firefox's add-ons page."
    elif addon == "not found":
        ext = "Extension: not found in the Firefox profile"
        explain = "Install the Haulbay extension in Firefox."
    else:
        ext = "Extension: not connected"
        explain = "Open Firefox and reload the video page."
    if running is False:
        explain = "Open Firefox and play the video."
    return Connection("App: running", browser, ext, explain, False)
