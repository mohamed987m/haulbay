"""The probe of a file job: ONE ranged GET of the first
512 bytes (`Accept-Encoding: identity`) gives the total, the validators,
whether ranges work, the name headers, and the first bytes, so a manifest
is refused instead of saved. Redirects are followed by hand: http and
https only, and `headers_for(url)` is asked again for every hop, so
credentials go only where the capture allows (principle 1)."""

from __future__ import annotations

import time
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

import requests
import urllib3

from ..dash.mpd import looks_like_mpd
from ..privacy.scrub import is_secret_header
from .names import ext_of_bytes

SNIFF = 1024      # the window dash.mpd.looks_like_mpd reads (cleanup: one rule)
MAX_REDIRECTS = 5
REFUSED = (401, 403, 410)


class ProbeError(Exception):
    """A plain-language reason the file cannot be downloaded."""


class LinkExpired(ProbeError):
    """401/403/410: the link needs a fresh one from the browser."""


@dataclass
class FileInfo:
    url: str                     # the final URL after redirects
    total: int | None
    etag: str = ""
    strong: bool = False         # a strong ETag (If-Range may use it, E17)
    last_modified: str = ""
    ranges: bool = False
    disposition: str = ""
    mime: str = ""
    encoding: str = ""           # Content-Encoding other than identity, if any
    manifest: str = ""           # "HLS playlist" / "DASH manifest" when the body is one
    kind: str = ""               # the media kind the first bytes show (".mp4", ...)
    random_start: bool = False   # the first bytes look encrypted (see random_start())
    first_scheme: str = ""       # the link's own scheme: an https start never sends
                                 # credentials to the plain-http final URL


def http_url(url: str) -> bool:
    try:
        return urlsplit(url).scheme in ("http", "https") and bool(urlsplit(url).netloc)
    except ValueError:
        return False


def random_start(first: bytes) -> bool:
    """Whether the first 1 KiB looks like encrypted (random) bytes: about
    251 of the 256 byte values in 1,024 random bytes, far fewer in a format.
    shortcut: compressed data looks random too; only asked where a video must start."""
    return len(first) >= SNIFF and len(set(first[:SNIFF])) >= 235


def manifest_kind(first: bytes) -> str:
    """What a body that is not a file is ("" for a file)."""
    head = first.lstrip(b"\xef\xbb\xbf \t\r\n")
    if head.startswith(b"#EXTM3U"):
        return "HLS playlist"
    if looks_like_mpd(first):
        return "DASH manifest"
    return ""


def total_of(content_range: str) -> int | None:
    tail = (content_range or "").rpartition("/")[2].strip()
    return int(tail) if tail.isdigit() else None


# never replayed from the browser's capture (the probe and the
# ranges set their own; a conditional header would make the site answer 304)
_OWN = {"range", "if-range", "if-none-match", "if-modified-since", "if-match",
        "if-unmodified-since"}


def hop_headers(captured: dict, first_scheme: str, url: str) -> dict:
    """The captured headers for one hop: our own range headers removed, and
    no credentials once a redirect went from https to plain http."""
    downgraded = first_scheme == "https" and urlsplit(url).scheme == "http"
    return {k: v for k, v in captured.items()
            if k.lower() not in _OWN and not (downgraded and is_secret_header(k))}


def open_ranged(url: str, headers_for, first: int, last: int | None, *, timeout: float,
                if_range: str = "", get=requests.get, first_scheme: str = "",
                ranged: bool = True):
    """GET `url` for bytes first..last, following redirects by hand. Returns
    (response, final url); the caller closes the response. `first_scheme`:
    the scheme the link started with, when `url` is already a final one."""
    first_scheme = first_scheme or urlsplit(url).scheme
    for _hop in range(MAX_REDIRECTS + 1):
        if not http_url(url):
            raise ProbeError("The link leads to an address that is not a web page "
                             "(only http and https are downloaded).")
        headers = hop_headers(dict(headers_for(url)), first_scheme, url)
        if ranged:
            headers["Range"] = f"bytes={first}-" + ("" if last is None else str(last))
        headers["Accept-Encoding"] = "identity"
        if if_range:
            headers["If-Range"] = if_range
        try:
            r = get(url, headers=headers, timeout=timeout, stream=True, allow_redirects=False)
        except requests.RequestException as e:
            raise ProbeError(f"The site could not be reached ({e.__class__.__name__}). "
                             "Check the connection, then retry.") from None
        if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("Location"):
            r.close()
            url = urljoin(url, r.headers["Location"])
            continue
        return r, url
    raise ProbeError("The link redirects too often. Open it in the browser, then try again.")


def probe(url: str, headers_for, *, timeout: float = 15.0, get=requests.get,
          sleep=time.sleep) -> FileInfo:
    """Busy answers (429/503) are waited for, Retry-After capped, 5 tries."""
    from .segments import TRIES, retry_after
    for attempt in range(TRIES):
        r, final = open_ranged(url, headers_for, 0, SNIFF - 1, timeout=timeout, get=get)
        if r.status_code == 400:
            # a site that refuses any Range is asked once without one
            r.close()
            r, final = open_ranged(url, headers_for, 0, None, timeout=timeout, get=get,
                                   ranged=False)
        if r.status_code not in (429, 503) or attempt == TRIES - 1:
            break
        wait = retry_after(r.headers.get("Retry-After"), time.time())
        r.close()
        sleep(2 ** attempt if wait is None else wait)
    try:
        status = r.status_code
        if status in REFUSED:
            raise LinkExpired("The site refused the link (it may have expired). "
                              "Open the page in the browser and start the file again.")
        if status == 416:
            raise ProbeError("The site says the file is empty.")
        if status not in (200, 206):
            raise ProbeError(f"The site answered {status} for this file. Try again later.")
        h = r.headers
        encoding = (h.get("Content-Encoding") or "").lower()
        encoding = "" if encoding in ("", "identity") else encoding
        try:
            first = r.raw.read(SNIFF, decode_content=bool(encoding)) or b""
        except (urllib3.exceptions.HTTPError, OSError):
            # a cut or a stall while reading is said plainly
            raise ProbeError("The site stopped sending while the file was checked. "
                             "Check the connection, then retry.") from None
        etag = h.get("ETag") or ""
        if status == 206 and not encoding:
            total, ranges = total_of(h.get("Content-Range", "")), True
        else:
            length = h.get("Content-Length") or ""
            total = int(length) if length.isdigit() and not encoding else None
            ranges = False          # ranges of coded bytes are not usable
        return FileInfo(url=final, total=total, etag=etag,
                        strong=bool(etag) and not etag.startswith("W/"),
                        last_modified=h.get("Last-Modified") or "", ranges=ranges and bool(total),
                        disposition=h.get("Content-Disposition") or "",
                        mime=(h.get("Content-Type") or "").split(";")[0].strip(),
                        encoding=encoding, manifest=manifest_kind(first), kind=ext_of_bytes(first),
                        random_start=random_start(first),
                        first_scheme=urlsplit(url).scheme)
    finally:
        r.close()
