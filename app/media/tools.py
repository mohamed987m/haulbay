"""Media tool discovery + running. A system ffmpeg/ffprobe is preferred; the
portable imageio-ffmpeg build is used as a fallback so the app still works on
systems without ffmpeg packaged (FR-012).

Set HAULBAY_FFMPEG / HAULBAY_FFPROBE to point at specific
binaries (bundled or unusual install locations)."""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from contextlib import contextmanager

from ..platform import spawn


class MediaCancelled(Exception):
    """ffmpeg was stopped because the job was cancelled (not a failure)."""


class MediaToolsError(Exception):
    """ffmpeg is needed for this operation and is not available."""


def _from_imageio(tool: str) -> str | None:
    try:
        import imageio_ffmpeg

        if tool == "ffprobe":
            getter = getattr(imageio_ffmpeg, "get_ffprobe_exe", None)
            return getter() if getter else None
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def bundled_tool(tool: str) -> str | None:
    """The copy shipped inside Haulbay (imageio-ffmpeg), found or not."""
    return _from_imageio(tool)


def _bundled_first() -> bool:
    """Platform-specific spot:
    an installed Windows build takes its own ffmpeg (the one it was tested
    with) before one on PATH (any age); Linux keeps PATH first (the distro's
    ffmpeg has the hardware encoders)."""
    from ..platform import SYSTEM
    return SYSTEM == "win32" and spawn.frozen()


def find_tool(tool: str) -> str | None:
    override = os.environ.get(f"HAULBAY_{tool.upper()}")
    if override and (os.path.isfile(override) or shutil.which(override)):
        return override
    bundled = _from_imageio(tool) if _bundled_first() else None
    if bundled:
        return bundled
    path = shutil.which(tool)
    if path:
        return path
    return _from_imageio(tool)


def ffmpeg_path() -> str:
    p = find_tool("ffmpeg")
    if not p:
        raise MediaToolsError(
            "ffmpeg is required to finish this download but was not found. "
            "Install it with your package manager (e.g. 'sudo apt install ffmpeg') "
            "or via pip ('pip install imageio-ffmpeg'), then retry."
        )
    return p


def ffmpeg_available() -> bool:
    return find_tool("ffmpeg") is not None


def _timeout_message(timeout: float) -> str:
    minutes = max(1, round(timeout / 60)) if timeout >= 60 else None
    limit = f"{minutes} minute(s)" if minutes else f"{timeout:g} second(s)"
    return (f"ffmpeg took too long while writing the video file (more than "
            f"{limit}) and was stopped. Free some disk space or retry.")


def threads() -> int:
    """Half the cores, at least one."""
    return max(1, (os.cpu_count() or 2) // 2)


_said = threading.local()


@contextmanager
def error_lines():
    """The error lines ffmpeg printed on the runs of this thread that
    succeeded (counted by kind, never logged)."""
    _said.lines = lines = []
    try:
        yield lines
    finally:
        _said.lines = None


def run(args: list[str], timeout: float = 3600.0, cwd: str | None = None,
        cancel=None) -> None:
    """Run ffmpeg. `cancel` (a threading.Event) is polled every 0.2 s: when set,
    ffmpeg is terminated (killed after 3 s), the partial output (the last
    argument) is removed and MediaCancelled is raised.
    The fuse: low priority and a thread cap on every run."""
    capped = args[:-1] + ["-threads", str(threads())] + args[-1:] if args else args
    cmd = spawn.low_priority([ffmpeg_path(), "-hide_banner", "-loglevel", "error"]
                                + capped)
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE, text=True, cwd=cwd,
                                **spawn.popen_kwargs(low=True))
    except FileNotFoundError:
        raise MediaToolsError(
            "ffmpeg was not found. Install it (e.g. 'sudo apt install ffmpeg') or via "
            "'pip install imageio-ffmpeg', then retry."
        )
    # stderr is drained by a thread so a chatty ffmpeg can never block
    errors: list[str] = []
    reader = threading.Thread(target=lambda: errors.append(proc.stderr.read() or ""),
                              daemon=True)
    reader.start()
    deadline = time.monotonic() + timeout
    while True:
        try:
            proc.wait(timeout=0.2)
            break
        except subprocess.TimeoutExpired:
            pass
        if cancel is not None and cancel.is_set():
            _stop(proc)
            _remove_output(args)
            raise MediaCancelled("The merge was cancelled.")
        if time.monotonic() >= deadline:
            _stop(proc)
            _remove_output(args)
            raise MediaToolsError(_timeout_message(timeout))
    reader.join(timeout=2.0)
    if proc.returncode != 0:
        detail = "".join(errors).strip().splitlines()
        tail = detail[-1] if detail else f"exit code {proc.returncode}"
        if "no space left" in tail.lower():     # plain words, no path
            raise MediaToolsError("There is not enough disk space to write the video "
                                  "file. Free some disk space, then click Continue.")
        raise MediaToolsError(f"ffmpeg could not finish the video: {tail}")
    if getattr(_said, "lines", None) is not None:
        _said.lines.extend("".join(errors).splitlines())


def _stop(proc) -> None:
    proc.terminate()
    try:
        proc.wait(timeout=3.0)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def _remove_output(args: list[str]) -> None:
    out = args[-1] if args else ""
    if out and not out.startswith("-"):
        try:
            os.remove(out)
        except OSError:
            pass
