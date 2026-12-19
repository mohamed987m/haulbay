"""Startup recovery.

At start, every stored row the last session left in a state that needs a
live runner or a live wait (queued, preparing, downloading, paused, merging,
cancelling, needs_link) becomes `cancelled` with reason `recovered`: the
parts and the work folder stay, and Continue / Re-detect go on from them.
A paused row too: its runner ended with the
app, so it is a stopped row now, never a dead "paused" one. No row is ever
recovered to `failed`. `AT_START` decides every state of the table. One log
line per row (job id and the two states, never a URL, title or name).

Then the work folders are swept through `store/workdir` - except in a start
where the history database was unreadable and moved aside:
the folders' rows are in the moved file, so nothing is deleted then.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from . import states

log = logging.getLogger("haulbay")

RECOVERED = "recovered"
# what a runner or a wait of the last session owned -> cancelled (recovered)
TO_CANCELLED = frozenset(states.UNFINISHED)       # one list
# the stored state after a start, for EVERY state of the table (a test
# iterates states.ALL against it: a new state must be decided here)
AT_START = {state: (states.CANCELLED if state in TO_CANCELLED else state)
            for state in states.ALL}
MESSAGE = ("The app closed while this download was running, so it was "
           "stopped. The parts are kept: Continue or Re-detect goes on from them.")
MESSAGE_PAUSED = ("The app closed while this download was paused, so it was "
                  "stopped. The parts are kept: Continue or Re-detect goes on "
                  "from them.")
MESSAGE_ADDED_PAUSED = ("The app closed before this download started. Start queue "
                        "or Continue starts it.")
MESSAGE_NEEDS_LINK = ("The app closed while this download was waiting for a "
                      "fresh browser link. The parts are kept: open the page "
                      "and click Continue.")


def recover_rows(history, restarted: list | None = None) -> int:
    """Reconcile the rows of the last session. Returns how many changed.
    A paused row's kept folder gets its age restarted (the sweep after
    recovery never treated paused parts as old; now they are stopped, their
    age counts from this start); its id goes to `restarted`, so the caller
    restarts the age of its link file too."""
    try:
        rows = history.unfinished()
    except Exception:
        log.exception("startup recovery: could not read the history")
        return 0
    n = 0
    for row in rows:
        old = states.normalise(row.get("state"))
        if old not in TO_CANCELLED:
            continue
        tmp = row.get("tmp_dir") or ""
        if tmp and not Path(tmp).is_dir():
            tmp = ""
        error = {states.NEEDS_LINK: MESSAGE_NEEDS_LINK,
                 states.PAUSED: MESSAGE_PAUSED}.get(old, MESSAGE)
        if old == states.PAUSED and row.get("reason") == "added_paused":
            error = MESSAGE_ADDED_PAUSED        # "Add to queue": it never ran
        try:
            history.update(row["id"], states.CANCELLED, reason=RECOVERED,
                           tmp_dir=tmp, error=error)
        except Exception:
            log.exception("startup recovery: could not update job %s", row.get("id"))
            continue
        log.info("job %s: %s -> %s (%s)", row["id"], old, states.CANCELLED, RECOVERED)
        if old == states.PAUSED:
            restart_age(tmp)
            if restarted is not None:
                restarted.append(row["id"])
        n += 1
    return n


def restart_age(path) -> None:
    """Set a kept file's or folder's age to now (best effort)."""
    if not path:
        return
    try:
        os.utime(path, None)
    except OSError:
        log.warning("startup recovery: could not restart the age of kept parts")


def may_sweep(history) -> bool:
    """No orphan sweep in a start whose database was moved aside."""
    moved = getattr(history, "recovered_from", None)
    if moved is not None:
        log.warning("startup sweep skipped: the history database was "
                    "unreadable and moved aside, so kept downloads are left "
                    "alone this time")
        return False
    return True
