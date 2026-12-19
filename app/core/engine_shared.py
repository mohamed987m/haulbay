"""The engine's constants, exceptions and helpers shared by its parts
(core/engine.py and its mixins). Nothing here logs or stores credentials."""

from __future__ import annotations

from ..hls import playlist, segments
from ..hls.fetch import ExpiredError


RETRY_STATUS = segments.RETRY_STATUS


MAX_ATTEMPTS = 5

DISK_MARGIN = 64 * 1024 * 1024      # kept free beyond the file itself


def space_short(need: int, free: int) -> str | None:
    """None when `need` bytes and the margin fit in `free`; else the
    "Free up about X GB" part of the message (cleanup: one rule for both saves)."""
    if need + DISK_MARGIN <= free:
        return None
    return f"Free up about {(need + DISK_MARGIN - free) / 1e9 + 0.1:.1f} GB"


LINK_WAITING_MESSAGE = "Link expired - waiting for the browser"


def is_link_expired(exc: BaseException) -> bool:
    """Whether a failure means the saved link/session is no longer usable:
    decided by the error TYPE raised at the source (hls.fetch.ExpiredError),
    never by the message text."""
    return isinstance(exc, ExpiredError)


class SectionError(Exception):
    """A network-level failure while pulling stream data."""


class DiskSpaceError(Exception):
    pass


# a full disk, said plainly ("disk space": never retried)
NO_SPACE = ("There is not enough disk space for this download. Free some disk space, "
            "then click Continue.")


class BadMediaError(playlist.HlsError):
    """The finished file is unusable (no playable video): its parts are bad."""


class AudioMissingError(Exception):
    """The stream offered audio but the finished file has none."""


class JobCancelled(Exception):
    pass


