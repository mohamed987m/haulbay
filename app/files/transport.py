"""One range of a file job into the `.part` file:
`Accept-Encoding: identity`, the raw body, every
`206` checked against the asked range and the known total, `If-Range` with
the validator, writes at the segment's offset (each worker has its own file
handle: portable, no positional-write call), a segment that was halved
stops at its new end."""

from __future__ import annotations

import re
import time

import requests
import urllib3

from . import segments as seg_plan
from .probe import REFUSED, LinkExpired, ProbeError, open_ranged

CHUNK = 64 * 1024
_RANGE = re.compile(r"^bytes (\d+)-(\d+)/(\d+|\*)$")


class RangeMismatch(ProbeError):
    """A 206 for other bytes than asked: never written."""


class RangesIgnored(Exception):
    """A 200 to a ranged request, or a coded ranged body: the file must be
    fetched as one stream from zero."""


class Busy(Exception):
    def __init__(self, wait: int | None):
        super().__init__("busy")
        self.wait = wait


def fetch(url: str, headers_for, path: str, seg, board, *, total: int | None,
          validator: str = "", cancel=None, on_bytes=None, single: bool = False,
          timeout: float = 30.0, get=requests.get, first_scheme: str = "") -> None:
    """Fetch `seg` (bytes pos+1..end) into `path`. `single`: the one stream
    of a file without ranges: a 200 is written from byte 0."""
    first = seg.pos + 1
    r, _final = open_ranged(url, headers_for, first, seg.end, timeout=timeout,
                            if_range=validator, get=get, first_scheme=first_scheme)
    try:
        status = r.status_code
        if status in REFUSED:
            raise LinkExpired("The site refused the link (it may have expired). "
                              "Open the page in the browser and start the file again.")
        if status in (429, 503):
            raise Busy(seg_plan.retry_after(r.headers.get("Retry-After"), time.time()))
        coded = (r.headers.get("Content-Encoding") or "identity").lower() != "identity"
        if status == 200:
            if not single or first != 0:
                raise RangesIgnored()
        elif status == 206:
            if coded:
                raise RangesIgnored()
            m = _RANGE.match(r.headers.get("Content-Range", "").strip())
            if not m or int(m.group(1)) != first or (
                    seg.end is not None and int(m.group(2)) > seg.end) or (
                    total and m.group(3) != "*" and int(m.group(3)) != total):
                raise RangeMismatch("The site sent other bytes than asked; the part "
                                    "was not written. Try again.")
        else:
            raise ProbeError(f"The site answered {status} for this file. Try again later.")
        body = r.iter_content(CHUNK) if (coded and single) else \
            r.raw.stream(CHUNK, decode_content=False)
        with open(path, "r+b") as f:
            f.seek(first)
            for chunk in body:
                if cancel is not None:
                    cancel()
                with board.lock:
                    end = seg.end
                    room = len(chunk) if end is None else max(0, end - seg.pos)
                data = chunk[:room]
                if data:
                    f.write(data)
                    f.flush()           # on disk before it counts as done
                    with board.lock:
                        seg.pos += len(data)
                    if on_bytes is not None:
                        on_bytes(len(data))
                if end is not None and seg.pos >= end:
                    break
    except (requests.RequestException, urllib3.exceptions.HTTPError, ConnectionError,
            TimeoutError) as e:     # a raw body stream raises urllib3's own errors
        raise ProbeError(f"The connection dropped ({e.__class__.__name__}).") from None
    finally:
        r.close()
