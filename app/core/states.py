"""The ONE job state machine: the state names, the sets
the rest of the app reads, and the allowed-transition table.

`JobEngine.transition` is the only writer of a job's state and refuses any
move this table does not list. Requests from the UI and IPC (pause, cancel,
continue) ask the engine; they never assign a state themselves.
"""

from __future__ import annotations

QUEUED = "queued"
PREPARING = "preparing"
DOWNLOADING = "downloading"
PAUSED = "paused"
MERGING = "merging"
NEEDS_LINK = "needs_link"        # older versions: "waiting"
CANCELLING = "cancelling"
CANCELLED = "cancelled"
FAILED = "failed"
DONE = "done"

ALL = (QUEUED, PREPARING, DOWNLOADING, PAUSED, MERGING, NEEDS_LINK,
       CANCELLING, CANCELLED, FAILED, DONE)
# a runner works on the job (or is about to)
RUNNING = frozenset({QUEUED, PREPARING, DOWNLOADING, MERGING})
# shown in the Downloads list / blocks a second download of the same video
ACTIVE = frozenset({QUEUED, PREPARING, DOWNLOADING, PAUSED, MERGING,
                    NEEDS_LINK, CANCELLING})
# can be continued (Retry / Re-detect / Continue)
RESUMABLE = frozenset({PAUSED, FAILED, CANCELLED, NEEDS_LINK})
RESTING = frozenset({CANCELLED, FAILED, DONE})
# not finished: never pruned, reconciled at start
UNFINISHED = (QUEUED, PREPARING, PAUSED, DOWNLOADING, MERGING, NEEDS_LINK,
              CANCELLING)
# a user pause is honoured in these
PAUSABLE = frozenset({QUEUED, PREPARING, DOWNLOADING})

# old stored name -> current name (history schema version 2 maps the rows)
RENAMED = {"waiting": NEEDS_LINK}

TRANSITIONS: dict[str, frozenset] = {
    QUEUED: frozenset({PREPARING, PAUSED, CANCELLING, FAILED, NEEDS_LINK}),
    PREPARING: frozenset({DOWNLOADING, NEEDS_LINK, FAILED, PAUSED,
                          CANCELLING, QUEUED}),
    DOWNLOADING: frozenset({MERGING, PAUSED, FAILED, NEEDS_LINK, CANCELLING,
                            QUEUED}),
    # resume goes back to the stage the pause interrupted (the runner is
    # still alive and waits) or to queued (no runner, e.g. after a restart)
    # (a part that was already in flight can still fail or expire)
    PAUSED: frozenset({QUEUED, PREPARING, DOWNLOADING, CANCELLING, FAILED,
                       NEEDS_LINK}),
    MERGING: frozenset({DONE, FAILED, CANCELLING}),
    NEEDS_LINK: frozenset({QUEUED, CANCELLED, FAILED}),
    CANCELLING: frozenset({CANCELLED}),
    CANCELLED: frozenset({QUEUED, NEEDS_LINK}),
    FAILED: frozenset({QUEUED, NEEDS_LINK}),
    DONE: frozenset(),
}


def normalise(state: str | None) -> str:
    """A stored state in today's vocabulary (`waiting` -> `needs_link`)."""
    state = state or ""
    return RENAMED.get(state, state)


def allowed(old: str, new: str) -> bool:
    return new in TRANSITIONS.get(old, frozenset())
