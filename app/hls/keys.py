"""Stable keys for signed stream URLs: the same rendition across two fetches
of a master whose query string or path pairs rotate on every request.

Nothing here logs or persists request headers, cookies or tokens (FR-009).
"""

from __future__ import annotations

from urllib.parse import parse_qsl, unquote, urlparse

from ..privacy.urlparts import (
    PATH_KEY_NAMES, VOLATILE_QUERY_PARAMS, safe_path_segments)


def url_path_pairs(url: str) -> list[tuple[str, str]]:
    """The path of a URL as (key, value) pairs; plain segments as (seg, "").

    `/videoplayback/itag/137/sig/<rot>/ip/2001:db8::1/mime/video/mp4` becomes
    [("videoplayback", ""), ("itag", "137"), ("sig", "<rot>"), ("ip", "…"),
     ("mime", "video"), ("mp4", "")].
    """
    try:
        path = urlparse(url).path
    except ValueError:
        return []
    out: list[tuple[str, str]] = []
    segs = [s for s in (unquote(p) for p in path.split("/")) if s]
    i = 0
    while i < len(segs):
        name = segs[i].lower()
        if name in PATH_KEY_NAMES:
            value = segs[i + 1] if i + 1 < len(segs) else ""
            out.append((name, value))
            i += 2
            continue
        out.append((segs[i], ""))
        i += 1
    return out


def url_itag(url: str) -> str:
    """The rendition id of a signed URL: the itag pair or the itag= query."""
    if not url:
        return ""
    from urllib.parse import parse_qs

    parsed = urlparse(url)
    q = parse_qs(parsed.query).get("itag")
    if q:
        return q[0]
    return dict(url_path_pairs(url)).get("itag", "")


def stable_url_key(url: str) -> tuple:
    """A key that survives re-signing: (scheme, host, path pieces, stable params).

    Matches the same rendition across two fetches of a rotating master - for
    an audio rendition as well as for a variant (never by exact URI).
    """
    parts = urlparse(url)
    stable = sorted((k.lower(), v) for k, v in parse_qsl(parts.query)
                    if k.lower() not in VOLATILE_QUERY_PARAMS)
    # a DASH Representation is told apart by its fragment
    rep = (parts.fragment,) if parts.fragment.startswith("haulbay-rep=") else ()
    return (parts.scheme, (parts.netloc or "").lower(),
            tuple(safe_path_segments(parts.path)), tuple(stable)) + rep
