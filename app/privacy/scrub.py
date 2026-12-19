"""Scrubbing of URLs and messages for logs, history and the UI.

Standard library and app.privacy only (FR-009).
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

from .urlparts import safe_path_segments

_IPV4_RE = re.compile(r"\b\d{1,3}(?:\.\d{1,3}){3}\b")
# an IPv6-ish run: two or more colon-separated groups
_IPV6_RE = re.compile(r"(?<![0-9A-Fa-f:.])(?:[0-9A-Fa-f]{0,4}:){2,7}:?"
                      r"[0-9A-Fa-f]{0,4}(?![0-9A-Fa-f:.])")


def _looks_like_ip(candidate: str) -> bool:
    if ":" not in candidate:
        return True  # IPv4 or bracketed - always masked
    if "::" in candidate:
        return True
    # clock times (01:02:03) are not addresses: require a hex letter or a
    # full 8-group address to match
    return bool(re.search(r"[A-Fa-f]", candidate)) or candidate.count(":") >= 3


def mask_ips(text: str) -> str:
    """Replace any IPv4/IPv6 address with <ip> - a signature can also hide the
    client's own address, which must never reach a log, the history or the UI."""
    def _v6(m: "re.Match") -> str:
        cand = m.group(0)
        return "<ip>" if _looks_like_ip(cand) else cand

    text = _IPV6_RE.sub(_v6, text)
    return _IPV4_RE.sub("<ip>", text)


_URL_RE = re.compile(r"https?://[^\s\"'<>\\]+")
# network library errors name the RELATIVE path: "... with url: /a/b?x=y (Caused"
_WITH_URL_RE = re.compile(r"(with url: )(/[^\s]*)")


def scrub_url(url: str) -> str:
    """URL reduced to scheme + host + the last two stable path segments.

    The query string always goes, volatile path pairs (signature, expiry,
    client address) go with it, and what is left is capped - so an expiring
    URL can be recognised in a log without ever printing its secret.
    """
    try:
        parts = urlparse(url)
        port = parts.port       # ":99999" or ":abc" raise here too
    except ValueError:
        return mask_ips(url.split("?", 1)[0])
    host = (parts.hostname or "") + (f":{port}" if port else "")
    if not host:
        return mask_ips(url)
    segs = _hide_tokens(safe_path_segments(parts.path))
    tail = "/".join(segs[-2:])[:60]
    return f"{parts.scheme}://{host}/{tail}" if tail else f"{parts.scheme}://{host}/"


# an opaque id/token in a plain path segment: long, and mixes
# letters with digits. Used by the scrub path ONLY - the matching keys
# (safe_path_segments, stable_url_key) keep the real segment.
_TOKEN_RE = re.compile(r"^(?=[A-Za-z0-9_-]*[A-Za-z])(?=[A-Za-z0-9_-]*[0-9])"
                       r"[A-Za-z0-9_-]{20,}$")


def _hide_tokens(segs: list[str]) -> list[str]:
    out = []
    for seg in segs:
        key, sep, value = seg.partition(":")
        if sep and _TOKEN_RE.match(value):
            out.append(f"{key}:<id>")
        elif _TOKEN_RE.match(seg):
            out.append("<id>")
        else:
            out.append(seg)
    return out


def scrub_message(text: str) -> str:
    """Make a log/UI/history message safe: URLs reduced, addresses masked."""
    if not text:
        return text
    text = _URL_RE.sub(lambda m: scrub_url(m.group(0)), text)
    text = _WITH_URL_RE.sub(_scrub_relative, text)
    return mask_ips(text)


# login-like headers are secret like Cookie (X-Api-Key,
# X-Auth-Token, X-CSRF-Token ...): one rule for the replay, the link file and
# the file downloads' https-to-http drop
_SECRET_NAMES = ("cookie", "authorization")
_SECRET_WORDS = ("auth", "token", "key", "secret", "csrf")


def is_secret_header(name: str) -> bool:
    low = (name or "").lower()
    return low in _SECRET_NAMES or any(w in low for w in _SECRET_WORDS)


_POOL_HOST_RE = re.compile(r"host='[^']*'")


def user_message(text: str) -> str:
    """An error a row shows: no site address at all, no
    token, no IP; the history copy keeps scrub_message's reduced URL."""
    if not text:
        return text
    text = _POOL_HOST_RE.sub("host=(hidden)", text)
    return mask_ips(_URL_RE.sub("(a site address)", text))


def _scrub_relative(m: "re.Match") -> str:
    path = m.group(2).split("?", 1)[0].split("#", 1)[0]
    return m.group(1) + "/" + "/".join(_hide_tokens(safe_path_segments(path))[-2:])[:60]
