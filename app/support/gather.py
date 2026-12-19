"""What a report is built from, read on this
computer only. Nothing here sends anything or writes anything; the window
runs it off the UI thread because the self-check starts ffmpeg."""

from __future__ import annotations

import platform
import re

from app import __version__, doctor, logging_setup
from app.core import size_record
from app.platform import SYSTEM
from app.platform.spawn import frozen

from .report import MAX_LOG_LINES


def _os_name() -> str:
    try:
        return platform.freedesktop_os_release().get("PRETTY_NAME") or platform.platform(terse=True)
    except (OSError, AttributeError):
        return platform.platform(terse=True)


def gather(settings) -> dict:
    """The raw parts for report.build_report: log tail, self-check text,
    versions and the size summary. build_report cleans all of them."""
    checks = doctor.run_checks(settings)
    ffmpeg = next((c for c in checks if c.name == "ffmpeg"), None)
    found = re.search(r"ffmpeg version (\S+)", ffmpeg.detail) if ffmpeg and ffmpeg.ok else None
    try:
        import PySide6
        pyside = PySide6.__version__
    except ImportError:
        pyside = "none"
    recent = size_record.load_recent(20)
    return {
        "log_text": logging_setup.tail_log(MAX_LOG_LINES),
        "checks": doctor.format_report(checks),
        "versions": {
            "app": __version__,
            "platform": ("windows" if SYSTEM == "win32" else
                         "linux" if SYSTEM.startswith("linux") else "other"),
            "frozen": frozen(),
            "os": _os_name(),
            "python": platform.python_version(),
            "pyside6": pyside,
            "ffmpeg": found.group(1) if found else "",
        },
        "size_records": size_record.report(recent, size_record.count()) if recent else "",
    }
