"""Pure formatting helpers of the jobs table: state order and labels,
sorting and time text. No Qt here. (The colours and their contrast maths
are in app/ui/theme.py.)"""

from __future__ import annotations

import re
import time as _time

from ..core import states


STATE_ORDER = {
    "downloading": 0, "preparing": 1, "merging": 2, "queued": 3,
    "paused": 4, "needs_link": 5, "failed": 6, "cancelled": 7, "cancelling": 8,
    "done": 9,
}


def state_label(state: str) -> str:
    """A stored state as the user reads it ("needs_link" -> "needs link")."""
    return states.normalise(state).replace("_", " ")


def quality_height(label: str) -> int:
    """Sort quality labels by their real height, never by their text."""
    text = str(label or "").lower()
    m = re.search(r"(\d{3,4})p\b", text)
    if m:
        return int(m.group(1))
    m = re.search(r"x(\d{3,4})\b", text)
    if m:
        return int(m.group(1))
    m = re.search(r"(\d{3,4})", text)
    return int(m.group(1)) if m else 0


def format_last_attempt(ts) -> str:
    if not ts:
        return ""
    return _time.strftime("%b %d %H:%M", _time.localtime(float(ts)))


def last_attempt_tooltip(ts) -> str:
    if not ts:
        return ""
    return _time.strftime("%Y-%m-%d %H:%M:%S", _time.localtime(float(ts)))


def display_text(text) -> str:
    """Never show a signed URL or an address in the UI (FR-009)."""
    from ..privacy.scrub import scrub_message

    return scrub_message(text or "")
