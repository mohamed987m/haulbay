"""Fetching a playlist with the browser's captured headers replayed.

A refusal by the site (401/403/404/410) or a web page where a playlist was
expected raises `ExpiredError`: the signed link or the session is no longer
usable. The caller decides what that means (wait for a fresh link) by the
type, never by the message text."""

from __future__ import annotations

from ..dash import mpd

from .playlist import HlsError

# statuses that mean "this signed link / session is not usable any more"
EXPIRED_STATUS = {400, 401, 403, 404, 410, 451}
PLAYLIST_EXPIRED_STATUS = {401, 403, 404, 410}


class ExpiredError(HlsError):
    """The site refused the link (expired signature, ended session)."""


def refused_part(status: int) -> ExpiredError:
    """The plain-language refusal of a stream part (a download or
    a size probe)."""
    return ExpiredError(
        f"The site refused a stream segment ({status}) - the link has probably "
        "expired or the session ended. Reload the page, then click Re-detect.")


def fetch_playlist(url: str, headers: dict, timeout: float = 15.0,
                   cancel=None) -> str:
    """GET the playlist text, replaying the browser's captured headers."""
    import requests

    if cancel is not None:
        cancel.check()
    r = requests.get(url, headers=headers, timeout=timeout, allow_redirects=True, stream=True)
    try:
        if r.status_code in PLAYLIST_EXPIRED_STATUS:
            raise ExpiredError(
                f"The stream link was refused ({r.status_code}). It has probably expired or the "
                "page requires a fresh session - reload the page and download again."
            )
        r.raise_for_status()
        # the first bytes decide; a body that is not a
        # playlist (a hidden-playlist candidate that was something else) is
        # never read further, and no playlist is read past MAX_PLAYLIST_BYTES
        data = bytearray()
        for chunk in r.iter_content(64 * 1024):
            if cancel is not None:
                cancel.check()
            data += chunk
            if len(data) >= 1024 and not _starts_like_playlist(data) \
                    and not mpd.looks_like_mpd(data):
                break
            if len(data) > MAX_PLAYLIST_BYTES:
                raise HlsError("The playlist is too large to be a video playlist.")
    finally:
        r.close()
    data = bytes(data)
    if not _starts_like_playlist(data) and mpd.looks_like_mpd(data):
        # a static DASH manifest, as the HLS text it maps to
        try:
            return mpd.to_hls(data, url)
        except mpd.DashError as e:
            raise HlsError(str(e)) from None
    text = data.decode("utf-8-sig", errors="replace")   # RFC 8216: playlists are UTF-8
    if not text.lstrip().startswith("#EXTM3U"):
        raise ExpiredError(
            "The server returned a web page instead of a video playlist - "
            "the link has probably expired. Reload the page and download again.")
    return text


MAX_PLAYLIST_BYTES = 16 * 1024 * 1024


def _starts_like_playlist(data: bytes) -> bool:
    return data.lstrip(b"\xef\xbb\xbf \t\r\n").startswith(b"#EXTM3U")


# the statuses the old size probe read as "the link is refused"
REFUSED_STATUS = frozenset({401, 403, 410})


def _probe(method: str, url: str, headers: dict, timeout: float):
    """(status, headers) of a request whose body is never read; (None, {})
    on a timeout or a network error."""
    import requests

    try:
        r = requests.request(method, url, headers=headers, timeout=timeout,
                             allow_redirects=True, stream=True)
    except requests.RequestException:
        return None, {}
    r.close()                    # headers only: the body is never read
    return r.status_code, r.headers


def _digits(value) -> int | None:
    value = value or ""
    return int(value) if value.isascii() and value.isdigit() and len(value) < 16 else None


def _word(value) -> str:
    """A header token as a short plain word (never free text from the site)."""
    value = (value or "").strip().lower()[:16]
    return value if value.replace("-", "").isalnum() else ("other" if value else "")


def part_check(url: str, headers: dict, timeout: float = 2.0) -> dict:
    """Diagnosis only (never a size): the facts the old
    HEAD-first sampler judged one part by: a HEAD and a `bytes=0-0` GET,
    headers only. Numbers and fixed words, no URL. `verdict` names the
    check that failed, or "ok"."""
    head, hh = _probe("HEAD", url, headers, timeout)
    get, gh = _probe("GET", url, dict(headers, Range="bytes=0-0"), timeout)
    content_range = gh.get("Content-Range") or ""
    total = _digits(content_range.rpartition("/")[2]) if content_range else None
    head_length = _digits(hh.get("Content-Length")) if head == 200 else None
    if head in REFUSED_STATUS and get in REFUSED_STATUS:
        verdict = "both refused"
    elif (head in REFUSED_STATUS) != (get in REFUSED_STATUS) and get != 206:
        verdict = "one refused"
    elif get == 200:
        verdict = "range ignored"
    elif get != 206:
        verdict = "ranged get failed"
    elif total is None:
        verdict = "no total"
    elif head_length is not None and head_length != total:
        verdict = "lengths differ"
    else:
        verdict = "ok"
    return {"head": head, "head_length": head_length, "get": get,
            "content_range": bool(content_range), "range_total": total,
            "get_length": _digits(gh.get("Content-Length")),
            "encoding": _word(gh.get("Content-Encoding") or hh.get("Content-Encoding")),
            "verdict": verdict}
