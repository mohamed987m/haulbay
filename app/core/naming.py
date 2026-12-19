"""File names: cleaning, defaults and collision handling (FR-006)."""

from __future__ import annotations

import os
import re

from ..util import format_hms, windows_safe

# the characters Windows forbids in a name, used on every system
_ILLEGAL = re.compile(r'[<>|?*\x00-\x1f/\\:"]')
# the whole path, below Windows' MAX_PATH of 260
PATH_LIMIT = 250


def sanitize_filename(name: str, fallback: str = "video") -> str:
    """Safe characters only (the Windows rules, T12), trimmed, length-capped
    (FR-006)."""
    name = _ILLEGAL.sub(" ", name)
    name = "".join(ch for ch in name if ch.isprintable())
    name = re.sub(r"\s+", " ", name).strip(" .")
    while len(name.encode("utf-8")) > 120:
        name = name[:-1]
    return windows_safe(name) or fallback



def safe_basename(name: str, fallback: str = "video") -> str:
    """A typed file name with no path parts and nothing Windows forbids:
    those characters become spaces, leading dots go, 120 UTF-8 bytes
    at most. Unlike sanitize_filename, other characters stay as typed."""
    name = _ILLEGAL.sub(" ", name or "")
    name = re.sub(r" {2,}", " ", name).strip().lstrip(". ").strip()
    while len(name.encode("utf-8")) > 120:
        name = name[:-1]
    return windows_safe(name.strip()) or fallback


def default_filename(title: str, start: float | None, end: float | None) -> str:
    """FR-006: '<title> [<start>-<end>]' for ranges, '<title>' for full.

    The times use dots, "[00.05.00-00.10.00]": Windows forbids colons in a
    name and the user chose dots.
    """
    base = sanitize_filename(title or "video")
    if start is None and end is None:
        return base
    if start is None and end is not None:
        return f"{base} [00.00.00-{_hms(end)}]"
    return f"{base} [{_hms(start)}-{_hms(end)}]"


def _hms(seconds) -> str:
    return format_hms(seconds).replace(":", ".")


def ensure_unique_path(path: str) -> str:
    """Append ' (1)', ' (2)' ... before the extension on collision (FR-006).
    The returned name is claimed (an empty file is created), so a second job
    finishing at the same time can never pick it too."""
    root, ext = os.path.splitext(path)
    room = PATH_LIMIT - len(ext) - len(" (999)")      # with a collision suffix
    folder, stem = os.path.split(root)
    keep = room - len(folder) - 1
    if len(root) > room and keep >= 1:     # a folder alone too long: nothing to shorten
        root = os.path.join(folder, stem.lstrip(".")[:keep].rstrip(". ") or "video")
        path = root + ext
    candidate, i = path, 0
    while True:
        try:
            open(candidate, "xb").close()      # an empty file: no text, no encoding
            return candidate
        except FileExistsError:
            i += 1
            candidate = f"{root} ({i}){ext}"
