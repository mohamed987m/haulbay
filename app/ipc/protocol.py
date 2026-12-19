"""Protocol v2 of the extension channel: one compact JSON object per line,
`{"v": 2, "type": ..., "id": ...}`; replies carry `re` = the request id.
Protocol v2 also has `size.request` (the popup's size question; answered
later with one `size.result`). An older extension never sends it; an older
app answers it with an `unknown-type` error, which the 0.4.0 extension reads
as "no size". v2 only. A message without `"v": 2` (the old `action` form,
which no shipped extension sends: 0.3.0 and 0.3.1 send v2 with `type`) is
ignored with one log line. Every v2 message is checked here before the
server hands it on; a malformed one gets an `error` reply and the
connection stays.
"""

from __future__ import annotations

import re

from ..files.piece_address import MAX_PIECE, MIN_PIECE, is_pieced

PROTOCOL = 2
HEARTBEAT_SECONDS = 5.0
LINK_TIMEOUT_SECONDS = 10.0
# a connection must say hello within this time, and
# the server keeps at most this many connections open
HELLO_DEADLINE_SECONDS = 5.0
MAX_CLIENTS = 16
# a single newline-delimited message is never this big (a detect payload with
# 8 streams is tens of KB); anything larger is junk or an attack, so the
# connection is dropped instead of buffering it forever
MAX_LINE = 1024 * 1024

# what an extension (or the app's own second launch) may send
TYPES = frozenset({"hello", "ping", "stream.detected", "redetect.ack",
                   "redetect.timeout", "focus", "size.request", "file.request",
                   "download.offer", "page.open"})
# caps of an untrusted file.request
MAX_URL = 8192
MAX_TEXT = 1024
MAX_HEADERS = 64
FILE_TEXT_FIELDS = ("page", "referrer", "suggestedName", "mime", "etag", "title")
# the subtitle files a page loaded, sent with a detect (the add-on keeps 6)
MAX_PAGE_SUBTITLES = 6
# a size question names at most this many streams (as a detect)
MAX_SIZE_STREAMS = 8


class Legacy(Exception):
    """Not a v2 message."""


class ProtocolError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _int_like(value) -> bool:
    if value is None or isinstance(value, bool):
        return value is None
    if isinstance(value, int):
        return True
    if isinstance(value, str):
        return value.strip().lstrip("-").isdigit()
    return False


def _bad(field: str) -> ProtocolError:
    return ProtocolError("bad-message", f"The field {field!r} has the wrong type.")


def check(msg: dict) -> str:
    """The message type of a valid v2 message; raises Legacy or ProtocolError."""
    if msg.get("v") != PROTOCOL:
        raise Legacy()
    mtype = msg.get("type")
    if not isinstance(mtype, str) or mtype not in TYPES:
        raise ProtocolError("unknown-type", f"Unknown message type {mtype!r}.")
    if mtype == "hello" and not _int_like(msg.get("protocol")):
        raise _bad("protocol")
    if mtype == "stream.detected":
        if not _int_like(msg.get("tabId")):
            raise _bad("tabId")
        if not _int_like(msg.get("for_job")):
            raise _bad("for_job")
        for name in ("page", "video", "stream"):
            if msg.get(name) is not None and not isinstance(msg.get(name), dict):
                raise _bad(name)
        streams = msg.get("streams")
        if streams is not None:
            if not isinstance(streams, list) or not all(isinstance(s, dict) for s in streams):
                raise _bad("streams")
            for s in streams:
                cap = s.get("capture")
                if cap is not None and not isinstance(cap, dict):
                    raise _bad("streams.capture")
                if s.get("candidate") is not None and not isinstance(s.get("candidate"), bool):
                    raise _bad("streams.candidate")
        subs = msg.get("subtitles")
        if subs is not None and not (
                isinstance(subs, list) and len(subs) <= MAX_PAGE_SUBTITLES
                and all(isinstance(s, dict) and isinstance(s.get("url"), str)
                        and len(s["url"]) <= MAX_URL
                        and s["url"].lower().startswith(("http://", "https://")) for s in subs)):
            raise _bad("subtitles")
    if mtype == "page.open":
        # a page where the add-on caught nothing
        page = msg.get("page")
        url = page.get("url") if isinstance(page, dict) else None
        if not isinstance(url, str) or len(url) > MAX_URL or \
                not url.lower().startswith(("http://", "https://")):
            raise _bad("page.url")
        authority = url.split("/", 3)[2] if url.count("/") >= 2 else ""
        if not authority or "@" in authority:
            raise _bad("page.url")      # no credentials inside the address
        title = page.get("title")
        if title is not None and (not isinstance(title, str) or len(title) > MAX_TEXT):
            raise _bad("page.title")
    if mtype == "size.request":
        streams = msg.get("streams")
        if not isinstance(streams, list) or len(streams) > MAX_SIZE_STREAMS \
                or not all(isinstance(s, dict) and isinstance(s.get("playlistUrl"), str)
                           for s in streams):
            raise _bad("streams")
        if any(s.get("capture") is not None and not isinstance(s.get("capture"), dict)
               for s in streams):
            raise _bad("streams.capture")
    if mtype == "download.offer":
        # a browser download handed over; checked like a
        # file.request, plus the extension's id for the answer
        offer_id = msg.get("offer_id")
        if not isinstance(offer_id, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", offer_id):
            raise _bad("offer_id")
    if mtype in ("file.request", "download.offer"):
        url = msg.get("url")
        if not isinstance(url, str) or len(url) > MAX_URL or \
                not url.lower().startswith(("http://", "https://")):
            raise _bad("url")
        authority = url.split("/", 3)[2] if url.count("/") >= 2 else ""
        if not authority or "@" in authority:
            raise _bad("url")       # no credentials inside the address
        for name in FILE_TEXT_FIELDS:
            value = msg.get(name)
            if value is not None and (not isinstance(value, str) or len(value) > MAX_URL):
                raise _bad(name)
        total = msg.get("totalBytes")
        if not (total is None or (isinstance(total, int) and not isinstance(total, bool))
                or (isinstance(total, str) and re.fullmatch(r"[0-9]{1,15}", total))) \
                or not _int_like(msg.get("for_job")):
            raise _bad("totalBytes")
        piece = msg.get("pieceSize")
        if piece is not None and (not isinstance(piece, int) or isinstance(piece, bool)
                                  or not MIN_PIECE <= piece <= MAX_PIECE or not is_pieced(url)):
            raise _bad("pieceSize")     # review: only with an address that holds a byte range
        cap = msg.get("capture")
        if cap is not None:
            headers = cap.get("headers") if isinstance(cap, dict) else None
            if not isinstance(cap, dict) or (headers is not None and (
                    not isinstance(headers, dict) or len(headers) > MAX_HEADERS
                    or not all(isinstance(k, str) and isinstance(v, str) and len(v) <= MAX_URL
                               for k, v in headers.items()))):
                raise _bad("capture")
    if mtype in ("redetect.ack", "redetect.timeout"):
        if not _int_like(msg.get("job_id")) or not _int_like(msg.get("for_job")):
            raise _bad("job_id")
    return mtype


# ---- the add-on's facts, checked word by word ---
# Never refused (a bad fact must not stop a download) and never echoed: every
# value becomes a fixed word or a bounded number; missing is "unknown".

def _word(value, words: dict) -> str:
    if value is None:
        return "unknown"
    for key, word in words.items():
        if type(value) is type(key) and value == key:   # True is not 1 here
            return word
    return "other"


def _count(value, top: int) -> str:
    if value is None:
        return "unknown"
    ok = type(value) is int and 0 <= value <= top
    return str(value) if ok else "other"


def _depth(value) -> str:
    n = _count(value, 2)
    return "2+" if n == "2" else n


def _facts(diag) -> dict:
    return diag if isinstance(diag, dict) else {}


def title_facts(diag) -> str:
    """Where the add-on took the title from; never the title."""
    d = _facts(diag)
    return (f"title from={_word(d.get('titleFrom'), {w: w for w in ('tab', 'frame', 'none')})} "
            f"tab_title={_word(d.get('tabTitle'), {True: 'set', False: 'empty'})} "
            f"frame_title={_word(d.get('frameTitle'), {True: 'set', False: 'empty'})}")


def click_facts(diag) -> str:
    d = _facts(diag)
    return (f"click depth={_depth(d.get('depth'))} "
            f"cross={_word(d.get('cross'), {True: 'yes', False: 'no'})}")


def _dash(word: str, prefix: str) -> str:
    return f"{prefix}{word}" if word not in ("unknown", "other") else f"{prefix}-{word}"


def stream_facts(streams) -> str:
    """Per stream (at most 8, the add-on's order), its frame's depth and
    site, whether it is the clicking frame, its age and loads."""
    out = []
    for n, s in enumerate(list(streams or [])[:8], 1):
        d = s.get("diag") if isinstance(s, dict) else None
        if not isinstance(d, dict):
            out.append(f"s{n}=unknown")
            continue
        site = _word(d.get("cross"), {True: "cross", False: "same"})
        frame = _word(d.get("clickFrame"), {True: "click-frame", False: "other-frame"})
        age = _count(d.get("ageS"), 9999)
        # commas, not slashes: the report scrub reads a/b/c as a folder path
        out.append(f"s{n}={_dash(_depth(d.get('depth')), 'depth')},"
                   f"{site if site in ('cross', 'same') else 'site-' + site},"
                   f"{frame if frame.endswith('-frame') else 'frame-' + frame},"
                   f"{_dash(age, 'age')}{'s' if age not in ('unknown', 'other') else ''},"
                   f"{_dash(_count(d.get('loads'), 99), 'loads')}")
    return f"streams={len(list(streams or []))} " + " ".join(out)
