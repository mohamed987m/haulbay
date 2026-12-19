"""The per-host connection cap shared by every download:
at most 8 connections to one host across all jobs, video
segments and size measuring included.

`cancel` is a zero-argument callable that raises when the caller was
cancelled (a `CancelToken.check`); a waiter calls it every 0.25 s, outside
the lock. A `first` waiter (size measuring: the user is watching the
quality list) is served before ordinary waiters of the same host only
while first-served holders have fewer than half the slots; beyond that
everyone competes equally, so a stream of size requests never starves
the downloads."""

from __future__ import annotations

import threading
from contextlib import contextmanager

PER_HOST = 8
POLL = 0.25


class HostLimit:
    def __init__(self, per_host: int = PER_HOST):
        self._per_host = per_host
        self._first_cap = max(1, per_host // 2)
        self._cond = threading.Condition()
        self._held: dict[str, int] = {}
        self._held_first: dict[str, int] = {}
        self._first: dict[str, int] = {}   # first-served waiters per host

    def _free_for(self, key: str, first: bool) -> bool:
        if self._held.get(key, 0) >= self._per_host:
            return False
        if first:
            return True
        # ordinary waiters stand back only while size requests wait AND hold
        # fewer than the cap; beyond it everyone competes equally
        return (not self._first.get(key, 0)
                or self._held_first.get(key, 0) >= self._first_cap)

    @staticmethod
    def _add(table: dict, key: str, n: int) -> None:
        left = table.get(key, 0) + n
        if left:
            table[key] = left
        else:
            table.pop(key, None)

    @contextmanager
    def slot(self, host: str, cancel=None, first: bool = False):
        key = (host or "").lower()
        if first:
            with self._cond:
                self._add(self._first, key, 1)
        try:
            while True:
                with self._cond:
                    if self._free_for(key, first):
                        self._add(self._held, key, 1)
                        if first:
                            self._add(self._held_first, key, 1)
                        break
                    self._cond.wait(POLL)
                if cancel is not None:
                    cancel()   # outside the lock: a file job's check waits while paused
        finally:
            if first:
                with self._cond:
                    self._add(self._first, key, -1)
                    self._cond.notify_all()
        try:
            yield
        finally:
            with self._cond:
                self._add(self._held, key, -1)
                if first:
                    self._add(self._held_first, key, -1)
                self._cond.notify_all()


SHARED = HostLimit()
