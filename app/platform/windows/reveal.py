"""Windows side of app/platform/reveal.py: Explorer opens
the folder with the file selected (`explorer /select,<path>`). NOT VERIFIED
on Windows yet. Explorer's exit code says nothing, so there is no fallback.
Explorer reads `/select,` only outside quotes (a whole quoted
`"/select,<path>"` opened its default folder), so show_in_folder hands it a
ready command line with the path alone quoted (Windows passes a string on as
it is). `open_folder`: Explorer opens the folder itself. `open_file`: the
shell opens the file with its default app (ShellExecute, as Qt did)."""

from __future__ import annotations

import os
import subprocess
import threading

from .. import spawn


def _explorer(cmd: str | list[str], name: str) -> threading.Thread:
    def run():
        try:
            subprocess.Popen(cmd, **spawn.popen_kwargs())
        except OSError:
            pass

    thread = threading.Thread(target=run, daemon=True, name=name)
    thread.start()
    return thread


def open_file(path: str) -> threading.Thread:
    def run():
        try:
            os.startfile(os.path.normpath(path))
        except OSError:
            pass

    thread = threading.Thread(target=run, daemon=True, name="open-file")
    thread.start()
    return thread


def open_page(url: str) -> threading.Thread | None:
    """The default browser (ShellExecute); None for anything but https."""
    from ..reveal import web_page     # here, not at import: reveal loads this module

    if not web_page(url):
        return None

    def run():
        try:
            os.startfile(url)
        except OSError:
            pass

    thread = threading.Thread(target=run, daemon=True, name="open-page")
    thread.start()
    return thread


def show_in_folder(path: str) -> threading.Thread:
    return _explorer(f'explorer /select,"{os.path.normpath(path)}"', "show-in-folder")


def open_folder(folder: str) -> threading.Thread:
    return _explorer(["explorer", os.path.normpath(folder)], "open-folder")
