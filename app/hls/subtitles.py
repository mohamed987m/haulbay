"""Subtitles of a stream (inside the
video only; RFC 8216 EXT-X-MEDIA TYPE=SUBTITLES, WebVTT parts), and also
a WebVTT or SRT file the page itself loaded.

The chosen track's media playlist is read, its WebVTT parts are joined into
one file in the work folder (one header, each cue once), and the times are
moved to the saved file's own start, so a range starts at 0;
media.assemble.add_subtitles then puts it inside the video.
shortcut: X-TIMESTAMP-MAP is not applied (the parts are taken as already on
the video's timeline, as the common streams write them); apply it if a
stream shows subtitles shifted by a constant.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from . import fetch, playlist

_TIME = r"(?:(\d+):)?(\d{2}):(\d{2})\.(\d{3})"
_CUE_TIMES = re.compile(rf"^\s*{_TIME}\s+-->\s+{_TIME}(.*)$")


def choices(parsed) -> list[dict]:
    """The subtitle tracks of a master playlist with an address, in order."""
    out, seen = [], set()
    for r in getattr(parsed, "renditions", []) or []:
        if r.type != "SUBTITLES" or not r.uri or r.uri in seen:
            continue
        seen.add(r.uri)
        name = r.name or (r.language or "Subtitles")
        label = f"{name} ({r.language})" if r.language else name
        out.append({"label": label, "name": name, "language": r.language or "",
                    "uri": r.uri, "default": bool(r.default)})
    return out


def _seconds(h, m, s, ms) -> float:
    return int(h or 0) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000


def _stamp(t: float) -> str:
    ms = int(round(max(0.0, t) * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d}.{ms % 1000:03d}"


def merge_vtt(parts: list[str], start: float = 0.0, end: float | None = None) -> str:
    """One WebVTT text from the parts; cues of the saved span [start, end]
    only, moved by -start; a cue repeated by the next part kept once."""
    cues, seen = [], set()
    for text in parts:
        blocks = re.split(r"\n\s*\n", text.replace("\r\n", "\n").replace("\r", "\n"))
        for block in blocks[1:] if blocks and blocks[0].lstrip("﻿").startswith("WEBVTT") else blocks:
            lines = [ln for ln in block.split("\n") if ln.strip()]
            at = next((i for i, ln in enumerate(lines) if "-->" in ln), None)
            if at is None:
                continue            # NOTE, STYLE, REGION or noise
            m = _CUE_TIMES.match(lines[at])
            if not m:
                continue
            t0, t1 = _seconds(*m.group(1, 2, 3, 4)), _seconds(*m.group(5, 6, 7, 8))
            body = "\n".join(lines[at + 1:])
            key = (t0, t1, body)
            if key in seen or t1 <= start or (end is not None and t0 >= end):
                continue
            seen.add(key)
            cues.append((t0, f"{_stamp(t0 - start)} --> {_stamp(t1 - start)}{m.group(9)}\n{body}"))
    cues.sort(key=lambda c: c[0])
    return "WEBVTT\n\n" + "".join(c + "\n\n" for _t, c in cues)


MAX_PARTS = 5000                 # a subtitle track, never an endless list
MAX_BYTES = 32 * 1024 * 1024
MAX_FILE_BYTES = 5 * 1024 * 1024  # one subtitle file a page loaded

_SRT_TIME = re.compile(r"(\d{1,2}:\d{2}:\d{2}),(\d{3})")
_ANY_CUE = re.compile(r"\d{1,2}:\d{2}:\d{2}[,.]\d{3}\s*-->")
_CHARSET = re.compile(r"charset=\s*\"?([\w.:-]+)", re.I)
_FILE_PATH = re.compile(r"\.(vtt|srt)$", re.I)


def _text_of(body: bytes, content_type: str) -> str:
    """A subtitle file's text: UTF-8, else the charset the site declared,
    else UTF-8 with replacement marks (no guessing library is assumed)."""
    try:
        return body.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass
    m = _CHARSET.search(content_type or "")
    try:
        if m:
            return body.decode(m.group(1), "replace")
    except LookupError:
        pass
    return body.decode("utf-8", "replace")


def as_webvtt(text: str) -> str | None:
    """A page's subtitle file as WebVTT text: WebVTT as it is, SRT with its
    times written the WebVTT way; None for anything else (a web page)."""
    text = text.lstrip("\ufeff")
    if text.lstrip().startswith("WEBVTT"):
        return text
    if _ANY_CUE.search(text) and not text.lstrip().startswith("<"):
        return "WEBVTT\n\n" + _SRT_TIME.sub(r"\1.\2", text)
    return None


def _page_file(uri: str, capture, timeout: float, get) -> str:
    """The address is one subtitle file, not a playlist;
    read in pieces, never past MAX_FILE_BYTES (the page chose it)."""
    r = get(uri, headers=capture.replay(uri), timeout=(10, timeout), stream=True)
    try:
        r.raise_for_status()
        body = bytearray()
        for chunk in r.iter_content(64 * 1024):
            body += chunk
            if len(body) > MAX_FILE_BYTES:
                raise playlist.HlsError("The subtitle file is too large.")
    finally:
        r.close()
    vtt = as_webvtt(_text_of(bytes(body), r.headers.get("Content-Type", "")))
    if vtt is None:
        raise playlist.HlsError("The address gave no subtitles.")
    return vtt


def save_vtt(uri: str, capture, out_path: str, start: float = 0.0,
             end: float | None = None, timeout: float = 15.0, get=None,
             cancel=None) -> None:
    """Read the track and write `out_path`; raises on any failure, and
    Cancelled between parts when `cancel` (a CancelToken) is set."""
    import requests

    get = get or requests.get
    try:
        if _FILE_PATH.search(urlsplit(uri).path):
            raise fetch.ExpiredError("a subtitle file")    # asked once, as a file
        text = fetch.fetch_playlist(uri, capture.replay(uri), timeout=timeout)
        parts, segments = [], getattr(playlist.parse_playlist(text, uri), "segments", []) or []
    except fetch.ExpiredError:
        # a subtitle FILE the page loaded is no playlist;
        # read it once as such (a refused or wrong address fails here too)
        parts, segments = [_page_file(uri, capture, timeout, get)], []
    size = 0
    for seg in segments[:MAX_PARTS]:
        if cancel is not None:
            cancel.check()
        r = get(seg.uri, headers=capture.replay(seg.uri), timeout=(10, timeout))
        r.raise_for_status()
        size += len(r.content)
        if size > MAX_BYTES:
            raise playlist.HlsError("The subtitle track is too large.")
        parts.append(r.content.decode("utf-8", "replace"))
    if cancel is not None:
        cancel.check()
    if not parts:
        raise playlist.HlsError("The subtitle track lists no parts.")
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(merge_vtt(parts, start, end))
