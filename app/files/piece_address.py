"""The address of a file a site hands out in pieces, the byte range
written into the last path part or one query value. Standard library only,
so the message check and the link file can use it (review)."""

from __future__ import annotations

import re
from urllib.parse import urlsplit, urlunsplit

MIN_PIECE, MAX_PIECE = 64 * 1024, 64 * 1024 * 1024    # what the app accepts from the add-on
# the raw text, never decoded: the add-on matches the same way
_RANGE = re.compile(r"((?:bytes(?:=|%3[dD]))?)(\d+)-(\d+)")


def _where(url: str):
    """(parts, "path" or the query pair's index, the path parts or query pairs);
    the index is None when the address holds no byte range."""
    parts = urlsplit(url)
    segs = parts.path.split("/")
    if _RANGE.fullmatch(segs[-1]):
        return parts, "path", segs
    pairs = parts.query.split("&")
    for i, pair in enumerate(pairs):
        _name, eq, value = pair.partition("=")
        if eq and _RANGE.fullmatch(value):
            return parts, i, pairs
    return parts, None, None


def is_pieced(url: str) -> bool:
    try:
        return urlsplit(url).scheme in ("http", "https") and _where(url)[1] is not None
    except ValueError:
        return False


def piece_url(url: str, start: int, end: int) -> str:
    """`url` asking for bytes start..end instead (the range rewritten in place)."""
    parts, where, items = _where(url)
    if where is None:
        raise ValueError("The address holds no byte range.")
    if where == "path":
        m = _RANGE.fullmatch(items[-1])
        items[-1] = f"{m.group(1)}{start}-{end}"
        return urlunsplit((parts.scheme, parts.netloc, "/".join(items), parts.query, parts.fragment))
    name, _eq, value = items[where].partition("=")
    items[where] = f"{name}={_RANGE.fullmatch(value).group(1)}{start}-{end}"
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "&".join(items), parts.fragment))


def resource_key(url: str) -> str:
    """The file a piece belongs to, whatever its range and its other query
    values (a fresh link may carry a new key): as the add-on groups them."""
    parts, where, items = _where(url)
    host = f"{parts.scheme}://{(parts.hostname or '').lower()}:{parts.port or ''}"
    if where == "path":
        return host + "/".join(items[:-1]) + "/*"
    return f"{host}{parts.path}?{items[where].partition('=')[0]}"
