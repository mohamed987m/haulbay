"""Matching the variant the dialog chose against a freshly fetched master."""

from __future__ import annotations

import logging
from urllib.parse import parse_qsl, urlsplit

from .keys import stable_url_key, url_itag
from .playlist import MasterPlaylist, Variant

log = logging.getLogger("haulbay")


# ---------------------------------------------------------------------------
# Matching a variant the dialog chose against a master that was fetched again.
# A real site re-signs its URIs on every fetch, so the exact string the dialog
# showed is gone by the time the download starts. The rules are applied in
# order and the first UNIQUE match wins; nothing here ever raises.
# ---------------------------------------------------------------------------


def _attr_key(v: Variant) -> tuple:
    return (v.bandwidth, v.resolution or "", v.codecs or "",
            v.frame_rate or "", v.video_range or "", v.audio_group or "")


# qualities named as players name them
# (Shaka's rule): a portrait frame is turned,
# a frame wider than 16:9 gets the height of a 16:9 frame of its width, and
# the nearest standard tier is used when it is within 8 %.
TIERS = (144, 240, 360, 480, 720, 1080, 1440, 2160, 4320)
TIER_SLACK = 0.08


def tier(width: int, height: int) -> int:
    """The player-style height of a frame; 0 when the frame is unknown."""
    if width <= 0 or height <= 0:
        return 0
    if height > width:
        width, height = height, width
    if width * 9 > height * 16:
        height = round(width * 9 / 16)
    near = min(TIERS, key=lambda t: (abs(t - height), -t))
    return near if abs(near - height) <= near * TIER_SLACK else height


def frame_rate(v: Variant) -> int:
    """FRAME-RATE rounded (59.940 -> 60); 0 when not listed."""
    try:
        return round(float(v.frame_rate or 0))
    except (ValueError, OverflowError):
        return 0


def quality_label(v: Variant, many_rates: bool = True) -> str:
    """"720p60", "1080p", or "900k" when the frame is unknown. The rate is
    added above 30 fps when the list has more than one rate (`many_rates`)."""
    t = tier(v.width, v.height)
    if not t:
        return f"{(v.bandwidth or 0) // 1000}k"
    fps = frame_rate(v)
    return f"{t}p" + (str(fps) if many_rates and fps > 30 else "")


def ladder_labels(ladder) -> list[str]:
    """The labels of a quality list: the rate only when the rates differ."""
    rates = {frame_rate(v) for v in ladder if frame_rate(v)}
    return [quality_label(v, len(rates) > 1) for v in ladder]


def _key_or_none(uri: str):
    try:
        return stable_url_key(uri)
    except ValueError:
        return None


def playing_variant(ladder, tab_playlists) -> int | None:
    """The index in `ladder` of the variant the tab loaded most
    recently (the quality the player plays). `tab_playlists`: urls or
    (url, load time); the exact address wins, then a unique stable key."""
    entries = [(e, 0) if isinstance(e, str) else (e[0], e[1] or 0)
               for e in tab_playlists or ()]
    entries.sort(key=lambda e: e[1], reverse=True)
    for url, _at in entries:
        exact = [i for i, v in enumerate(ladder) if v.uri == url]
        if exact:
            return exact[0]
        try:
            key = stable_url_key(url)
        except ValueError:
            continue
        same = [i for i, v in enumerate(ladder) if v.uri and _key_or_none(v.uri) == key]
        if _unique(same):
            return same[0]
        told = _told_apart(ladder, same, url)
        if told is not None:
            return told
    return None


def _pieces(url: str) -> tuple[dict, list]:
    parts = urlsplit(url)
    query = {k.lower(): v for k, v in parse_qsl(parts.query, keep_blank_values=True)}
    return query, [s for s in parts.path.split("/") if s]


def _told_apart(ladder, same: list[int], url: str) -> int | None:
    """Qualities that share one stable key (they differ only
    in a dropped value such as `id=` or `/source/N/`) are told apart by the
    values that differ BETWEEN them; a token they all share is ignored, and
    so is one the tab's address matches in no quality (it rotates per
    fetch). The one quality whose values equal the tab address's, else None."""
    if len(same) < 2:
        return None
    query, path = _pieces(url)
    known = [(i,) + _pieces(ladder[i].uri) for i in same]
    names = {k for _i, q, _p in known for k in q if len({c[1].get(k) for c in known}) > 1}
    spots = set()
    if all(len(p) == len(path) for _i, _q, p in known):
        spots = {n for n in range(len(path)) if len({c[2][n] for c in known}) > 1}
    names = {k for k in names if query.get(k) in {q.get(k) for _i, q, _p in known}}
    spots = {n for n in spots if path[n] in {p[n] for _i, _q, p in known}}
    if not (names or spots):
        return None
    hits = [i for i, q, p in known if all(q.get(k) == query.get(k) for k in names)
            and all(p[n] == path[n] for n in spots)]
    return hits[0] if _unique(hits) else None


def variant_label(v: Variant) -> str:
    return f"{quality_label(v)} ({v.bandwidth // 1000}k)"


def _unique(matches: list) -> bool:
    return len(matches) == 1


def _itag_of(url: str) -> str:
    """The `itag` of a signed URI (the pair in the path, or the itag= query)."""
    return url_itag(url)


def match_variant(master: MasterPlaylist, chosen_uri: str,
                   attrs: dict | None = None,
                   index: int | None = None,
                   quiet: bool = False) -> tuple[Variant | None, str]:
    """Find the variant the dialog picked in a freshly fetched master.

    Returns (variant, rule) - variant is never None for a non-empty master:
    when nothing matches, the closest quality is used and rule says why.
    `attrs` and `index` are what the dialog knew about its choice and are used
    as later rules so a re-signed playlist still resolves. `quiet`: the
    window's size estimate asks (no download depends on it), so a failed
    match is INFO, not WARNING (Windows production test 3).
    """
    variants = [v for v in master.variants if v.uri]
    if not variants:
        return None, "empty-master"

    def match_failed() -> None:
        itags = [t for t in (_itag_of(v.uri) for v in variants) if t]
        # counts and itags only: a signed URL in the log is a leaked secret
        log.log(
            logging.INFO if quiet else logging.WARNING,
            "%svariant match failed by no rule: requested quality (index %s) is "
            "not in the master any more; master lists %d variant(s)%s",
            "size estimate: " if quiet else "", index, len(variants),
            f", itags {', '.join(itags)}" if itags else "")

    # a) exact URI
    exact = [v for v in variants if v.uri == chosen_uri]
    if exact:
        return exact[0], "uri-exact"

    # b) same scheme/host/path and the same stable parameters: the shared
    # normalizer drops the rotating query AND path pairs, so a site that signs
    # its URIs path-style matches here too
    if chosen_uri:
        try:
            key = stable_url_key(chosen_uri)
        except ValueError:
            key = None
        if key is not None:
            same = [v for v in variants if stable_url_key(v.uri) == key]
            if _unique(same):
                return same[0], "uri-stable"

    # c) the attributes the dialog saw
    if attrs:
        want = (
            int(attrs.get("bandwidth") or 0),
            attrs.get("resolution") or "",
            attrs.get("codecs") or "",
            attrs.get("frame_rate") or "",
            attrs.get("video_range") or "",
            attrs.get("audio_group") or "",
        )
        same = [v for v in variants if _attr_key(v) == want]
        if _unique(same):
            log.info("variant matched by attributes (%s %s) after the URI "
                     "was re-signed", want[1] or f"{want[0] // 1000}k", want[0])
            return same[0], "attributes"

    # d) the position the dialog sent
    if index is not None and 0 <= index < len(variants):
        log.info("variant matched by position (index %s) after the URI was "
                 "re-signed", index)
        return variants[index], "position"

    # nothing unique: keep the download working with the closest quality
    match_failed()
    if attrs is not None and attrs.get("height"):
        height = int(attrs["height"] or 0)
        same_height = [v for v in variants if v.height == height]
        pool = same_height or variants
        closest = min(pool, key=lambda v: (abs(v.bandwidth - int(attrs.get("bandwidth") or v.bandwidth)), -v.bandwidth))
        return closest, "closest"
    return variants[0], "closest"
