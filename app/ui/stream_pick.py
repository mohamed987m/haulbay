"""Which stream the Download window selects by itself, and the rule that
chose it (the rule and the lengths are logged,
numbers and fixed words only)."""

from __future__ import annotations

import logging

log = logging.getLogger("haulbay")
MAX_LISTED = 8          # the add-on sends at most 8 streams of a tab


def pick(rows, preferred: str, video_duration, loaded: dict):
    """(row or None, rule). `rows`: (playlist address, probe result) in list
    order. The preferred address, else (FR-004) the length nearest the
    playing video's - of one length (0.5 s) the newest load -,
    else the first stream that could be read, else the first."""
    for row, (url, _res) in enumerate(rows):
        if preferred and url == preferred:
            return row, "preferred"
    if video_duration:
        fits = [(abs(res.duration - video_duration), row, loaded.get(url) or 0)
                for row, (url, res) in enumerate(rows) if res.ok and res.duration]
        if fits:
            near = min(fits)[0] + 0.5
            return max((f for f in fits if f[0] <= near), key=lambda f: (f[2], -f[0]))[1], \
                "duration"
    for row, (_url, res) in enumerate(rows):
        if res.ok:
            return row, "first-ok"
    return (0, "first") if rows else (None, "none")


def _secs(n) -> str:
    return f"{n:.1f}" if n else "none"


def facts(rows, stream_index: int, auto_stream, auto_rule: str, player,
          mode: str, start, end) -> str:
    """"picked s2 rule=duration gap=0.4 player=1432.5 durations s1=30.0
    s2=1432.1 mode=full". `rows`: (stream index, probe result) in list
    order. Empty when it cannot be built (never fails the Download press)."""
    try:
        listed = [i for i, _res in rows]
        durations = [(res.duration if res.ok else None) for _i, res in rows]
        row = listed.index(stream_index)
        rule = auto_rule if stream_index == auto_stream else "user"
        gap = abs(durations[row] - player) if durations[row] and player else None
        return (f"picked s{row + 1} rule={rule} gap={'none' if gap is None else f'{gap:.1f}'} "
                f"player={_secs(player) if player else 'unknown'} durations "
                + " ".join(f"s{n}={_secs(d)}" for n, d in enumerate(durations[:MAX_LISTED], 1))
                + (" mode=full" if mode == "full" else
                   f" mode=range start={float(start or 0):.1f} end={_secs(end)}"))
    except Exception:       # noqa: BLE001 - a diagnosis only
        log.debug("the pick facts could not be built", exc_info=True)
        return ""
