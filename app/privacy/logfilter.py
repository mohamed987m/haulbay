"""The log filter that makes every message safe (FR-009).

Standard library and app.privacy only.
"""

from __future__ import annotations

import logging
from pathlib import Path

from .scrub import scrub_message


def _hide_home(text: str) -> str:
    """The user's home folder (it holds their account name) reads "~" in a
    log, which the user may attach to a problem report."""
    home = str(Path.home()).rstrip("/\\")
    return text.replace(home, "~") if len(home) > 1 and text else text


class ScrubFilter(logging.Filter):
    """Makes any log message safe: URLs reduced, addresses masked."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:
            return True
        scrubbed = _hide_home(scrub_message(message))
        if scrubbed != message:
            record.msg = scrubbed
            record.args = ()
        # the traceback is formatted after the filter runs; the standard
        # Formatter reuses exc_text when set, so scrub it here
        if record.exc_info:
            record.exc_text = _hide_home(scrub_message(
                logging.Formatter().formatException(record.exc_info)))
        if record.stack_info:
            record.stack_info = _hide_home(scrub_message(record.stack_info))
        return True


def console_handler(stream=None) -> logging.Handler:
    """The stderr handler, WITH ScrubFilter: warnings carrying signed URLs
    must not reach a real terminal raw either."""
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
    handler.addFilter(ScrubFilter())
    return handler
