"""The workers of one file job: the segment
plan, a free worker halving the largest remaining range, 5 tries per range
with Retry-After (capped), the per-host cap around every connection, and
one stream from zero when the site ignores ranges. Cancellable through
`cancel()` (it raises)."""

from __future__ import annotations

import threading
import time
from contextlib import nullcontext
from urllib.parse import urlsplit

from . import segments as seg_plan
from .probe import FileInfo, LinkExpired, ProbeError
from .transport import Busy, RangesIgnored, fetch

BACKOFF = (1, 2, 4, 8)


def validator_of(info: FileInfo) -> str:
    """A strong ETag, else the date; "" means no safe resume."""
    if info.strong:
        return info.etag
    return info.last_modified


class _Paused(Exception):
    """A paused worker leaves its connection and its host slot."""


def download(info: FileInfo, headers_for, part_path: str, *, concurrency: int = 2,
             done: list | None = None, cancel=None, on_bytes=None, on_reset=None,
             limit=None, sleep=time.sleep, get=None, _restarted: bool = False,
             on_disk: list | None = None, paused=None) -> list:
    """Fill `part_path` (already sized) with the bytes not in `done`.
    Returns the ranges on disk (`done` included). Raises LinkExpired,
    ProbeError or what `cancel()` raises; `on_disk` (a list) is filled with
    the ranges on disk however it ends, for the resume record. `paused()`
    True: with ranges the workers let go of the site until `cancel()`
    returns (it waits while paused); one stream without ranges holds on."""
    kw = {} if get is None else {"get": get}
    total = info.total
    ranges_ok = info.ranges and bool(total)
    if ranges_ok:
        todo = seg_plan.missing(done or [], total)
        if len(todo) == 1:
            a, b = todo[0]
            todo = [[a + p, a + q] for p, q in seg_plan.plan(b - a + 1, concurrency)]
        board = seg_plan.Board(todo)
    else:
        board = seg_plan.Board([[0, total - 1 if total else None]])
    # every ranged request carries the validator, so a file that
    # changes between two ranges gives a 200 (one stream from zero), never a splice
    validator = validator_of(info) if ranges_ok else ""
    host = (urlsplit(info.url).hostname or "")
    errors: list = []
    restart = threading.Event()

    def step():
        # a real failure or a restart stops every range at once, so Failed
        # shows when it happens, never later at a Pause; _Paused leads to
        # the `return` at the top of run's loop
        if errors or restart.is_set():
            raise _Paused()
        if paused is not None and ranges_ok and paused():
            raise _Paused()
        if cancel is not None:
            cancel()

    def arrived() -> int:
        return sum(b - a + 1 for a, b in board.done_ranges())

    def run(seg):
        tries = mark = 0

        def spent() -> bool:
            """One more failed try; True when the range gives up: TRIES in a
            row and, with ranges, no byte arrived on any worker meanwhile
            (one connection in trouble while the site still sends is no
            failure of the job; once nothing arrives it gives up as before)."""
            nonlocal tries, mark
            tries += 1
            if tries == 1:
                mark = arrived()
            if tries < seg_plan.TRIES:
                return False
            if ranges_ok and arrived() > mark:
                tries, mark = 1, arrived()
                return False
            return True

        while seg.left > 0 or (seg.end is None and not getattr(seg, "finished", False)):
            if errors or restart.is_set():
                return
            try:
                if cancel is not None:
                    cancel()        # a paused worker waits here, holding nothing
                before = seg.pos
                with (limit.slot(host, cancel=cancel) if limit is not None else nullcontext()):
                    fetch(info.url, headers_for, part_path, seg, board, total=total,
                          validator=validator, cancel=step, on_bytes=on_bytes,
                          single=not ranges_ok, first_scheme=info.first_scheme, **kw)
                if seg.end is None:
                    seg.finished = True
                if seg.end is not None and seg.left > 0 and seg.pos == before:
                    # an empty answer is a failed try, with a pause
                    raise ProbeError("The site sent no data for this file. Try again later.")
                tries = 0
            except _Paused:
                continue
            except RangesIgnored:
                restart.set()
                return
            except Busy as e:
                if spent():
                    errors.append(ProbeError("The site stayed busy. Try again later."))
                    return
                _wait(e.wait if e.wait is not None else BACKOFF[min(tries, 4) - 1])
            except LinkExpired as e:
                errors.append(e)
                return
            except ProbeError as e:
                if spent():
                    errors.append(e)
                    return
                if not ranges_ok:      # one stream cannot resume: from zero again
                    with board.lock:
                        seg.pos = seg.start - 1
                    if on_reset is not None:
                        on_reset()
                _wait(BACKOFF[min(tries, 4) - 1])
            except BaseException as e:     # cancelled (or anything else): stop all
                errors.append(e)
                return

    def _wait(seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if errors or restart.is_set():
                return              # a Retry-After wait ends on a failure too
            if cancel is not None:
                cancel()
            sleep(min(0.2, max(0.0, end - time.monotonic())))

    def worker(seg):
        while seg is not None:
            run(seg)
            if errors or restart.is_set() or not ranges_ok:
                return
            seg = board.steal()

    with board.lock:
        first = list(board.segments)
    workers = [threading.Thread(target=worker, args=(s,), daemon=True, name="file-range")
               for s in first]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    kept = seg_plan.merge((done or []) + board.done_ranges()) if ranges_ok else []
    if on_disk is not None:
        on_disk[:] = kept
    if errors:
        raise errors[0]
    if restart.is_set():
        # ranges ignored or the file changed: one stream from zero
        if _restarted:
            raise ProbeError("The site cannot send this file in parts and the "
                             "download broke off. Try again.")
        if on_reset is not None:
            on_reset()
        if on_disk is not None:
            on_disk[:] = []         # the first pass's ranges are void
        info = FileInfo(**{**info.__dict__, "ranges": False})
        return download(info, headers_for, part_path, concurrency=1, done=None,
                        cancel=cancel, on_bytes=on_bytes, on_reset=on_reset, limit=limit,
                        sleep=sleep, get=get, _restarted=True, on_disk=on_disk,
                        paused=paused)
    return kept if ranges_ok else board.done_ranges()
