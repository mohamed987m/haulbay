"""What happens when a queue finishes:
pure. A queue finishes only when it ran out of work by
itself, never after a stop (the queue book decides that). Notify me
is one summary bubble; Quit Haulbay and Shut down the computer wait
until no other download runs, then count down (the window does that);
afterwards the queue's choice is Notify me again. Without a window
nothing quits or shuts down.
"""

from __future__ import annotations

from dataclasses import replace

NOTIFY, QUIT, SHUTDOWN = "notify", "quit", "shutdown"
_DOING = {QUIT: "close", SHUTDOWN: "shut down the computer"}


def summary(name: str, saved: int, failed: int) -> str:
    parts = [f"{saved} saved"] if saved else []
    if failed:
        parts.append(f"{failed} failed")
    return f"{name} finished" + (": " + ", ".join(parts) if parts else "") + "."


def action(choice: str, headless: bool) -> str:
    if headless or choice not in _DOING:
        return NOTIFY
    return choice


def must_wait(choice: str, running: int) -> bool:
    return choice in _DOING and running > 0


def waiting_note(name: str, choice: str) -> str:
    what = "Haulbay will close" if choice == QUIT else "Haulbay will shut down the computer"
    return f"{name} finished; {what} when the other downloads are done."


def reset(queue):
    """The queue after its action ran (or its countdown was cancelled)."""
    return replace(queue, after=NOTIFY)
