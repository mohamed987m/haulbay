"""What is actually in a finished media file: the stream layout and how loud
the audio is. Never raises: a missing tool or an unreadable file returns
"nothing known"."""

from __future__ import annotations

import os
import re
import subprocess

from ..platform import spawn
from .tools import find_tool


# ---------------------------------------------------------------------------
# What is actually IN a finished file: the stream layout and
# how loud the audio is. Never raises: a missing tool or an unreadable file
# returns "nothing known" and the job carries on.
# ---------------------------------------------------------------------------

def _probe(path: str, args: list[str], timeout: float = 180) -> str:
    exe = find_tool("ffprobe")
    if not exe:
        return ""
    try:
        proc = subprocess.run([exe, "-v", "error", *args, path],
                              capture_output=True, text=True, timeout=timeout,
                              **spawn.popen_kwargs(low=True))
    except (OSError, subprocess.SubprocessError):
        return ""
    return (proc.stdout or "").strip()


def _to_float(text: str) -> float | None:
    text = (text or "").strip()
    if not text or text.upper() == "N/A":
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _ffmpeg_dump(path: str) -> str:
    """Fallback description of the file when ffprobe is not available."""
    exe = find_tool("ffmpeg")
    if not exe:
        return ""
    try:
        proc = subprocess.run([exe, "-hide_banner", "-i", path],
                              capture_output=True, text=True, timeout=180,
                              **spawn.popen_kwargs(low=True))
    except (OSError, subprocess.SubprocessError):
        return ""
    return proc.stderr or ""


# the codecs of each track, read with ffmpeg
# itself (the installed app ships no ffprobe). What MP4 players handle, the
# the list of MP4 player codecs: an MP4 holding anything else is never kept.
VIDEO_OK = ("h264", "hevc", "av1")
AUDIO_OK = ("aac", "mp3")
_STREAM = re.compile(r"^\s*Stream #\d+:\d+(\S*): (Video|Audio|Subtitle): ([A-Za-z0-9_]+)")


def parse_tracks(dump: str) -> list[tuple[str, str, str]] | None:
    """(kind "v"/"a"/"s", codec, facts: the track's id and a sound's
    channels) per track of an `ffmpeg -i` dump; a cover picture is no
    track. None: not readable."""
    if "Input #" not in (dump or ""):
        return None
    found = []
    for line in dump.splitlines():
        m = _STREAM.match(line)
        if m and "(attached pic)" not in line:
            layout = re.search(r" Hz, ([^,]+)", line)
            facts = f"{m.group(1)} {layout.group(1) if layout else ''}".strip()
            found.append((m.group(2)[0].lower(), m.group(3), facts))
    return found


def tracks(path: str) -> list[tuple[str, str, str]] | None:
    return parse_tracks(_ffmpeg_dump(path))


def parse_kbps(dump: str, size: int) -> int | None:
    """The whole file's bitrate from an `ffmpeg -i` dump (its Duration line),
    else the size over the duration; None when neither is there."""
    rate = re.search(r"Duration: .*?bitrate: (\d+) kb/s", dump or "")
    if rate:
        return int(rate.group(1))
    d = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", dump or "")
    secs = int(d.group(1)) * 3600 + int(d.group(2)) * 60 + float(d.group(3)) if d else 0
    return round(size * 8 / 1000 / secs) if secs > 0 and size else None


def bitrate_kbps(path: str) -> int | None:
    try:
        size = os.path.getsize(path)
    except OSError:
        size = 0
    return parse_kbps(_ffmpeg_dump(path), size)


def codecs(found, kind: str) -> list[str]:
    return [codec for k, codec, _facts in found if k == kind]


def plays_as_mp4(found) -> bool:
    """Every picture and sound track in a codec MP4 players handle."""
    return all(c in VIDEO_OK for c in codecs(found, "v")) and \
        all(c in AUDIO_OK for c in codecs(found, "a"))


def stream_kinds(path: str) -> set[str] | None:
    """The codec types ffprobe sees ({"video", "audio", ...}).

    None when ffprobe is missing or cannot read the file at all - callers
    stay quiet then instead of failing a file they cannot judge.
    """
    if find_tool("ffprobe") is None:
        return None
    try:
        proc = subprocess.run(
            [find_tool("ffprobe"), "-v", "error", "-show_entries",
             "stream=codec_type", "-of", "csv=p=0", path],
            capture_output=True, text=True, timeout=180, **spawn.popen_kwargs(low=True))
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return {ln.strip() for ln in (proc.stdout or "").splitlines() if ln.strip()}


def has_video(path: str) -> bool | None:
    """Does the file carry a video track? None when it cannot be judged."""
    kinds = stream_kinds(path)
    if kinds is not None:
        return "video" in kinds
    dump = _ffmpeg_dump(path)
    if not dump:
        return None
    return "Video:" in dump


def probe_audio_state(path: str) -> dict:
    """{"audio": bool, "audio_duration": float|None, "video_duration": float|None}"""
    audio = _probe(path, ["-select_streams", "a", "-show_entries",
                          "stream=index", "-of", "csv=p=0"])
    if audio:
        a_dur = _to_float(_probe(path, ["-select_streams", "a:0",
                                        "-show_entries", "stream=duration",
                                        "-of", "csv=p=0"]))
        v_dur = _to_float(_probe(path, ["-select_streams", "v:0",
                                        "-show_entries", "stream=duration",
                                        "-of", "csv=p=0"]))
        return {"audio": True, "audio_duration": a_dur, "video_duration": v_dur}
    if _probe(path, ["-show_entries", "format=duration", "-of", "csv=p=0"]):
        # ffprobe works and found no audio stream
        return {"audio": False, "audio_duration": None,
                "video_duration": _to_float(
                    _probe(path, ["-select_streams", "v:0", "-show_entries",
                                  "stream=duration", "-of", "csv=p=0"]))}
    # no ffprobe: read ffmpeg's own description of the file
    dump = _ffmpeg_dump(path)
    has_audio = "Audio:" in dump
    m = re.search(r"Duration: (\d+):(\d+):([\d.]+)", dump)
    container = (int(m.group(1)) * 3600 + int(m.group(2)) * 60
                 + float(m.group(3))) if m else None
    return {"audio": has_audio,
            "audio_duration": container if has_audio else None,
            "video_duration": container}


def audio_mean_volume(path: str) -> float | None:
    """Mean volume in dB (volumedetect); None when it cannot be measured."""
    exe = find_tool("ffmpeg")
    if not exe:
        return None
    try:
        proc = subprocess.run(
            [exe, "-hide_banner", "-i", path, "-af", "volumedetect",
             "-f", "null", "-"],
            capture_output=True, text=True, timeout=600, **spawn.popen_kwargs(low=True))
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r"mean_volume: (-?[\d.]+) dB", proc.stderr or "")
    if not m:
        return None
    try:
        return float(m.group(1))
    except ValueError:
        return None
