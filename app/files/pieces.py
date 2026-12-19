"""A file a site hands out only in pieces, the byte range written
into the address (the last path part or one query value, as the add-on saw
it), each piece an answer of its own (200, or 206 for exactly that piece).
The pieces carry no Range header (the probe of piece 0 may, and falls back).
The end is proven, never guessed: a piece shorter than asked whose length
the site stated, or an MP4 whose boxes (its moov box among them) end exactly
where the data ends and the next asks are refused. Otherwise the job stops
with a plain message and nothing is saved as complete."""

from __future__ import annotations

import struct
import time

import requests
import urllib3

from .piece_address import piece_url
from .probe import REFUSED, LinkExpired, ProbeError, open_ranged
from .segments import TRIES, retry_after

CHUNK = 256 * 1024
UNPROVEN = ("The site stopped handing out the pieces before the end of the file could "
            "be seen, so the file was not saved as complete. Open the page again and retry.")
# a site may send the video encrypted, for its own player only
ENCRYPTED = ("This site sends the video encrypted; only its own player in the browser can "
             "read it. Haulbay cannot save it as a file. Nothing was downloaded.")
NOT_VIDEO = ("The start of this file is no video kind Haulbay knows, so it was not saved "
             "as a video. Nothing was downloaded.")
NO_TRACK = ("The downloaded file holds no video or audio that a player can read, so it was "
            "not saved as a video. The site may send it in a form only its own player reads.")
SAME = ("The site sends the same bytes for every piece, so the file cannot be put "
        "together. Open the page again and retry.")


def boxes_end(path: str, have: int, kinds: set | None = None) -> int | None:
    """For an MP4: the offset where its top-level boxes end, as far as the
    first `have` bytes tell (a box header states its own size); the box
    types read go into `kinds`. None when the file is no MP4, or a header is
    odd (a size of 0 runs to the end)."""
    with open(path, "rb") as f:
        f.seek(4)
        if have < 8 or f.read(4) != b"ftyp":
            return None
        off = 0
        while off + 8 <= have:
            f.seek(off)
            head = f.read(16)
            size, kind = struct.unpack(">I", head[:4])[0], head[4:8]
            if size == 1:
                if off + 16 > have:
                    return off              # the 64-bit size comes with the next piece
                size = struct.unpack(">Q", head[8:16])[0]
            if size < 8 or not all(32 <= c < 127 for c in kind):
                return None
            if kinds is not None:
                kinds.add(kind)
            off += size
        return off


def _piece(url, start, end, headers_for, path, cancel, sleep, get, timeout):
    """Bytes start..end into `path`: (the number written, whether the site
    stated the length), or None when it refuses the piece (404, 416) or
    sends it empty."""
    asked = end - start + 1
    for attempt in range(TRIES):
        r, _final = open_ranged(piece_url(url, start, end), headers_for, 0, None,
                                timeout=timeout, get=get, ranged=False)
        wait = None
        try:
            status = r.status_code
            if status in REFUSED:
                raise LinkExpired("The site refused the link (it may have expired). "
                                  "Open the page in the browser and start the file again.")
            if status in (404, 416):
                return None
            if status in (429, 503):
                wait = retry_after(r.headers.get("Retry-After"), time.time())
            elif status not in (200, 206):
                raise ProbeError(f"The site answered {status} for a piece of this file. "
                                 "Try again later.")
            else:
                length = (r.headers.get("Content-Length") or "").strip()
                coded = (r.headers.get("Content-Encoding") or "identity").lower() != "identity"
                if coded or (length.isdigit() and int(length) > asked):
                    raise ProbeError("The site sent other bytes than the piece asked for; "
                                     "the file was not saved. Try again.")
                written = 0
                with open(path, "r+b") as f:
                    f.seek(start)
                    for chunk in r.raw.stream(CHUNK, decode_content=False):
                        if cancel is not None:
                            cancel()
                        data = chunk[:asked - written]
                        f.write(data)
                        written += len(data)
                        if written >= asked:
                            break
                    f.flush()
                if length.isdigit() and written != int(length):
                    raise ConnectionError("cut")     # a cut answer: asked again
                return (written, length.isdigit()) if written else None
        except (requests.RequestException, urllib3.exceptions.HTTPError, ConnectionError,
                TimeoutError) as e:
            if attempt == TRIES - 1:
                raise ProbeError(f"The connection dropped ({e.__class__.__name__}).") from None
        finally:
            r.close()
        if cancel is not None:
            cancel()
        sleep(2 ** attempt if wait is None else wait)
    raise ProbeError("The site stayed busy. Try again later.")


def _head(path: str, at: int) -> bytes:
    with open(path, "rb") as f:
        f.seek(at)
        return f.read(16)


def download(url: str, piece_size: int, headers_for, part_path: str, *, cancel=None,
             on_bytes=None, sleep=time.sleep, get=requests.get, timeout: float = 30.0) -> list:
    """Fill `part_path` from byte 0, piece after piece; the ranges on disk.
    A normal piece is asked first; only when it is refused, a shorter ask:
    up to the end of the MP4 boxes known so far, or at a box boundary its
    header. shortcut: one connection and no resume after a restart (the
    total is unknown); add several pieces at once when a site proves slow."""
    pos = 0

    def fetch(a, b):
        return _piece(url, a, b, headers_for, part_path, cancel, sleep, get, timeout)

    while True:
        end = pos + piece_size - 1
        answer = fetch(pos, end)
        kinds: set = set()
        chain = boxes_end(part_path, pos, kinds) if pos else None
        if answer is None and chain is not None:
            end = chain - 1 if chain > pos else pos + 7    # the known boxes, or the next header
            answer = fetch(pos, end)
        if answer is None:
            if pos and chain == pos and b"moov" in kinds:   # boxes end here, the moov read
                return [[0, pos - 1]]
            raise ProbeError(UNPROVEN)
        got, stated = answer
        if pos and got >= 16 and _head(part_path, pos) == _head(part_path, 0):
            raise ProbeError(SAME)          # review: the site ignores the range in the address
        pos += got
        if on_bytes is not None:
            on_bytes(got)
        if got < end - (pos - got) + 1:     # a shorter piece: the end, if it is proven
            kinds = set()
            chain = boxes_end(part_path, pos, kinds)
            if not stated or (chain is not None and (chain != pos or b"moov" not in kinds)):
                raise ProbeError(UNPROVEN)
            return [[0, pos - 1]]
