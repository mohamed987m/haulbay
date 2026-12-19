"""Atomic file writes for the store: a temp file in the same folder, fsync,
rename over the target, fsync the folder. A crash leaves either the old file
or the new one, never a half-written one."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from ..platform import private

TEMP_PREFIX = ".tmp-"


def write_atomic(path, data: bytes, mode: int = 0o600) -> None:
    """Write `data` to `path` atomically with `mode`. Raises OSError; the
    temp file is removed when the write fails."""
    path = Path(path)
    fd, tmp = tempfile.mkstemp(prefix=f"{TEMP_PREFIX}{path.name}-", dir=path.parent)
    try:
        private.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    try:
        dfd = os.open(path.parent, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(dfd)
    except OSError:
        pass
    finally:
        os.close(dfd)


def stale_temp_files(folder) -> list[Path]:
    """Temp files a crashed write left in `folder` (for a startup sweep)."""
    try:
        return [p for p in Path(folder).iterdir()
                if p.name.startswith(TEMP_PREFIX) and p.is_file()]
    except OSError:
        return []
