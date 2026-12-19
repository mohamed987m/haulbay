"""A queue's schedule, pure.

Local wall-clock date-times in, decisions out; no threads, no clock of its
own. `core/scheduler.py` calls `due` every 30 s with the time of its last
tick, so a suspend, a clock change or a DST jump is handled at the next
tick (research T1-T5). Each start or stop *occurrence* fires once: the
caller keeps the ones that fired in `done`.

- One-time (Repeat off): the stored date and time. It waits until it is
  used; after its last time `finished` is true and `after_run` switches the
  schedule off (Remember keeps the times, moved to the next day they come;
  without it they are cleared).
- Repeat every day: only the times of day count.
- A start found more than a minute and a half late says "Started late"; one
  older than 12 hours, or whose stop also passed, is skipped with a note.
  Opened by hand, a repeating start that passed before launch is
  not caught up; started by the system timer (`catch_up`) it is.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, time, timedelta

LATE_AFTER = timedelta(seconds=90)      # more than three ticks: missed, not just a tick
CATCH_UP = timedelta(hours=12)
TIMER_EARLY = timedelta(minutes=1)      # the system timer starts Haulbay this early


@dataclass(frozen=True)
class Decision:
    kind: str           # "start" | "stop" | "skip" (a start that is not made)
    at: datetime        # the occurrence it is about
    note: str = ""      # for the queue's line; "" when on time


def parse(text) -> datetime | None:
    """A stored "YYYY-MM-DDTHH:MM" (local), or None."""
    try:
        return datetime.fromisoformat(text) if text else None
    except (TypeError, ValueError):
        return None


def _clock(at: datetime) -> str:
    return at.strftime("%H:%M")


def _latest(of: time, now: datetime) -> datetime:
    """The latest moment at or before `now` with the time of day `of`."""
    at = datetime.combine(now.date(), of)
    return at if at <= now else at - timedelta(days=1)


def _occurrence(queue, field: str, now: datetime) -> datetime | None:
    at = parse(getattr(queue, field))
    if at is None or not queue.repeat:
        return at
    return _latest(at.time(), now)


def due(queue, last: datetime | None, now: datetime, done=frozenset(),
        catch_up: bool = False) -> list[Decision]:
    """What the queue's schedule asks for at this tick, in time order.
    `last`: the previous tick (None at launch); `done`: the (kind, at)
    pairs that already fired; `catch_up`: launched by the system timer."""
    if not queue.enabled:
        return []
    out = []
    for kind, field in (("start", "start_at"), ("stop", "stop_at")):
        at = _occurrence(queue, field, now)
        if at is None or at > now or (kind, at) in done or ("skip", at) in done:
            continue
        if queue.repeat:
            new = at > last if last is not None else (catch_up and kind == "start")
            # the timer launches a minute early: yesterday's daily start is no news
            if not new or (last is None and now - at > CATCH_UP):
                continue
        if kind == "stop":
            out.append(Decision("stop", at))
            continue
        stop = _occurrence(queue, "stop_at", now)
        if now - at > CATCH_UP:
            out.append(Decision("skip", at, f"Skipped the start of {_clock(at)}: "
                                            "it is more than 12 hours ago."))
        elif stop is not None and at < stop <= now:
            out.append(Decision("skip", at, f"Skipped the start of {_clock(at)}: "
                                            f"its stop time {_clock(stop)} has passed too."))
        elif now - at > LATE_AFTER:
            out.append(Decision("start", at, f"Started late: Haulbay was not running "
                                             f"(or the computer was asleep) at {_clock(at)}."))
        else:
            out.append(Decision("start", at))
    return sorted(out, key=lambda d: d.at)


def finished(queue, now: datetime) -> bool:
    """A switched-on one-time schedule whose every time has come."""
    if not queue.enabled or queue.repeat:
        return False
    times = [parse(queue.start_at), parse(queue.stop_at)]
    times = [t for t in times if t is not None]
    return bool(times) and all(t <= now for t in times)


def _next(text, now: datetime) -> str | None:
    at = parse(text)
    if at is None:
        return None
    nxt = datetime.combine(now.date(), at.time())
    if nxt <= now:
        nxt += timedelta(days=1)
    return nxt.strftime("%Y-%m-%dT%H:%M")


def after_run(queue, now: datetime):
    """The queue after its one-time schedule ran: switched off; Remember
    keeps the times (on the next day they come), else they are cleared.
    A repeating schedule is returned unchanged."""
    if queue.repeat:
        return queue
    if queue.remember:
        return replace(queue, enabled=False, start_at=_next(queue.start_at, now),
                       stop_at=_next(queue.stop_at, now))
    return replace(queue, enabled=False, start_at=None, stop_at=None)


def timer_calendar(queues, now: datetime) -> list[str]:
    """The system timer's `OnCalendar=` values: a minute before each
    switched-on start still to come; a repeating one every day."""
    out = []
    for q in queues:
        at = parse(q.start_at) if q.enabled else None
        if at is None:
            continue
        early = at - TIMER_EARLY
        if q.repeat:
            line = early.strftime("*-*-* %H:%M:00")
        elif at > now:
            line = early.strftime("%Y-%m-%d %H:%M:00")
        else:
            continue
        if line not in out:
            out.append(line)
    return out
