"""The total size of a running download: the
engine's glue to hls/size.py. At planning the sizes of a few parts are
sampled from the site; while parts arrive the total is re-estimated from
what is on disk. Totals and the downloaded counter are both RAW part bytes.

The job keeps, per track ("v", "a"), the row described in `start` in
`job.size_progress`; the engine updates it under its counters lock. No sampler here any more (it asked HEAD and stopped on real sites);
the spread parts come from the Download window's measurement, reused by the
download (`adopt`), so the estimate starts from real parts on disk.
"""

from __future__ import annotations

import logging
import os
from collections import Counter
from pathlib import Path

from ..hls.keys import stable_url_key
from ..hls import size as hls_size
from ..store import workdir

log = logging.getLogger("haulbay")


def _track_of(task) -> str:
    """The track of a part ("v"/"a"); an init part says it in its file name."""
    if task.track == "i":
        return Path(task.out_path).stem.rsplit("-", 1)[-1]
    return task.track


def start(job, v_tasks, a_tasks, durations: dict | None = None) -> None:
    """Counters from the planned parts; the kept parts (skip) count as done.
    A row per track: [parts done, their bytes, part count, init bytes on
    disk, {position: bytes} on disk, the parts' seconds, the first part's
    playlist index]; a position is the part's place in the planned span."""
    progress = {}
    for task in (*v_tasks, *a_tasks):
        name = _track_of(task)
        row = progress.setdefault(name, [0, 0, 0, 0, {}, list((durations or {}).get(name) or []),
                                         None])
        on_disk = os.path.getsize(task.out_path) if task.skip else 0
        if task.track == "i":
            row[3] = on_disk
            continue
        if row[6] is None:
            row[6] = task.index
        row[2] += 1
        if task.skip:
            row[0] += 1
            row[1] += on_disk
            row[4][task.index - row[6]] = on_disk
    job.size_progress = progress


def _part_key(task) -> tuple:
    return (stable_url_key(task.uri), tuple(task.byte_range or ()), task.index)


def adopt(job, v_tasks, a_tasks) -> int:
    """The parts the Download window measured for the chosen
    quality become planned parts on disk (never fetched twice): matched by
    the segment's stable URL key, byte range and place, unencrypted only. The rest
    are deleted. Returns how many were taken."""
    parts = getattr(job, "measured_parts", None) or {}
    job.measured_parts = None
    taken = 0
    # matched by place too, and a key two planned parts share is
    # never taken (addresses told apart only by a value the key drops)
    keys = Counter(_part_key(t) for t in (*v_tasks, *a_tasks) if t.track != "i")
    for task in (*v_tasks, *a_tasks):
        if task.skip or task.track == "i" or task.key is not None:
            continue
        key = _part_key(task)
        if keys[key] > 1:
            continue
        path = parts.pop(key, None)
        if not path or not workdir.is_own(path):
            continue
        try:
            if os.path.getsize(path) > 0:
                os.replace(path, task.out_path)
                task.skip = True
                taken += 1
                continue
        except OSError:
            pass
        try:          # a part that could not be taken is deleted
            os.unlink(path)
        except OSError:
            pass
    for path in parts.values():
        if workdir.is_own(path):
            try:
                os.unlink(path)
            except OSError:
                pass
    return taken


def count_part(job, task, written: int) -> None:
    """One part is on disk (call under the engine's counters lock)."""
    row = job.size_progress.get(_track_of(task))
    if row is None:
        return
    if task.track == "i":
        row[3] = written
    else:
        row[0] += 1
        row[1] += written
        if len(row) > 6 and row[6] is not None:
            row[4][task.index - row[6]] = written


def media_share(job) -> float | None:
    """The share of the video's media time on disk (0-1; exact and
    monotone, size research D5); None before a plan."""
    rows = job.size_progress or {}
    row = rows.get("v") or next(iter(rows.values()), None)
    if not row or len(row) < 6 or not row[5]:
        return None
    seconds = sum(row[5])
    if seconds <= 0:
        return None
    done = sum(row[5][p] for p in list(row[4]) if 0 <= p < len(row[5]))
    return min(1.0, done / seconds)


def current(job) -> tuple[int | None, int]:
    """(total, quality) from the progress and the sample."""
    progress = {k: tuple(v) for k, v in (job.size_progress or {}).items()}
    if not progress:
        return None, hls_size.ROUGH
    return hls_size.running_total(progress, None)


def error(job) -> int:
    """The current total's error bar in bytes; 0 when it cannot be
    told (review 16I: never raises, a size bug never fails a download)."""
    try:
        progress = {k: tuple(v) for k, v in (job.size_progress or {}).items()}
        return hls_size.estimate(progress, None)[1] if progress else 0
    except Exception:
        log.exception("the size's error bar could not be computed")
        return 0


def update(job) -> tuple[bool, int | None, int]:
    """(worth showing, total, quality) after a part: one snapshot of the
    sample, the E15 rule; never raises (a size bug must never
    fail a healthy download). No first total from fewer than
    MIN_FOR_ERROR parts. The old one-move cap
    froze a 2-part total 20-56 % off for half the download; now the total
    moves whenever the new value leaves its own error bar, which is now an
    honest one (`hls/size._track`), and the download fetches a spread
    sample of its parts first (`engine_fetch.interleaved`)."""
    try:
        progress = {k: tuple(v) for k, v in (job.size_progress or {}).items()}
        if not progress:
            return False, None, hls_size.ROUGH
        total, err = hls_size.estimate(progress, None)
        if not total:
            return False, None, hls_size.ROUGH
        quality = hls_size.MEASURED if err <= total * hls_size.SHOWN_EXACT else hls_size.SAMPLED
        if not hls_size.worth_showing(job.size_estimate, total, err):
            return False, total, quality
        if err and not job.size_estimate:
            if sum(r[0] for r in progress.values()) < hls_size.MIN_FOR_ERROR:
                return False, total, quality
        return True, total, quality
    except Exception:
        log.exception("the running size could not be computed")
        return False, None, hls_size.ROUGH
