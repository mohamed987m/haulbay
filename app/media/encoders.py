"""Re-encoding only on a graphics chip.

A video is re-encoded (the Exact cut, the last-resort repair) only with an
H.264 encoder of the graphics chip that passed a real 1 s test encode; no
such chip: no encoding at all (the caller keeps the fast copy). `check()`
runs the tests once, in the platform's order, each under a 10 s timeout and
at low priority, and keeps the answer per ffmpeg binary (its path, size and
time: a new ffmpeg is checked again) in memory and in the cache folder.
`known()` only reads that answer: a test or a save never starts a check.
"""

from __future__ import annotations

import glob
import hashlib
import json
import logging
import os
import subprocess
import threading

from ..platform import SYSTEM, paths, spawn
from . import contents

log = logging.getLogger("haulbay")

TIMEOUT = 10.0
# the order to try (platform-specific spot): Linux nvenc,
# vaapi, qsv; Windows nvenc, qsv, amf, mf (the Windows port)
ORDER = {"linux": ("h264_nvenc", "h264_vaapi", "h264_qsv"),
         "win32": ("h264_nvenc", "h264_qsv", "h264_amf", "h264_mf")}
# a fixed quality once made a 300 MB WebM 1.9 GB, so:
# an average T near the source's bitrate, a cap M, a buffer B (filled in by
# output_args). VA-API: no -rc_mode, so ffmpeg
# takes a mode the driver has (an unknown one is an error). nv12 for the chips
# that want it
OUTPUT = {
    "h264_nvenc": ["-c:v", "h264_nvenc", "-rc", "vbr", "-b:v", "{T}", "-maxrate", "{M}",
                   "-bufsize", "{B}", "-preset", "p4", "-pix_fmt", "yuv420p"],
    "h264_vaapi": ["-vf", "format=nv12,hwupload", "-c:v", "h264_vaapi", "-b:v", "{T}",
                   "-maxrate", "{M}", "-bufsize", "{B}", "-profile:v", "high"],
    "h264_qsv": ["-c:v", "h264_qsv", "-b:v", "{T}", "-maxrate", "{M}", "-bufsize", "{B}",
                 "-pix_fmt", "nv12"],
    "h264_amf": ["-c:v", "h264_amf", "-quality", "balanced", "-rc", "vbr_peak",
                 "-b:v", "{T}", "-maxrate", "{M}", "-bufsize", "{B}", "-pix_fmt", "yuv420p"],
    "h264_mf": ["-c:v", "h264_mf", "-b:v", "{T}", "-maxrate", "{M}", "-pix_fmt", "yuv420p"],
}
# H.264 needs more bits than these for the same picture
FACTOR = {"vp9": 1.25, "hevc": 1.25, "av1": 1.5}
MIN_KBPS, MAX_KBPS = 300, 20000
UNKNOWN_KBPS = 8000          # the source's bitrate unreadable; the size check still guards
PROBE_KBPS = 4000            # the 1 s test encode
SETTINGS = "average-cap-1"   # in the cache key: new settings, each chip tested again
NAMES = {"h264_nvenc": "NVIDIA", "h264_vaapi": "Intel or AMD (VA-API)",
         "h264_qsv": "Intel Quick Sync", "h264_amf": "AMD", "h264_mf": "Windows Media"}
CACHE_NAME = "encoders.json"

_lock = threading.Lock()
_known: dict[str, str] = {}         # binary key -> encoder ("" = none passed)


def candidates(order) -> list[str]:
    """Each encoder to test; a VA-API one once per render node (a computer
    with two chips has two, and only one may encode): "h264_vaapi@<node>"."""
    out = []
    for encoder in order:
        if encoder == "h264_vaapi":
            out += [f"{encoder}@{node}" for node in sorted(glob.glob("/dev/dri/renderD*"))]
        else:
            out.append(encoder)
    return out


def encoder_of(choice: str) -> str:
    return choice.split("@", 1)[0]


def global_args(choice: str) -> list[str]:
    """What goes before the inputs (the device of a VA-API or QSV chip)."""
    encoder, _, device = choice.partition("@")
    if encoder == "h264_vaapi":
        return ["-vaapi_device", device] if device else []
    if encoder == "h264_qsv":
        return ["-init_hw_device", "qsv=hw"]
    return []


def output_args(choice: str, kbps: int = PROBE_KBPS) -> list[str]:
    rates = {"{T}": f"{kbps}k", "{M}": f"{kbps * 3 // 2}k", "{B}": f"{kbps * 3}k"}
    return [rates.get(a, a) for a in OUTPUT[encoder_of(choice)]]


def target_kbps(codec: str, source_kbps) -> int:
    """The average for a re-encode into H.264: the source's own bitrate times
    its codec's factor, between the floor and the ceiling."""
    if not source_kbps:
        return UNKNOWN_KBPS
    return int(min(MAX_KBPS, max(MIN_KBPS, source_kbps * FACTOR.get(codec, 1.0))))


def target_for(path: str) -> int:
    found = contents.tracks(path) or []
    video = contents.codecs(found, "v")
    return target_kbps(video[0] if video else "", contents.bitrate_kbps(path))


def probe_command(ffmpeg: str, choice: str) -> list[str]:
    return ([ffmpeg, "-hide_banner", "-loglevel", "error"] + global_args(choice)
            + ["-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30", "-t", "1"]
            + output_args(choice) + ["-f", "null", "-"])


def _key(ffmpeg: str) -> str:
    try:
        st = os.stat(ffmpeg)
        key = f"{os.path.realpath(ffmpeg)}|{st.st_size}|{st.st_mtime_ns}|{SETTINGS}"
    except OSError:
        key = ffmpeg
    return hashlib.sha256(key.encode()).hexdigest()[:32]     # no path in the file


def _cache_path():
    return paths.cache_dir() / CACHE_NAME


def _read_cache() -> dict:
    try:
        data = json.loads(_cache_path().read_text(encoding="utf-8"))
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_cache(data: dict) -> None:
    try:
        path = _cache_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")
    except OSError:
        log.warning("the graphics chip check could not be cached")


def _passes(ffmpeg: str, encoder: str, run) -> bool:
    try:
        done = run(spawn.low_priority(probe_command(ffmpeg, encoder)),
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   timeout=TIMEOUT, **spawn.popen_kwargs(low=True))
    except (OSError, subprocess.SubprocessError):     # missing, or hung: killed
        return False
    return done.returncode == 0


def check(ffmpeg: str, run=subprocess.run) -> str | None:
    """The graphics chip encoder that passes its test with this ffmpeg, or
    None; the answer is kept (memory and the cache folder)."""
    key = _key(ffmpeg)
    with _lock:
        if key in _known:
            return _known[key] or None
    cached = _read_cache()
    found = cached.get(key, "")
    if not found:
        found = next((c for c in candidates(ORDER.get(SYSTEM, ()))
                      if _passes(ffmpeg, c, run)), "")
        if found:       # "none passed" may be a busy moment: checked at each start
            cached[key] = found
            _write_cache(cached)
        log.info("graphics chip check: %s", encoder_of(found) if found else "none passed")
    with _lock:
        _known[key] = found
    return found or None


def describe(choice) -> str:
    """Plain words for Settings."""
    if choice is False:
        return "Graphics chip for the exact cut: still checking."
    if not choice:
        return ("No graphics chip that can encode video was found, so the exact cut "
                "saves with the fast cut (no re-encoding).")
    return f"Graphics chip for the exact cut: {NAMES.get(encoder_of(choice), choice)}."


def forget() -> None:
    """Drop the answers kept in memory (as a new start does; the cache
    folder keeps its own)."""
    with _lock:
        _known.clear()


def known(ffmpeg: str | None) -> str | None | bool:
    """What the check found for this ffmpeg: an encoder, None (none passed)
    or False (not checked yet). Never starts a check."""
    if not ffmpeg:
        return None
    with _lock:
        found = _known.get(_key(ffmpeg))
    return False if found is None else (found or None)
