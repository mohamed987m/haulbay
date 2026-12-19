"""Reading a page that names no playlist, through yt-dlp.

yt-dlp runs as its own program, so a hang is stopped at the time limit and a
crash never reaches the window. Only readers made for that kind of page are
used (never yt-dlp's catch-all one), so an unknown page costs no request to
any site. No cookies are sent. No address reaches the log or the window."""

from __future__ import annotations

import json
import logging
import re
import subprocess
import sys

from ..platform import spawn
from ..privacy.scrub import scrub_message, user_message

log = logging.getLogger("haulbay")

TIMEOUT = 40.0      # seconds; a reading measured 2-8 s (research section 10)

# the plain reasons a known page gave nothing (research section 14)
INSTALL = "python3 -m pip install --user --break-system-packages yt-dlp"   # Ubuntu, Debian
NOT_INSTALLED = ("The page reader (yt-dlp) is not installed for the Python that runs "
                 f"Haulbay. Install it (on Ubuntu or Debian: {INSTALL}), then try again.")
SIGN_IN = ("The site asks for a sign-in check before it shows this video. "
           "Haulbay cannot read it.")
UNAVAILABLE = "The site says this video is not available."
TOO_MANY = "The site is refusing requests for now. Wait a few minutes, then try again."
TOO_SLOW = "The page took too long to read. Try again."
NO_PLAYLIST = "The page lists no stream Haulbay can download yet."
OTHER = "The page reader could not read this page: "
_MISSING = re.compile(r"No module named '?yt_dlp")
_KNOWN = ((re.compile(r"sign in to confirm|not a bot|confirm your age", re.I), SIGN_IN),
          (re.compile(r"private video|video unavailable|this video is (?:not|no longer) available|"
                      r"been removed", re.I),
           UNAVAILABLE),
          (re.compile(r"HTTP Error 429|too many requests", re.I), TOO_MANY))
_UNKNOWN_PAGE = re.compile(r"no suitable extractor|unsupported url", re.I)
# any address, with or without a scheme ("//host/x", "www.host.test/x")
_ADDRESS = re.compile(r"(?:https?:)?//\S+|\b[\w-]+(?:\.[\w-]+)+(?:/\S*)?")


def command() -> list[str]:
    """yt-dlp's command: from source the Python module; frozen, Haulbay's own
    program with a flag (packaging/launch_app.py hands it to yt-dlp)."""
    if spawn.frozen():
        return spawn.app_command("--yt-dlp")
    return [sys.executable, "-m", "yt_dlp"]


def why(stderr: str) -> str | None:
    """The plain reason in yt-dlp's error output; None for a page it does not
    know (quiet). Never an address, a reader name or a video id."""
    if _MISSING.search(stderr):
        return NOT_INSTALLED
    errors = [ln for ln in stderr.splitlines() if ln.startswith("ERROR:")]  # never a WARNING
    joined = "\n".join(errors)
    if _UNKNOWN_PAGE.search(joined):
        return None
    for pattern, reason in _KNOWN:
        if pattern.search(joined):
            return reason
    # "ERROR: [reader] id: text" and "ERROR: [reader] text" -> "text"
    text = re.sub(r"^ERROR:\s*(?:\[[^\]]*\]\s*)*", "", errors[0] if errors else "")
    text = re.sub(r"^[\w-]{6,}:\s+", "", text)          # a video id
    # scrub_message drops a relative address's query ("with url: /a?x=1")
    text = user_message(scrub_message(_ADDRESS.sub("(an address)", text))).strip()[:200]
    return OTHER + (text or "no reason given.")


def _told(reason: str) -> dict:
    log.info("page reader: %s", reason)
    return {"reason": reason}


def read(url: str, timeout: float = TIMEOUT) -> dict | None:
    """{title, streams (the HLS master playlists, in order)} for a page yt-dlp
    knows; {reason} when it knows the page but gave nothing; None for a page
    it does not know."""
    # nothing read from the user's yt-dlp folders (config, plugins); no site script
    # run, so no second program outlives the time limit. shortcut: no JavaScript
    # means only the kinds of player that need none; ship yt-dlp-ejs and a
    # runtime when the working kinds all need one
    cmd = command() + ["--ignore-config", "--no-plugin-dirs", "--no-js-runtimes",
                       "--no-playlist", "--no-cache-dir",
                       "--use-extractors", "default,-generic", "-J", "--", url]
    try:
        done = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=timeout, **spawn.popen_kwargs())
    except subprocess.TimeoutExpired:
        return _told(TOO_SLOW)
    except OSError as e:
        return _told(f"The page reader could not start ({e.__class__.__name__}).")
    if done.returncode != 0:
        reason = why(done.stderr.decode("utf-8", "replace"))
        if reason is None:
            log.info("page reader: not a kind of page it knows")
            return None
        return _told(reason)
    try:
        info = json.loads(done.stdout)
    except ValueError:
        return _told(OTHER + "an answer that is not JSON.")
    # shortcut: HLS masters only; a page whose formats are plain files only gives
    # nothing yet - add them when a page that needs it is seen
    streams = []
    for f in info.get("formats") or []:
        master = f.get("manifest_url")
        if str(f.get("protocol", "")).startswith("m3u8") and master and master not in streams:
            streams.append(master)
    if not streams:
        return _told(NO_PLAYLIST)
    log.info("page reader: %d playlist(s)", len(streams))
    return {"title": str(info.get("title") or ""), "streams": streams}
