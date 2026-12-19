"""Retries of failed downloads.
A failed download is continued with its kept parts
and its saved link - never re-detected, never a page opened.

Retry in place: it keeps its queue slot and tries again 10 s
after each failure (counted from the failure). After `limit` failed
retries it moves to the end of its queue with a fresh count; failing its
tries while at the end gives up (it stays in its queue as failed, done for
the queue). What a second try cannot fix is not retried: refusals by design
(copy-protected, live, not supported), a full disk, no saved link. The
count lives in memory only (a restart retries nothing by itself, A5) and
resets after a success or the user's own Continue. `Retries` is plain
state; the queue book's worker thread is its only user.
"""

from __future__ import annotations

WAIT = 10.0
# lower-case pieces of the plain sentences of failures a retry cannot fix
NOT_RETRIED = ("copy-protected", "live stream", "is live", "not supported",
               "disk space", "no saved link", "no usable headers",
               "protected or unsupported", "no video segments",
               "expired", "session ended",     # a fresh link needs the browser
               "only once",                    # a one-time link is spent
               "no space left")                # a full disk


def retryable(error: str) -> bool:
    text = (error or "").lower()
    return bool(text) and not any(piece in text for piece in NOT_RETRIED)


RETRY_EXPIRED = ("The saved link has expired, so it was not tried again. Open the video "
                 "page and press play, then click Continue.")


def after_failure(tries: int, limit: int, error: str, at_end: bool) -> str | None:
    """The pure table. `tries`: retries already done; `at_end`: the
    download was moved to the end before, or nothing else waits in its
    queue (outside a queue: always). "retry" (in place, after WAIT),
    "to_end", "give_up" or None (not retried at all)."""
    if limit <= 0 or not retryable(error):
        return None
    if tries < limit:
        return "retry"
    return "give_up" if at_end else "to_end"


def gave_up(tries: int, error: str) -> str:
    return f"Gave up after {tries} {'retry' if tries == 1 else 'retries'}: {error}"


class Retries:
    def __init__(self):
        self._tries: dict[int, int] = {}
        self._due: dict[int, float] = {}
        self._ours: set[int] = set()        # continued by a retry, not by the user

    def failed(self, job_id, error: str, limit: int, now: float,
               at_end: bool = True) -> str | None:
        """A download failed: `after_failure`'s verdict. "retry" makes one
        due WAIT s from now; any other verdict clears the count."""
        self._ours.discard(job_id)
        verdict = after_failure(self._tries.get(job_id, 0), limit, error, at_end)
        if verdict == "retry":
            self._due[job_id] = now + WAIT
        else:
            self.reset(job_id)
        return verdict

    def take_due(self, now: float) -> list[int]:
        """The downloads whose wait is over; each counts as one try."""
        ids = sorted(j for j, at in self._due.items() if at <= now)
        for j in ids:
            del self._due[j]
            self._tries[j] = self._tries.get(j, 0) + 1
            self._ours.add(j)
        return ids

    def put_back(self, job_id, now: float) -> None:
        """A due retry that cannot run yet (its queue is stopped, or its old
        run is still stopping)."""
        self._tries[job_id] = max(0, self._tries.get(job_id, 0) - 1)
        self._ours.discard(job_id)
        self._due[job_id] = now

    def ours(self, job_id) -> bool:
        return job_id in self._ours

    def any_pending(self) -> bool:
        """Any thread (the schedule tick): is a retry waiting at all?"""
        return bool(self._due)

    def pending(self, job_id) -> bool:
        return job_id in self._due

    def tries(self, job_id) -> int:
        return self._tries.get(job_id, 0)

    def reset(self, job_id) -> None:
        self._tries.pop(job_id, None)
        self._due.pop(job_id, None)
        self._ours.discard(job_id)
