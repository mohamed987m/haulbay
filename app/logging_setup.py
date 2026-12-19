"""File logging for Haulbay.

Warnings, errors and the diagnosis lines of logger "app.diag" (everything
with the Settings switch "Keep detailed logs for troubleshooting") go to <state_dir>/logs/haulbay.log through a rotating handler,
so a long session cannot fill the disk. Every message passes through a filter
that reduces URLs to scheme + host + the last stable path segments and masks
IP addresses, so a signature, an expiry or the user's own address never
reaches the file (FR-009).
"""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import LOG_FILE_NAME
from .platform import paths
from .privacy.logfilter import ScrubFilter, console_handler

LOGGER_NAME = "haulbay"


def reset_file_logging() -> None:
    """Detach the file handler (test helper / reconfiguration)."""
    root = logging.getLogger()
    for handler in list(root.handlers):
        if isinstance(handler, RotatingFileHandler):
            root.removeHandler(handler)
            try:
                handler.close()
            except Exception:
                pass


def setup_file_logging(state_dir, max_bytes: int = 1_000_000,
                       backup_count: int = 3, console: bool = False) -> Path:
    """Attach the rotating file handler; returns the log path. The new
    handler keeps every level until apply_diagnostics sets it (start_logging
    does so at once)."""
    path = Path(state_dir) / LOG_FILE_NAME
    # a first run has no state folder yet; the log must still be written
    paths.ensure_private_dir(path.parent)
    reset_file_logging()
    handler = RotatingFileHandler(str(path), maxBytes=max_bytes,
                                  backupCount=backup_count, encoding="utf-8")
    handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler.addFilter(ScrubFilter())

    root = logging.getLogger()
    # never attach twice
    for existing in list(root.handlers):
        if isinstance(existing, RotatingFileHandler) and \
                getattr(existing, "baseFilename", None) == str(path):
            root.removeHandler(existing)
    root.addHandler(handler)

    log = logging.getLogger(LOGGER_NAME)
    log.setLevel(logging.INFO)
    log.propagate = True
    if console:
        root.addHandler(console_handler())
    return path


LOGS_DIR_NAME = "logs"
# one rotation for both modes, so switching never strands rotated files:
# at most 10 MB x 5 files = 50 MB
LOG_MAX_BYTES = 10_000_000
LOG_BACKUPS = 4


def logs_dir(state_dir=None) -> Path:
    return Path(state_dir if state_dir is not None else paths.state_dir()) / LOGS_DIR_NAME


def start_logging(state_dir, diagnostics: bool) -> Path:
    """The app's start (never --doctor): the old log and size records move
    into the logs folder (renamed, never deleted), then the file log starts
    quiet and the setting raises it."""
    state, logs = Path(state_dir), logs_dir(state_dir)
    try:
        paths.ensure_private_dir(logs)
    except OSError:
        logs = state                    # the log still starts, in the old place
    moved_not = []
    for old in [*state.glob(LOG_FILE_NAME + "*"), state / "sizes"]:
        if logs != state and old.exists() and not (logs / old.name).exists():
            try:
                old.rename(logs / old.name)
            except OSError:             # another drive, a second launch: kept as is
                moved_not.append(old.name)
    path = setup_file_logging(logs, LOG_MAX_BYTES, LOG_BACKUPS)
    if moved_not:
        logging.getLogger(LOGGER_NAME).warning(
            "%s could not be moved into the logs folder; kept where it was",
            ", ".join(moved_not))
    apply_diagnostics(diagnostics)
    return path


DIAG_LOGGER = "app.diag"


class _Quiet(logging.Filter):
    """Detailed logs off: warnings and errors, and the diagnosis lines
    (numbers and fixed words only)."""

    def filter(self, record) -> bool:
        return record.levelno >= logging.WARNING or record.name == DIAG_LOGGER


_QUIET = _Quiet()


def apply_diagnostics(on: bool) -> None:
    """Settings "Keep detailed logs": on, Haulbay's own lines at every level
    and the size records; off, warnings and errors, and the diagnosis lines
    (always, D1). The root logger is
    never raised: other libraries' debug lines stay out."""
    from .core import size_record

    for handler in list(logging.getLogger().handlers):
        if isinstance(handler, RotatingFileHandler):
            handler.setLevel(logging.DEBUG if on else logging.INFO)
            (handler.removeFilter if on else handler.addFilter)(_QUIET)
    logging.getLogger(DIAG_LOGGER).setLevel(logging.INFO)     # whatever the root says
    # off: Haulbay's lines follow the root level again (INFO, DEBUG with --verbose)
    logging.getLogger(LOGGER_NAME).setLevel(logging.DEBUG if on else logging.NOTSET)
    size_record.ENABLED = bool(on)


def log_path(state_dir=None) -> Path:
    """The log the app writes (the logs folder); before the first start of
    this version, the old place (read-only callers such as --doctor)."""
    if state_dir is None:
        state_dir = paths.state_dir()
    new = logs_dir(state_dir) / LOG_FILE_NAME
    old = Path(state_dir) / LOG_FILE_NAME
    return new if new.exists() or not old.exists() else old


def tail_log(lines: int = 20, path: Path | None = None) -> str:
    """The last N lines of the log, plain text (for --doctor)."""
    p = path or log_path()
    try:
        with open(p, encoding="utf-8", errors="replace") as f:
            content = f.read().splitlines()
    except OSError:
        return ""
    return "\n".join(content[-lines:])
