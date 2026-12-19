"""Read-only Firefox and add-on presence checks."""

from __future__ import annotations

import configparser
import json
import os
import time
from pathlib import Path

from . import ADDON_ID


class BrowserInfo:
    """Never writes and never contacts anything: /proc and profile files only."""

    CACHE_SECONDS = 10.0  # the status line refreshes every 2 s

    def __init__(self, home: str | None = None, proc_root: str = "/proc"):
        self._home = Path(home) if home else Path.home()
        self._proc = Path(proc_root)
        self._clock = time.monotonic
        self._cached: tuple[float, str, str] | None = None  # (at, firefox, addon)
        self._facts: tuple[float, dict] | None = None

    def profile_roots(self) -> list[Path]:
        base = self._home
        return [
            base / ".mozilla" / "firefox",
            base / "snap" / "firefox" / "common" / ".mozilla" / "firefox",
        ]

    def _profiles(self) -> list[Path]:
        found: list[Path] = []
        for root in self.profile_roots():
            ini = root / "profiles.ini"
            if not ini.is_file():
                continue
            parser = configparser.ConfigParser()
            try:
                parser.read(ini, encoding="utf-8")
            except (OSError, configparser.Error):
                continue
            for section in parser.sections():
                if not section.lower().startswith("profile"):
                    continue
                raw = parser.get(section, "Path", fallback="").strip()
                if not raw:
                    continue
                relative = parser.get(section, "IsRelative", fallback="1")
                path = root / raw if relative not in ("0", "false", "False") else Path(raw)
                if path.is_dir():
                    found.append(path)
        return found

    def addon_state(self) -> str:
        installed = False
        for profile in self._profiles():
            path = profile / "extensions.json"
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            for addon in data.get("addons") or []:
                if addon.get("id") != ADDON_ID:
                    continue
                installed = True
                if (addon.get("active") and not addon.get("userDisabled")
                        and not addon.get("appDisabled")):
                    return "installed and enabled"
        return "installed but disabled" if installed else "not found"

    def firefox_running(self) -> bool:
        try:
            entries = list(self._proc.iterdir())
        except OSError:
            return False
        wanted = {"firefox", "firefox-bin"}
        for entry in entries:
            if not entry.name.isdigit():
                continue
            try:
                raw = (entry / "cmdline").read_bytes()
            except OSError:
                continue
            if not raw:
                continue
            first = raw.split(b"\0", 1)[0].decode("utf-8", "replace")
            if os.path.basename(first) in wanted:
                return True
        return False

    def addon_facts(self) -> str:
        """What the profile files say about the add-on: "enabled", "installed_inactive" (an entry that is
        not active and not turned off - also what the signed copy says while
        a temporary copy with the same id runs), "user_disabled",
        "app_disabled" or "not found". A temporary add-on has NO entry, so
        these facts only explain a missing live connection; they never
        decide that the extension works."""
        found = []
        for profile in self._profiles():
            try:
                data = json.loads((profile / "extensions.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            for addon in data.get("addons") or []:
                if addon.get("id") != ADDON_ID:
                    continue
                if addon.get("userDisabled"):
                    found.append("user_disabled")
                elif addon.get("appDisabled"):
                    found.append("app_disabled")
                elif addon.get("active"):
                    found.append("enabled")
                else:
                    found.append("installed_inactive")
        for best in ("enabled", "installed_inactive", "user_disabled", "app_disabled"):
            if best in found:
                return best
        return "not found"

    def facts(self) -> dict:
        """{"firefox_running", "addon"}, cached like status_text."""
        now = self._clock()
        if self._facts is None or now - self._facts[0] > self.CACHE_SECONDS:
            self._facts = (now, {"firefox_running": self.firefox_running(),
                                 "addon": self.addon_facts()})
        return dict(self._facts[1])

    def status_text(self, connected: bool) -> str:
        # the /proc scan and extensions.json read run at most every 10 s; the
        # connection part is always current
        now = self._clock()
        if self._cached is None or now - self._cached[0] > self.CACHE_SECONDS:
            firefox = "running" if self.firefox_running() else "not running"
            self._cached = (now, firefox, self.addon_state())
        _at, firefox, addon = self._cached
        connection = "connected" if connected else "not connected"
        return (f"Firefox: {firefox} - Extension: {addon} - "
                f"Connection: {connection}")
