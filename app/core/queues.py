"""Queue rules, pure.

No threads, no store, no engine: plain values in, decisions out, so every
rule is a table test. `QueueBook` (core/queue_book.py) applies them.

A member is described by a `Member` snapshot:
- `pos`      its place number in the queue (smaller = earlier)
- `state`    the job state
- `runner`   the job's runner thread is alive
- `by_hand`  the user started or resumed it: outside the limit
- `waiting`  a stopped row that Start queue marked to continue
- `skipped`  turns it was moved to the end of the line
- `retrying` failed, its retry due in a few seconds: it keeps its slot.
             A failed member moved to the end after its
             retries has `waiting` set: it waits for its turn again.
"""

from __future__ import annotations

from dataclasses import dataclass

from . import states

MAIN = 1
# a stopped row the queue continues when the queue is started
CONTINUED_REASONS = frozenset({"queue_stopped", "recovered", "quit"})
_BUSY = frozenset({states.PREPARING, states.DOWNLOADING, states.MERGING,
                   states.CANCELLING})


@dataclass
class Queue:
    id: int
    name: str
    max_running: int | None = None      # None: the main setting
    connections: int | None = None      # None: the main setting
    start_at: str | None = None         # local "YYYY-MM-DDTHH:MM"
    stop_at: str | None = None
    enabled: bool = False               # "Schedule on"
    repeat: bool = False
    remember: bool = False
    after: str = "notify"               # notify | quit | shutdown
    retries: int | None = None          # None: the main setting
    limit_all: int | None = None        # KiB/s for the queue's downloads together
    limit_each: int | None = None       # KiB/s for each of its downloads
    convert_mp4: bool | None = None     # None: the main setting


@dataclass(frozen=True)
class Member:
    id: int
    pos: float
    state: str
    runner: bool = False
    by_hand: bool = False
    waiting: bool = False
    skipped: int = 0
    retrying: bool = False


def effective(queue: Queue, max_running: int, connections: int) -> tuple[int, int]:
    """The queue's own values where its checkbox is ticked, else the main
    settings."""
    return (max(1, int(queue.max_running or max_running)),
            max(1, int(queue.connections or connections)))


def effective_retries(queue: Queue, retries: int) -> int:
    """The queue's own retries when ticked (0 is a value), else the main one."""
    return int(retries if queue.retries is None else queue.retries)


def counts(m: Member) -> bool:
    """Does this member take one of its queue's slots? Only what the QUEUE
    started and is running, or waiting for its retry (a pause frees
    the slot). One being processed (merging: join, trim, convert)
    frees it: the next starts at once;
    `finished` still waits for that save."""
    if m.by_hand or m.state == states.MERGING:
        return False
    return m.state in _BUSY or (m.state == states.QUEUED and m.runner) or m.retrying


def is_waiting(m: Member, give_up: int) -> bool:
    """Waiting for its turn: never started (queued, no runner), paused (and
    not skipped out), or a stopped row marked by Start queue."""
    if m.state == states.QUEUED and not m.runner:
        # a download the user just started is queued for a moment before
        # its runner exists: never the queue's to take
        return not m.by_hand
    if m.state == states.PAUSED:
        return m.skipped < give_up
    return m.waiting and m.state in (states.CANCELLED, states.FAILED)


def to_start(members: list[Member], limit: int, give_up: int) -> list[int]:
    """Ids the queue starts now: lowest place first, as many as free slots."""
    free = limit - sum(1 for m in members if counts(m))
    if free <= 0:
        return []
    line = sorted((m for m in members if is_waiting(m, give_up)), key=lambda m: m.pos)
    return [m.id for m in line[:free]]


def turn_has_come(member: Member, members: list[Member], limit: int,
                  give_up: int, started_by_queue: bool) -> bool:
    """The queue started it, or it is one of the next `limit` waiting."""
    if started_by_queue:
        return True
    line = sorted((m for m in members if m.id != member.id and is_waiting(m, give_up)),
                  key=lambda m: m.pos)
    ahead = sum(1 for m in line if m.pos < member.pos)
    return ahead < limit


def place_after_pause(member: Member, members: list[Member], limit: int,
                      give_up: int, started_by_queue: bool,
                      queue_running: bool) -> tuple[float, int]:
    """(new place, skipped turns) of a member the user just paused.

    Not its turn (or the queue is not running): it keeps its place. Its
    turn: it moves behind the next `limit` waiting members; with fewer
    behind it (the list is over) it goes to the end and one skipped turn is
    counted."""
    if not queue_running or not turn_has_come(member, members, limit, give_up,
                                               started_by_queue):
        return member.pos, member.skipped
    line = sorted((m for m in members if m.id != member.id and is_waiting(m, give_up)),
                  key=lambda m: m.pos)
    if len(line) >= limit:
        before = line[limit - 1].pos
        after = line[limit].pos if len(line) > limit else before + 1.0
        return (before + after) / 2.0, member.skipped
    last = max((m.pos for m in members if m.id != member.id), default=member.pos)
    return max(last, member.pos) + 1.0, member.skipped + 1


def finished(members: list[Member], give_up: int) -> bool:
    """A running queue is finished when nothing waits, runs or needs a
    link (a member skipped out after `give_up` turns does not count)."""
    for m in members:
        if is_waiting(m, give_up) or m.state == states.NEEDS_LINK:
            return False
        if m.state in _BUSY or (m.state == states.QUEUED and m.runner) or m.retrying:
            return False
    return True


def next_place(members: list[Member]) -> float:
    """The place at the end of the line."""
    return max((m.pos for m in members), default=0.0) + 1.0
