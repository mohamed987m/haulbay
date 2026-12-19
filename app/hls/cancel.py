"""One cancel signal for a job's whole transport: playlist and key fetches,
every segment (checked between the chunks of a segment and before every
retry), the back-off sleep and the ffmpeg merge (media.tools.run polls
`is_set`)."""

from __future__ import annotations

import threading


class Cancelled(Exception):
    """The job was cancelled while this step ran (not a failure)."""


class CancelToken:
    def __init__(self, event: threading.Event | None = None):
        self._event = event if event is not None else threading.Event()

    def cancel(self) -> None:
        self._event.set()

    def is_cancelled(self) -> bool:
        return self._event.is_set()

    # media.tools.run polls a threading.Event-like `is_set()`
    is_set = is_cancelled

    def check(self) -> None:
        """Raise Cancelled when the job was cancelled."""
        if self._event.is_set():
            raise Cancelled()

    def sleep(self, seconds: float) -> bool:
        """Wait up to `seconds`; True (at once) when cancelled meanwhile."""
        return self._event.wait(max(0.0, seconds))
