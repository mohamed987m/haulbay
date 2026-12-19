"""Convert to MP4 for a saved video that is not an MP4.

1. The tracks are read first (`ffmpeg -i`: the installed app has no
   ffprobe). Each kind is copied when MP4 players handle it (picture H.264,
   H.265, AV1; sound AAC, MP3), else converted: the sound to AAC on the
   processor, the picture only on a graphics chip that passed the test
   encode; no chip: it says why, the original kept (a
   VP9 + Opus WebM had been
   copied into an MP4 players could not play, and the original deleted).
2. One ffmpeg run under the 0.6.5 fuse (low priority, a thread cap); a copy
   MP4 refuses falls back to the re-encode on a checked chip.
3. The original is removed only after the MP4 is read again and holds the
   same picture and sound tracks, all in MP4-player codecs; the new file
   never overwrites another one.
"""

from __future__ import annotations

import logging
import os

from ..media import contents, encoders, tools
from ..util import human_size     # the window's unit (Windows production test 3)
from .naming import ensure_unique_path

ConvertError = tools.MediaToolsError       # what the window catches
# the app's logger (this module's own let warnings through only);
# extensions, codecs and counts only, never a name or a path
log = logging.getLogger("haulbay")

VIDEO_EXTS = (".ts", ".mkv", ".webm", ".mov", ".avi", ".m4v", ".flv", ".wmv", ".mpg",
              ".mpeg", ".3gp", ".ogv", ".m2ts", ".mts")
# what MP4 players handle; anything else is converted
VIDEO_OK, AUDIO_OK = contents.VIDEO_OK, contents.AUDIO_OK


def tracks(path: str):
    return contents.tracks(path)       # a module name, so a test can swap it

NO_FFMPEG = ("ffmpeg was not found, so the file cannot be converted. Install ffmpeg "
             "('sudo apt install ffmpeg'), then try again.")
FAILED = "ffmpeg could not convert this file; it was left as it is."
UNREADABLE = "ffmpeg could not read this file, so it was left as it is."
NO_VIDEO = "This file has no picture, so it was not made an MP4; it was left as it is."
ALREADY = "That file is an MP4 already; nothing was changed."
NO_CHIP = ("This video's picture must be converted before MP4 players can play it, "
           "and this computer has no graphics chip that passed the test encode, so it "
           "was left as it is.")
NOT_CHECKED = ("This video's format needs the picture converted, and the graphics chip "
               "check has not finished yet. Try again in a minute; the file was left as it is.")
# an MP4 over twice the original's size is not
# kept; Convert to MP4 on the marked row warns, then converts anyway
SIZE_LIMIT = 2.0
TOO_BIG_START = "The MP4 came out"
TOO_BIG = (TOO_BIG_START + " {ratio:.1f} times the original's size ({mp4} against {orig}), "
           "more than twice, so the original was kept. Convert to MP4 asks before "
           "making it anyway.")
FULL_DISK = "There is not enough disk space"     # tools.run's own plain words
# shortcut: no cancel token; a quit during a convert leaves a partial copy
# next to the kept original (never lost); add one if converts get long


def is_convertible(path: str) -> bool:
    """A saved video the Convert to MP4 action is offered for."""
    return os.path.splitext(path or "")[1].lower() in VIDEO_EXTS


_codecs = contents.codecs


def _chip() -> str:
    encoder = encoders.known(tools.find_tool("ffmpeg"))
    if not encoder:
        raise tools.MediaToolsError(NOT_CHECKED if encoder is False else NO_CHIP)
    return encoder


def _route(encoder) -> str:
    return f"re-encode ({encoders.NAMES.get(encoders.encoder_of(encoder), encoder)})" \
        if encoder else "copy"


def _command(path: str, maps: list[str], out: str, encoder, copy_audio: bool,
             hevc: bool, kbps: int = 0) -> list[str]:
    args = (encoders.global_args(encoder) if encoder else []) + ["-y", "-i", path] + maps
    if encoder:     # near the source's own size, never a fixed quality
        args += encoders.output_args(encoder, kbps)
    else:   # hvc1: the H.265 tag Apple players need
        args += ["-c:v", "copy"] + (["-tag:v", "hvc1"] if hevc else [])
    args += ["-c:a", "copy"] if copy_audio else ["-c:a", "aac", "-b:a", "192k"]
    return args + ["-c:s", "mov_text", "-avoid_negative_ts", "make_zero",
                   "-movflags", "+faststart", out]


def _problem(src, got, size: int) -> str:
    """What is wrong with the new MP4 ("" = nothing): counts and codec
    names only, never a path."""
    if size == 0:
        return "size 0"
    if got is None:
        return "the MP4 could not be read"
    v_in, a_in, v_out, a_out = (_codecs(src, "v"), _codecs(src, "a"),
                                _codecs(got, "v"), _codecs(got, "a"))
    bad = [c for c in v_out if c not in VIDEO_OK] + [c for c in a_out if c not in AUDIO_OK]
    if v_out and len(v_out) == len(v_in) and len(a_out) == len(a_in) and not bad:
        return ""
    detail = (f"size {size}, video tracks {len(v_in)} -> {len(v_out)}, "
              f"audio tracks {len(a_in)} -> {len(a_out)}")
    if bad:
        detail += f", not an MP4 player codec: {', '.join(bad)}"
    # every track on both sides tells why
    return f"{detail}; in: {_listing(src)}; out: {_listing(got)}"


def _listing(found) -> str:
    kinds = {"v": "video", "a": "audio", "s": "subtitle"}
    return ", ".join(f"{kinds[k]} {codec} {facts}".strip() for k, codec, facts in found)


def _names(codecs: list[str]) -> str:
    return ", ".join(codecs) or "none"


def convert_saved(path: str, cancel=None, allow_big: bool = False) -> str:
    """The new MP4's path; raises tools.MediaToolsError (the original kept).
    `allow_big`: the user agreed to an MP4 over twice the original's size."""
    try:
        return _convert(path, cancel, allow_big)
    except tools.MediaToolsError as e:     # its messages carry no path
        log.warning("convert to MP4: original kept: %s", e)
        raise


def _convert(path: str, cancel, allow_big: bool) -> str:
    if os.path.splitext(path)[1].lower() == ".mp4":
        raise tools.MediaToolsError(ALREADY)        # Browse lets any file be picked
    if not tools.ffmpeg_available():
        raise tools.MediaToolsError(NO_FFMPEG)
    src = tracks(path)
    if src is None:
        raise tools.MediaToolsError(UNREADABLE)
    video, audio = _codecs(src, "v"), _codecs(src, "a")
    log.info("convert to MP4: source %s: video %s, audio %s, subtitles %d",
             os.path.splitext(path)[1].lower(), _names(video), _names(audio),
             len(_codecs(src, "s")))
    if not video:
        raise tools.MediaToolsError(NO_VIDEO)
    copy_audio = all(c in AUDIO_OK for c in audio)
    encoder = None if all(c in VIDEO_OK for c in video) else _chip()
    hevc = set(video) == {"hevc"}
    kbps = encoders.target_for(path) if encoder else 0     # read once per convert
    log.info("convert to MP4: video %s, audio %s", _route(encoder),
             "copy" if copy_audio else "to AAC")
    out = ensure_unique_path(os.path.splitext(path)[0] + ".mp4")
    # review: every picture and sound track (a copy keeps only one of each by
    # default; V: not a cover picture); D-2 (inside only): text subtitles too
    maps = ["-map", "0:V", "-map", "0:a?"]
    subs = len(_codecs(src, "s"))
    with_subs = maps + ["-map", "0:s?"] if subs else maps
    try:
        try:
            try:
                tools.run(_command(path, with_subs, out, encoder, copy_audio, hevc, kbps),
                          cancel=cancel)
            except tools.MediaToolsError as e:
                if _full(e) or with_subs is maps:
                    raise
                # picture subtitles: left out, so the original is kept
                tools.run(_command(path, maps, out, encoder, copy_audio, hevc, kbps),
                          cancel=cancel)
        except tools.MediaToolsError as e:
            if _full(e):
                raise                  # a full disk: no re-encode, said plainly
            if encoder:
                raise tools.MediaToolsError(FAILED) from None
            # MP4 refused the copy: the picture re-encoded on a checked chip
            encoder = _chip()
            log.info("convert to MP4: MP4 refused the copy; video %s, audio to AAC",
                     _route(encoder))
            try:
                kbps = kbps or encoders.target_for(path)
                tools.run(_command(path, maps, out, encoder, False, False, kbps), cancel=cancel)
            except tools.MediaToolsError as e2:
                if _full(e2):
                    raise
                raise tools.MediaToolsError(FAILED) from None
        got = tracks(out)
        detail = _problem(src, got, os.path.getsize(out))
        if detail:
            # name the part that failed (no path)
            log.warning("convert to MP4: check failed: %s", detail)
            err = tools.MediaToolsError(FAILED)
            err.detail = detail
            raise err
        size, before = os.path.getsize(out), os.path.getsize(path)
        log.info("convert to MP4: sizes: source %s, MP4 %s (%.1fx)", human_size(before),
                 human_size(size), size / before if before else 0)
        if before and size > SIZE_LIMIT * before and not allow_big:
            raise tools.MediaToolsError(TOO_BIG.format(ratio=size / before, mp4=human_size(size),
                                                       orig=human_size(before)))
    except BaseException:
        _remove(out)
        raise
    log.info("convert to MP4: check passed: video %s, audio %s",
             _names(_codecs(got, "v")), _names(_codecs(got, "a")))
    if len(_codecs(got, "s")) == subs:
        try:
            os.remove(path)
            log.info("convert to MP4: original deleted")
        except OSError as e:        # both stay: the MP4 passed, nothing is lost
            log.warning("convert to MP4: original kept: it could not be removed (%s)",
                        e.__class__.__name__)
    else:
        log.info("convert to MP4: original kept: a subtitle track could not go into the MP4")
    return out


def _full(e: Exception) -> bool:
    """A full disk, in tools.run's own words (never ffmpeg's raw line, which
    can hold the path)."""
    return str(e).startswith(FULL_DISK)


def _remove(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass
