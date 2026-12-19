"""The total size of a stopped download after a restart: pure, so the startup scan, adopt and the tests share one rule.

In this order:
1. the estimate saved in the history row (`size_bytes` with
   `size_estimated` SAMPLED or MEASURED, written at submit and at plan);
   A ROUGH one (older versions saved declared rate x
   duration under that code) is never restored;
2. the kept bytes divided by the kept fraction of the parts, when at
   least `MIN_FRACTION` of them are kept;
3. None: the total cannot be known ("downloaded / ?").

F1 removed the old step "declared bandwidth x the resume file's durations":
a declared rate is never shown as a size.
"""

from __future__ import annotations

MIN_FRACTION = 0.05


SAMPLED = 2     # hls/size: a measured estimate (kept here to stay pure)


def restore_total(row: dict, resume: dict | None, kept_bytes: int) -> int | None:
    """Bytes, an estimate; None when it cannot be known."""
    if int(row.get("size_estimated") or 0) >= SAMPLED and (row.get("size_bytes") or 0) > 0:
        return int(row["size_bytes"])
    done = int(row.get("segments_done") or 0)
    count = int(row.get("segments_total") or 0)
    if kept_bytes > 0 and count > 0 and done / count >= MIN_FRACTION:
        return int(round(kept_bytes * count / done))
    return None
