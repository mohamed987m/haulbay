"""Reading a web page for its HLS links, for the window's "Find video"
(the UI does no network). No
browser session: the page is the Referer and a browser user agent is sent."""

from __future__ import annotations

import re
import time

from ..files.names import shape
from ..privacy.scrub import scrub_message, scrub_url
from . import page_reader
from .capture import Capture

PAGE_MAX = 4 * 1024 * 1024        # a web page is far smaller
PAGE_USER_AGENT = ("Mozilla/5.0 (X11; Linux x86_64; rv:128.0) Gecko/20100101 "
                   "Firefox/128.0")


def page_capture(page_url: str) -> Capture:
    """The headers sent for the playlists found on a page the app read."""
    return Capture(headers={"Referer": page_url, "User-Agent": PAGE_USER_AGENT},
                   user_agent=PAGE_USER_AGENT)


def find_streams(url: str) -> dict:
    """{url, title, streams (at most 8 playlist links), error}."""
    import requests

    # the title and the error reach the window, the job and history: never a token
    result = {"url": url, "streams": [], "error": "", "title": scrub_url(url)}
    # which title was used and why (no text of it)
    status, html_title, reader_word, used = "failed", "", "not-run", "address"
    # Windows test 6: the fetch and the reader share one limit (they took ~75 s)
    deadline = time.monotonic() + page_reader.TIMEOUT
    try:
        # at most PAGE_MAX bytes, so a large file link never fills memory
        with requests.get(
                url, headers={"User-Agent": PAGE_USER_AGENT,
                              "Accept": "text/html,application/xhtml+xml"},
                timeout=(10, 25), stream=True) as resp:
            status = getattr(resp, "status_code", None) or "none"
            body = bytearray()
            for chunk in resp.iter_content(64 * 1024):
                body += chunk
                if len(body) >= PAGE_MAX or time.monotonic() >= deadline:
                    break
            html = bytes(body[:PAGE_MAX]).decode(resp.encoding or "utf-8", errors="replace")
        m = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
        if m:
            html_title = re.sub(r"\s+", " ", m.group(1)).strip()
            result["title"] = html_title or result["title"]
            used = "html" if html_title else used
        found = re.findall(r"https?://[^\s\"'<>\\]+\.m3u8[^\s\"'<>\\]*", html)
        seen = []
        for u in found:
            u = u.replace("\\u002F", "/").replace("\\/", "/")
            if u not in seen:
                seen.append(u)
        result["streams"] = seen[:8]
    except Exception as e:
        result["error"] = scrub_message(f"Could not open the page: {e.__class__.__name__}: {e}")
    if not result["streams"]:
        # a player that names no playlist in its page
        left = deadline - time.monotonic()
        found = page_reader.read(url, timeout=left) if left > 0 else {"reason": page_reader.TOO_SLOW}
        if left > 0:        # the reader ran: its title's shape, or no answer at all
            reader_word = shape(found.get("title")) if found and "title" in found else "no-answer"
        if found and found.get("streams"):
            used = "reader" if found.get("title") else used
            # review: an empty title keeps the scrubbed one (never a token)
            result.update(found, error="", title=found.get("title") or result["title"])
        elif found:
            result["error"] = found["reason"]      # a known page that gave nothing
    result["diag"] = (f"fetch status={status} html_title={shape(html_title)} "
                      f"len={len(html_title)} reader_title={reader_word} used={used}")
    return result
