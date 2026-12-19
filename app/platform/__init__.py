"""Platform-specific code: every place that differs between Linux and Windows.
`SYSTEM` is the one platform test;
nothing outside this package reads `sys.platform` (tests/test_platform_seams.py).
Each seam module keeps the Linux code and, on Windows, takes the functions
of `app/platform/windows/<module>.py` instead.

This
package never imports its modules at import time, so there is no cycle.
Inside app use relative imports (`from .platform import paths`); the stdlib
`platform` module is not shadowed for absolute imports.
"""

from __future__ import annotations

import sys

SYSTEM = sys.platform


def windows_overrides(namespace: dict, module: str, names) -> None:
    """On Windows, the seam module whose globals are `namespace` takes
    `names` from `app/platform/windows/<module>.py`; on any
    other system nothing changes. Called once at the end of a seam module."""
    if SYSTEM != "win32":
        return
    import importlib

    impl = importlib.import_module(f"{__name__}.windows.{module}")
    namespace.update({name: getattr(impl, name) for name in names})
