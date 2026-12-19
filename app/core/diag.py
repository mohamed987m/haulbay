"""The diagnostic log lines (logger
"app.diag"): numbers and fixed words only. Writing one never fails a
download: a line that cannot be built is dropped."""

from __future__ import annotations

import logging
import re
import threading
from collections import Counter

_diag = logging.getLogger("app.diag")
_log = logging.getLogger("haulbay")


def write(build) -> None:
    """Log the text `build()` returns (or its (text, level)); a failing
    build is only dropped."""
    try:
        text = build()
    except Exception:       # noqa: BLE001 - a diagnosis only
        _log.debug("a diagnostic line could not be built", exc_info=True)
        return
    if isinstance(text, tuple):     # (text, level)
        text, level = text
    else:
        level = logging.INFO
    if text:
        _diag.log(level, "%s", text)


def mib(n) -> str:
    """A byte count as "12.3MiB" (no space: one word in a line), else "none"."""
    return f"{n / (1024 * 1024):.1f}MiB" if n else "none"


def word(text, allowed) -> str:
    """`text` when it is one of the fixed `allowed` words, else "other"."""
    return text if text in allowed else ("none" if not text else "other")


def secs(n) -> str:
    return f"{n:.1f}" if n else "none"


VARIANT_RULES = ("none", "highest", "label", "closest", "position", "attributes",
                 "uri-exact", "uri-stable", "empty-master")


def plan_line(job, master, variant, rule, streams, v_tasks, a_tasks, said) -> str:
    """What this run plans from the list it read."""
    listed = {track: len(pl.segments) for track, pl in streams}
    planned = {t: sum(1 for x in tasks if x.track != "i")
               for t, tasks in (("v", v_tasks), ("a", a_tasks))}
    kept = sum(1 for x in (*v_tasks, *a_tasks) if x.track != "i" and x.skip)
    video = streams[0][1]
    return (f"diag job {job.id}: plan list={'master' if master else 'media'} "
            f"type={word((video.playlist_type or '').upper(), ('VOD', 'EVENT'))} "
            f"height={getattr(variant, 'height', 0) or 'none'} "
            f"rule={word(rule, VARIANT_RULES)} "
            f"parts v={planned['v']}/{listed['v']} a={planned['a']}/{listed.get('a', 0)} "
            f"duration={secs(video.duration)} start_duration={secs(said)} "
            f"discontinuities={sum(pl.discontinuities for _t, pl in streams)} kept={kept} "
            f"mode={word(job.mode, ('full', 'range', 'range-full'))}")


# ---- F4, the fetch end: counters of this run, written once ------------------

_lock = threading.Lock()        # parallel part workers count retries
FMP4_BOXES = (b"ftyp", b"styp", b"moof", b"moov", b"sidx", b"emsg", b"prft", b"free")
START_KINDS = ("ts", "fmp4", "audio", "image", "html", "other")


def start_kind(head: bytes) -> str:
    """What a part's first bytes look like (one of START_KINDS)."""
    if head.startswith((b"\x89PNG", b"\xff\xd8\xff", b"GIF8")):
        return "image"      # before "ts": "G" of GIF8 is the TS sync byte
    if head[:1] == b"\x47":
        return "ts"
    if head[4:8] in FMP4_BOXES:
        return "fmp4"
    if head[:3] == b"ID3" or (len(head) > 1 and head[0] == 0xFF and head[1] & 0xF0 == 0xF0):
        return "audio"      # ID3 or an ADTS header
    return "html" if head.lstrip()[:1] == b"<" else "other"


def fetch_begin(job) -> None:
    # shortcut: the counters are the job's, so a worker of a cancelled run that
    # is still in a request when Continue starts may count once in the new run
    job.run_diag = {"retried": set(), "attempts": 0, "codes": Counter()}


def fetch_retry(job, task, error, code) -> None:
    """A part's failed try that will be (or could have been) tried again."""
    import requests
    if code:
        why = str(int(code))
    elif isinstance(error, requests.Timeout):
        why = "timeout"
    elif isinstance(error, requests.exceptions.ChunkedEncodingError):
        why = "cut"         # a body shorter than announced, or broken off
    else:
        why = "connection" if isinstance(error, requests.ConnectionError) else "other"
    with _lock:
        d = job.run_diag
        if d is not None:
            d["retried"].add(task.out_path)
            d["attempts"] += 1
            d["codes"][why] += 1


def _head(path: str) -> bytes | None:
    try:
        with open(path, "rb") as f:
            return f.read(16) or None
    except OSError:
        return None


def fetch_line(job, v_tasks, a_tasks, stopped: bool) -> str:
    tasks = [*v_tasks, *a_tasks]
    heads = {t.out_path: _head(t.out_path) for t in tasks}
    parts = [t for t in tasks if t.track != "i"]
    with _lock:
        d = job.run_diag or {"retried": (), "attempts": 0, "codes": Counter()}
        codes = ",".join(f"{k}:{n}" for k, n in sorted(d["codes"].items())) or "none"
        retried, attempts = len(d["retried"]), d["attempts"]
    starts = Counter(start_kind(h) for h in heads.values() if h)
    return (f"diag job {job.id}: fetch done={sum(1 for t in parts if heads[t.out_path])}"
            f"/{len(parts)} retried={retried} attempts={attempts} codes={codes} "
            f"stopped={'yes' if stopped else 'no'} starts "
            + " ".join(f"{k}={starts[k]}" for k in START_KINDS))


# ---- F5, the save -----------------------------------------------------------

_TIMESTAMPS = re.compile(r"timestamp|monoton|\b[dp]ts\b", re.I)


def error_kinds(lines) -> Counter:
    """ffmpeg's error lines sorted into fixed kinds; the text is dropped."""
    kinds = Counter()
    for line in lines:
        low = line.lower()
        if not low.strip():
            continue
        if _TIMESTAMPS.search(low):
            kinds["timestamps"] += 1
        elif "invalid" in low:
            kinds["invalid-data"] += 1
        elif "corrupt" in low or "error while decoding" in low or "conceal" in low:
            kinds["corrupt"] += 1
        else:
            kinds["other"] += 1
    return kinds


def save_begin(job, expected, lines) -> None:
    """What the save should hold (seconds) and ffmpeg's error kinds."""
    with _lock:
        job.run_diag = {**(job.run_diag or {}), "expected": expected,
                        "kinds": error_kinds(lines)}


def save_line(job, state):
    """(text, level); a WARNING when the file is more than 2 s and 2 %
    shorter than planned."""
    d = job.run_diag or {}
    kinds, expected = d.get("kinds") or Counter(), d.get("expected")
    video = state.get("video_duration")
    short = expected - video if expected and video else None
    text = (f"diag job {job.id}: save ffmpeg_errors={sum(kinds.values())} kinds="
            + (",".join(f"{k}:{n}" for k, n in sorted(kinds.items())) or "none")
            + f" file video={secs(video)} audio={secs(state.get('audio_duration'))} "
            f"expected={secs(expected)} "
            f"short_by={'none' if short is None else f'{short:.1f}'}")
    warn = short is not None and short > 2 and short > 0.02 * expected
    return text, (logging.WARNING if warn else logging.INFO)
