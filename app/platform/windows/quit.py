"""Quit on Windows. Platform-specific (Windows): no
SIGTERM; logging off or shutting down asks Qt, which runs the one Quit.
The state is already saved at each change."""

from __future__ import annotations


def install(qapp, quit_fn) -> None:
    """Run `quit_fn` once when the session ends or the app quits."""
    done = []

    def once(*_args):
        if not done:
            done.append(True)
            quit_fn()

    qapp.commitDataRequest.connect(once)
    qapp.aboutToQuit.connect(once)
