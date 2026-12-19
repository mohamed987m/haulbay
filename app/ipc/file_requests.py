"""The extension's `file.request`, after the protocol
check. Only what the window needs is kept (the message is untrusted); at
most MAX_PENDING wait for the user's answer at a time; the window releases
each one when the user has answered."""

from __future__ import annotations

import threading
from dataclasses import dataclass, field

from . import protocol

MAX_PENDING = 16
_SETTLE_LOCK = threading.Lock()


@dataclass
class FileOffer:
    url: str
    page: str = ""
    referrer: str = ""
    name: str = ""
    mime: str = ""
    title: str = ""              # the tab's title, names a token file
    total: int = 0
    etag: str = ""
    piece_size: int = 0          # >0 when the site hands the file out in pieces
    headers: dict = field(default_factory=dict)
    user_agent: str = ""
    release: object = None       # call once the user answered
    # a browser download handed over; `settle(taken)` tells
    # Firefox once whether to drop its paused copy or resume it
    answer: object = None

    def done(self) -> None:
        if callable(self.release):
            self.release()
            self.release = None

    @property
    def takeover(self) -> bool:
        return callable(self.answer)

    def settle(self, taken: bool) -> None:
        """Once: True = the app holds the file (Firefox drops its copy),
        False = Firefox keeps it. A no-op for a right-click or popup offer."""
        with _SETTLE_LOCK:     # the window and a job may race
            answer, self.answer = self.answer, None
        if callable(answer):
            answer(bool(taken))


class FileRequests:
    def __init__(self, max_pending: int = MAX_PENDING):
        self._lock = threading.Lock()
        self._pending = 0
        self._max = max_pending

    @property
    def pending(self) -> int:
        with self._lock:
            return self._pending

    def _release(self) -> None:
        with self._lock:
            self._pending = max(0, self._pending - 1)

    def offer(self, msg: dict, signals, answer=None) -> bool:
        """True when the window was asked; False when nobody can answer or
        too many already wait."""
        signal = getattr(signals, "file_requested", None)
        if signal is None:
            return False
        cap = msg.get("capture") or {}
        total = msg.get("totalBytes")
        try:     # everything parsed before a slot is taken
            total = max(0, int(total)) if total not in (None, "") else 0
            headers = {str(k): str(v) for k, v in dict(cap.get("headers") or {}).items()}
        except (TypeError, ValueError, AttributeError):
            return False
        with self._lock:
            if self._pending >= self._max:
                return False
            self._pending += 1
        offer = FileOffer(
            url=msg["url"], page=str(msg.get("page") or "")[:8192],
            referrer=str(msg.get("referrer") or "")[:8192],
            name=str(msg.get("suggestedName") or "")[:protocol.MAX_TEXT],
            mime=str(msg.get("mime") or "")[:protocol.MAX_TEXT],
            title=str(msg.get("title") or "")[:protocol.MAX_TEXT],
            total=total,
            etag=str(msg.get("etag") or "")[:protocol.MAX_TEXT],
            piece_size=int(msg.get("pieceSize") or 0),     # bounded by protocol.check
            headers=headers,
            user_agent=str(cap.get("userAgent") or "")[:protocol.MAX_TEXT],
            release=self._release, answer=answer)
        try:
            signal.emit(offer)
        except Exception:
            offer.done()
            return False
        return True
