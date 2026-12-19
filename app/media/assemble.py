"""Assembles downloaded segments into the final file.

Fast cut (default): include the whole segments that span the requested range
and let ffmpeg cut at the nearest keyframe with a stream copy -> start lands
within one segment of the request (SC-003).
Exact cut (optional): re-encode with an accurate seek -> within one second
(SC-004): only with the encoder of a graphics chip that passed its
test (`media/encoders.py`); without one nothing is ever re-encoded.
"Convert to MP4" (on by default).
Off: MPEG-TS parts are written as .ts by a quick ffmpeg copy
(a byte join keeps the timestamp restarts of a stitched playlist, so a
player reads a wrong length and cannot seek); a separate sound track, a cut
or fragmented MP4 is copied as before. When the copy cannot be done (no
ffmpeg, or it fails) the parts are joined as they came and the note is a
"Not converted" mark: the row offers Convert to MP4 later.
"""

from __future__ import annotations

import logging
import os
import shutil
import struct

from . import contents, encoders, tools

log = logging.getLogger("haulbay")

NO_CHIP = ("The exact cut needs a graphics chip that can encode video; this one was "
           "saved with the fast cut.")
NOT_CHECKED = ("The graphics chip check had not finished yet, so this was saved with "
               "the fast cut.")
# the mark of a file whose copy could not be done
NOT_CONVERTED = "Not converted"
MARK_NO_FFMPEG = ("Not converted: ffmpeg was not found, so the parts were joined as they "
                  "came and a player may show a wrong length or not seek. Install ffmpeg, "
                  "then use Convert to MP4.")
MARK_NO_SUBTITLES = ("Not converted: ffmpeg could not add the subtitles, so the video was "
                     "kept as .ts without them. Use Convert to MP4 later.")
MARK_FAILED = ("Not converted: ffmpeg could not copy the video, so the parts were joined "
               "as they came and a player may show a wrong length or not seek. Use "
               "Convert to MP4 later.")
SOUND_COPY = ("The sound track was joined to the video with ffmpeg (a quick copy, "
              "no conversion).")


def cut_plan(mode: str, exact: bool, encoder) -> tuple[bool, bool, str | None]:
    """(exact, trim, note) of a save. A part of a whole downloaded video
    ("range-full") is always cut: exactly on a chip, else by copy at
    keyframes. A range of parts is cut exactly only on a chip; else its
    whole parts are kept (the fast cut). The note says when the chip was
    missing, or `encoder` is False: its check had not finished."""
    if mode not in ("range", "range-full"):
        return False, False, None
    exact_now = bool(exact and encoder)
    note = None
    if exact and not encoder:
        note = NOT_CHECKED if encoder is False else NO_CHIP
    return exact_now, mode == "range-full" or exact_now, note


def _is_fmp4(path: str) -> bool:
    """A fragmented MP4 stream starts with its `ftyp` box."""
    try:
        with open(path, "rb") as f:
            return f.read(8)[4:8] == b"ftyp"
    except OSError:
        return False


def concat_files(inputs: list[str], out_path: str) -> None:
    """Plain byte concatenation - valid for TS and for fMP4 (init + media)."""
    with open(out_path, "wb") as out:
        for src in inputs:
            with open(src, "rb") as f:
                shutil.copyfileobj(f, out, length=1024 * 256)


def assemble(
    video_files: list[str],
    audio_files: list[str],
    out_path_noext: str,
    trim_start: float | None,
    trim_end: float | None,
    exact: bool,
    audio_meta: tuple[str, str] | None = None,
    cancel=None,
    convert: bool = True,
    encoder: str | None = None,
) -> tuple[str, str | None]:
    """Returns (final_path, note). Raises tools.MediaToolsError when ffmpeg is
    required but missing.

    `audio_meta` is (language, title): which track the file actually carries,
    so a player shows it instead of guessing from the position. Written in fast (copy) and in exact mode alike.
    `convert`: "Convert to MP4"; `encoder`: the graphics chip's,
    None = never re-encode (the exact cut is then the copy cut).
    """
    exact = bool(exact and encoder)
    merged_v = video_files[0] if len(video_files) == 1 else None
    if merged_v is None:
        merged_v = out_path_noext + ".merged.v"
        concat_files(video_files, merged_v)
    merged_a = None
    if audio_files:
        if len(audio_files) == 1:
            merged_a = audio_files[0]
        else:
            merged_a = out_path_noext + ".merged.a"
            concat_files(audio_files, merged_a)

    has_trim = trim_start is not None or trim_end is not None
    rel0 = trim_start or 0.0
    dur = None
    if trim_end is not None:
        dur = max(0.0, trim_end - rel0)

    def _mkcmd(out: str, reencode: bool, to_aac: bool = False) -> list[str]:
        # A per-input option applies only to the input it precedes, so an
        # exact cut must seek every input - otherwise the audio track starts
        # at zero and drifts out of sync (and ffmpeg can stall waiting for it).
        reencode = bool((reencode or exact) and encoder)
        if exact and has_trim:
            inputs = ["-ss", f"{rel0:.3f}", "-i", merged_v]
            if merged_a:
                inputs += ["-ss", f"{rel0:.3f}", "-i", merged_a]
            args = ["-y"] + inputs
            if dur is not None:
                args += ["-t", f"{dur:.3f}"]
        else:
            # fast cut: output seek after the inputs (keyframe-accurate copy)
            inputs = ["-i", merged_v]
            if merged_a:
                inputs += ["-i", merged_a]
            args = ["-y"] + inputs
            if has_trim:
                if rel0:
                    args += ["-ss", f"{rel0:.3f}"]
                if dur is not None:
                    args += ["-t", f"{dur:.3f}"]
        if merged_a and not reencode:
            args += ["-map", "0:v:0", "-map", "1:a:0"]
        if reencode:     # near the input's own bitrate, never a fixed quality
            args = (encoders.global_args(encoder) + args
                    + encoders.output_args(encoder, encoders.target_for(merged_v)))
            args += ["-c:a", "aac", "-b:a", "192k"]
        elif to_aac:        # the picture copied, sound MP4 players cannot play as AAC
            args += ["-c:v", "copy", "-c:a", "aac", "-b:a", "192k"]
        else:
            args += ["-c", "copy"]
        if not reencode and out.endswith(".mp4"):
            args += ["-avoid_negative_ts", "make_zero", "-movflags", "+faststart"]
        if merged_a and audio_meta:
            language, title = audio_meta
            if language:
                args += ["-metadata:s:a:0", f"language={language}"]
            if title:
                args += ["-metadata:s:a:0", f"title={title}"]
        args.append(out)
        return args

    def join_raw(mark: str) -> tuple[str, str]:
        out = out_path_noext + ".ts"
        if merged_v == video_files[0]:
            shutil.copyfile(merged_v, out)
        else:
            os.replace(merged_v, out)
        log.info("save: parts joined as they came (%s)", mark[:40])
        return out, mark

    plain_ts = not (merged_a or has_trim or exact or _is_fmp4(merged_v))
    if not convert and plain_ts:
        if not tools.ffmpeg_available():
            return join_raw(MARK_NO_FFMPEG)
        out = out_path_noext + ".ts"
        log.info("save: copy to .ts")
        try:
            tools.run(["-y", "-i", merged_v, "-c", "copy", "-f", "mpegts", out], cancel=cancel)
            return out, None
        except tools.MediaToolsError:
            _remove(out)
            return join_raw(MARK_FAILED)
    if tools.ffmpeg_available():
        # a codec mp4 refuses is COPIED into
        # matroska (fast, lossless); re-encoding is the last resort only, and
        # only on a graphics chip
        tries = [(".mp4", False, False), (".mkv", False, False)]
        if encoder and not exact:       # the exact cut re-encodes in every try already
            tries += [(".mkv", True, False)]
        note = SOUND_COPY if merged_a and not convert and not exact else None
        n = 0
        while n < len(tries):
            ext, reencode, to_aac = tries[n]
            n += 1
            out = out_path_noext + ext
            log.info("save: try %s, %s to %s", n,
                     "re-encode" if (reencode or exact) else "copy", ext)
            try:
                tools.run(_mkcmd(out, reencode, to_aac), cancel=cancel)
                remedy = mp4_remedy(out, encoder, exact) if ext == ".mp4" else None
                if remedy is not None:          # the next try fixes it, else .mkv;
                    tries[n:n] = [r for r in remedy if r not in tries]   # each once
                    raise tools.MediaToolsError("not an MP4 player codec")
                return out, note
            except tools.MediaToolsError:
                _remove(out)            # a failed try leaves no file behind
                if n == len(tries):
                    if plain_ts:        # the parts as they came, marked
                        return join_raw(MARK_FAILED)
                    raise
        raise tools.MediaToolsError("Could not write the video file.")
    # no ffmpeg: TS byte-cat fallback is still playable for the common case
    if exact:
        raise tools.MediaToolsError(
            "The exact-cut mode needs ffmpeg, which was not found on this system. "
            "Install ffmpeg ('sudo apt install ffmpeg' or 'pip install imageio-ffmpeg') "
            "or switch to the fast cut in settings."
        )
    if has_trim and merged_a:
        raise tools.MediaToolsError(
            "Trim it needs ffmpeg, which was not found on this system. "
            "Install ffmpeg ('sudo apt install ffmpeg' or 'pip install imageio-ffmpeg')."
        )
    out = out_path_noext + ".ts"
    if merged_v is not None and merged_v != out:
        shutil.copyfile(merged_v, out)
    return out, MARK_NO_FFMPEG


def mp4_remedy(out: str, encoder, exact: bool) -> list | None:
    """None when the MP4 holds only
    MP4-player codecs (or cannot be read: the later checks judge it); else
    the try that fixes it (the sound as AAC; the picture re-encoded on the
    chip) or [] (no fix: the copy into matroska follows)."""
    got = contents.tracks(out)
    if got is None or contents.plays_as_mp4(got):
        return None
    if all(c in contents.VIDEO_OK for c in contents.codecs(got, "v")):
        remedy, doing = [(".mp4", False, True)], "redoing it with the sound as AAC"
    elif encoder and not exact:
        remedy, doing = [(".mp4", True, False)], "redoing it with the picture re-encoded on the chip"
    else:
        remedy, doing = [], "kept as MKV instead"
    # "not kept" read as if the download was lost; name what happens
    log.warning("save: the first MP4 copy holds %s, which MP4 players cannot play; %s",
                ", ".join(codec for _kind, codec, _facts in got), doing)
    return remedy


def _remove(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def add_subtitles(video: str, vtt: str, language: str = "", cancel=None) -> str:
    """The video with the WebVTT track inside (inside
    only): mov_text in an MP4, WebVTT in an MKV; a .ts becomes an
    .mkv (it cannot hold text). The picture and sound are copied. Raises
    tools.MediaToolsError with the video untouched."""
    if not tools.ffmpeg_available():
        raise tools.MediaToolsError("ffmpeg was not found.")
    root, ext = os.path.splitext(video)
    mp4 = ext.lower() == ".mp4"
    out = root + ".subs" + (".mp4" if mp4 else ".mkv")
    # the cues count from the file's start; ffmpeg starts each input at 0
    cmd = ["-y", "-i", video, "-i", vtt,
           "-map", "0:v", "-map", "0:a?", "-map", "1:0", "-c", "copy",
           "-c:s", "mov_text" if mp4 else "webvtt",
           # shown without turning it on; an MP4's text track is off otherwise
           "-disposition:s:0", "default"]
    if language:
        cmd += ["-metadata:s:s:0", f"language={language}"]
    if mp4:
        cmd += ["-movflags", "+faststart"]
    try:
        tools.run(cmd + [out], cancel=cancel)
        kinds = contents.stream_kinds(out) or set()
        if not {"video", "subtitle"} <= kinds:     # ffmpeg may drop a bad track silently
            raise tools.MediaToolsError("ffmpeg could not add the subtitles.")
    except tools.MediaToolsError:
        _remove(out)
        raise
    if mp4:
        try:
            if not force_text_tracks(out):
                log.warning("save: the subtitle was left unmarked (no text track, or odd box sizes)")
        except Exception as exc:    # review: anything; the subtitle is still inside, VLC needs a click
            log.warning("save: could not mark the subtitle as shown (%s)", type(exc).__name__)
    os.remove(video)
    return out


_MP4_PARENTS = (b"moov", b"trak", b"mdia", b"minf", b"stbl")


def force_text_tracks(path: str) -> int:
    """Set the tx3g "forced" display flags (0xC0000000) in place, so VLC 3,
    which ignores 'default' in an MP4, starts the subtitle(the
    value MP4Box users report for VLC). ffmpeg has no way to
    write them. Walks box headers only; writes the 4 bytes per track only
    after the whole walk found nothing odd, else leaves the file as it was.
    Returns how many tracks were marked."""
    spots: list[int] = []
    broken = False
    with open(path, "r+b") as f:
        def walk(pos: int, end: int) -> None:
            nonlocal broken
            while pos + 8 <= end and not broken:
                f.seek(pos)
                size, kind = struct.unpack(">I4s", f.read(8))
                head = 8
                if size == 1:
                    size, head = struct.unpack(">Q", f.read(8))[0], 16
                elif size == 0:
                    size = end - pos
                if size < head or pos + size > end:
                    broken = True                            # sizes that do not add up
                elif kind in _MP4_PARENTS:
                    walk(pos + head, pos + size)
                elif kind == b"stsd":
                    walk(pos + head + 8, pos + size)         # after version/flags and the count
                elif kind == b"tx3g":
                    if size < head + 12:                     # 6 reserved + data ref index + flags
                        broken = True
                    spots.append(pos + head + 8)
                pos += size
        walk(0, os.fstat(f.fileno()).st_size)
        if broken:
            return 0
        flags = []
        for at in spots:
            f.seek(at)
            flags.append(struct.unpack(">I", f.read(4))[0])
        for at, old in zip(spots, flags):               # one 4-byte field each; no box changes size
            f.seek(at)
            f.write(struct.pack(">I", old | 0xC0000000))
    return len(spots)


def is_mark(note: str | None) -> bool:
    """A save note that says the file still needs Convert to MP4."""
    return bool(note) and NOT_CONVERTED in note


def cleanup_sidecars(out_path_noext: str) -> None:
    for suffix in (".merged.v", ".merged.a"):
        try:
            os.remove(out_path_noext + suffix)
        except OSError:
            pass
