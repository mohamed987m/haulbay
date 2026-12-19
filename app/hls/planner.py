"""The ONE planner: which segments of a media playlist a job needs, for a
full download or a time range, and the resume descriptor that describes
them. The engine (plan and resume inspection) and the size estimate all use
it, so they can never disagree about what a job covers."""

from __future__ import annotations

from .playlist import MediaPlaylist

DESCRIPTOR_VERSION = 1


class RangeError(ValueError):
    """The asked range cannot be cut from this stream. `kind` is "empty"
    (end before start) or "past_end" (start after the end of the video);
    the caller words the message."""

    def __init__(self, kind: str):
        super().__init__(kind)
        self.kind = kind


def resolve_range(duration: float, full: bool, start: float | None,
                  end: float | None) -> tuple[float | None, float | None]:
    """The time range to cut, clamped to the video: (None, None) for full."""
    if full:
        return None, None
    t0 = 0.0 if start is None else max(0.0, min(start, duration))
    t1 = duration if end is None else min(end, duration)
    if t1 <= t0 and start is not None and end is not None:
        raise RangeError("empty")
    if start is not None and start >= duration:
        raise RangeError("past_end")
    return t0, t1


def segment_span(pl: MediaPlaylist, t0: float | None, t1: float | None,
                 duration: float, whole: bool) -> tuple[int, int]:
    """First and last segment index to download. `whole` = every segment
    (a full download, or a range downloaded whole and trimmed afterwards)."""
    if whole or t0 is None:
        return 0, len(pl.segments) - 1
    i0 = pl.index_at(t0)
    i1 = pl.index_at(min(t1, duration - 1e-3))
    return i0, max(i0, i1)


def span_durations(pl: MediaPlaylist, span: tuple[int, int]) -> list[float]:
    i0, i1 = span
    return [round(pl.segments[i].duration, 6) for i in range(i0, i1 + 1)]


def descriptor(*, durations: dict, variant_key, audio_key, start, end,
               mode: str, identity: dict | None = None,
               bandwidth: int | None = None) -> dict:
    """The resume descriptor written to resume.json and compared on resume
    (core/resume.decide). `identity` names the variant by
    its attributes/index and the audio by name/language; the URL keys stay
    as hints. A descriptor without it (older folders) still loads.
    `bandwidth` (bits per second) lets a restart recompute the
    total estimate (core/size_restore); decide() does not compare it."""
    out = {
        "version": DESCRIPTOR_VERSION,
        "segment_count": len(durations.get("v") or []) + len(durations.get("a") or []),
        "durations": {"v": list(durations.get("v") or []),
                      "a": list(durations.get("a") or [])},
        "variant": variant_key,
        "audio": audio_key,
        "range": [start, end],
        "mode": mode,
    }
    if identity is not None:
        out["identity"] = identity
    if bandwidth:
        out["bandwidth"] = int(bandwidth)
    return out
