"""Video identity: "is this the same video again?".

Pure Python, no Qt, no I/O. Only hashes and a duration are kept, so an
identity can be stored in history.db without any URL text (FR-009).
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .hls.keys import stable_url_key

# share/tracking parameters that never change which video a page shows
TRACKING_PARAMS = {"si", "t", "start", "time_continue", "feature", "fbclid",
                   "gclid", "ref", "ref_src", "igshid"}
DURATION_TOLERANCE = 2.0  # seconds


def page_key(url) -> str:
    """The page URL reduced to what identifies the video."""
    if not url or not isinstance(url, str):
        return ""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return ""
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or not parts.netloc:
        return ""
    query = sorted((k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
                   if not k.lower().startswith("utm_")
                   and k.lower() not in TRACKING_PARAMS)
    path = parts.path.rstrip("/")
    return urlunsplit((scheme, parts.netloc.lower(), path, urlencode(query), ""))


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Identity:
    page_hash: str | None
    stream_hash: str | None
    duration: float | None
    # the chosen quality and audio as
    # canonical JSON of core/resume's variant/audio identity (no URL).
    # None = not recorded (a row of an older version): never matches.
    quality: str | None = None
    audio: str | None = None
    # the bytes of the parts the Download window measured at the
    # fixed places ("count:pos=bytes,..."); None = not measured
    content: str | None = None


_UNSET = object()


def _canon(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def _load(text):
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return _UNSET


def content_of(sizes) -> str | None:
    """The video track's measured parts at `measure_positions`
    (the same places in every quality) as "count:pos=bytes,..."; None
    unless every one of them was measured."""
    from .hls import size as hls_size

    track = (sizes or {}).get("v")
    if track is None:
        return None
    known = dict(zip(track.positions, track.samples))
    places = hls_size.measure_positions(track.count)
    if len(places) < 2 or any(p not in known for p in places):   # review: 2 places at least
        return None
    return f"{track.count}:" + ",".join(f"{p}={int(known[p])}" for p in places)


def identity_of(page_url, playlist_url, duration, variant=_UNSET,
                audio=None, content=None) -> Identity:
    """`variant`: core/resume.variant_identity of the chosen quality (None for
    a media playlist without a choice); left out, the identity has no
    quality and never matches. `audio`: core/resume.audio_identity or None."""
    key = page_key(page_url)
    stream_hash = None
    if playlist_url:
        try:
            stream_hash = _sha(repr(stable_url_key(playlist_url)))
        except (ValueError, TypeError, AttributeError):
            stream_hash = None
    try:
        dur = float(duration) if duration is not None else None
    except (TypeError, ValueError):
        dur = None
    quality = None if variant is _UNSET else _canon(variant)
    audio_text = None if variant is _UNSET else _canon(audio)
    return Identity(_sha(key) if key else None, stream_hash, dur, quality, audio_text,
                    content or None)


def same_quality(a: Identity, b: Identity) -> bool:
    """The same quality and audio, by core/resume's rules (one definition);
    False when either side did not record them."""
    from .core import resume as core_resume

    if a.quality is None or b.quality is None:
        return False
    va, vb = _load(a.quality), _load(b.quality)
    aa, ab = _load(a.audio), _load(b.audio)
    if _UNSET in (va, vb, aa, ab):
        return False
    return (core_resume.same_variant(va, vb) is True
            and core_resume.same_audio(aa, ab) is True)


def same_title(a, b) -> bool:
    """Two known page titles that differ are
    two videos; spaces and case never count, an unknown title never decides."""
    def norm(text):
        text = " ".join(str(text or "").split()).casefold()
        return "" if text == "video" else text      # parse_detect's stand-in for none

    return not (norm(a) and norm(b)) or norm(a) == norm(b)


def same_video(a: Identity | None, b: Identity | None) -> bool:
    """Same duration, quality and audio track; The same
    content fingerprint on BOTH sides (a stream key can collapse, so
    without one it is a fresh download, never a false match; a re-signed
    stream key may differ); and then the same page or the same stream."""
    if a is None or b is None or a.duration is None or b.duration is None:
        return False
    if not same_quality(a, b):
        return False
    if abs(a.duration - b.duration) > DURATION_TOLERANCE:
        return False
    if not (a.content and b.content) or a.content != b.content:
        return False
    if a.page_hash is not None and a.page_hash == b.page_hash:
        return True
    return a.stream_hash is not None and a.stream_hash == b.stream_hash
