"""Minimal but real HLS (RFC 8216) parsing: master and media playlists.

Handles the edge cases from the spec: master vs single-quality playlists,
segments with misleading file extensions, EXT-X-KEY (AES-128) rotation,
EXT-X-BYTERANGE and EXT-X-MAP (fMP4 init), audio/subtitle EXT-X-MEDIA
renditions, and live detection (missing EXT-X-ENDLIST).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from urllib.parse import urljoin

log = logging.getLogger("haulbay")


class HlsError(Exception):
    """Plain-language playlist problem."""


def _attr_list(text: str) -> dict:
    out = {}
    for m in re.finditer(r'([A-Z0-9-]+)=("([^"]*)"|[^,]*)', text):
        key = m.group(1).upper()
        val = m.group(3) if m.group(3) is not None else m.group(2)
        out[key] = val
    return out


@dataclass
class Variant:
    uri: str
    bandwidth: int = 0
    resolution: str | None = None
    average_bandwidth: int = 0     # AVERAGE-BANDWIDTH (0 when not listed)
    codecs: str | None = None
    audio_group: str | None = None
    name: str = ""
    frame_rate: str | None = None
    video_range: str | None = None

    @property
    def width(self) -> int:
        if self.resolution and "x" in self.resolution:
            try:
                return int(self.resolution.split("x")[0])
            except ValueError:
                return 0
        return 0

    @property
    def height(self) -> int:
        if self.resolution and "x" in self.resolution:
            try:
                return int(self.resolution.split("x")[1])
            except ValueError:
                return 0
        return 0


@dataclass
class Rendition:
    type: str  # AUDIO | SUBTITLES | CLOSED-CAPTIONS
    group_id: str
    name: str
    language: str | None = None
    default: bool = False
    uri: str | None = None
    channels: str | None = None
    # what the browser itself recommended: AUTOSELECT picks the best match for
    # its locale when the page does not say, FORCED tracks carry no fallback
    autoselect: bool = False
    forced: bool = False
    characteristics: str = ""  # e.g. "public.accessibility.... original"


@dataclass
class Key:
    method: str
    uri: str | None = None
    iv: bytes | None = None
    keyformat: str | None = None


@dataclass
class Segment:
    index: int
    uri: str
    duration: float
    byte_range: tuple[int, int] | None = None  # (offset, length)
    key: Key | None = None


@dataclass
class MediaPlaylist:
    uri: str
    segments: list[Segment] = field(default_factory=list)
    target_duration: float | None = None
    is_vod: bool = False
    playlist_type: str | None = None
    init_map: tuple[str, tuple[int, int] | None] | None = None  # (uri, byterange)
    independent_segments: bool = False
    media_sequence: int = 0  # EXT-X-MEDIA-SEQUENCE: number of the first segment
    has_bitrate: bool = False  # EXT-X-BITRATE present
    init_key: "Key | None" = None   # the key in force at EXT-X-MAP
    discontinuities: int = 0        # EXT-X-DISCONTINUITY markers, counted only (diag F3)

    @property
    def duration(self) -> float | None:
        if not self.segments:
            return None
        if not self.is_vod:
            return None
        return sum(s.duration for s in self.segments)

    @property
    def segment_starts(self) -> list[float]:
        out, t = [], 0.0
        for s in self.segments:
            out.append(t)
            t += s.duration
        return out

    def index_at(self, t: float) -> int:
        """Last segment whose start <= t (clamped); the segment containing t."""
        starts = self.segment_starts
        idx = 0
        for i, start in enumerate(starts):
            if start <= t + 1e-6:
                idx = i
            else:
                break
        return idx

    def encrypted(self) -> bool:
        return any(s.key and s.key.method == "AES-128" for s in self.segments)


@dataclass
class MasterPlaylist:
    uri: str
    variants: list[Variant] = field(default_factory=list)
    renditions: list[Rendition] = field(default_factory=list)
    independent_segments: bool = False
    iframe_only: bool = False


# plain refusals (principle 8: no DRM; principle 4: say why)
PROTECTED = "This video is copy-protected. Haulbay can't download it."
INIT_NO_IV = ("The video's start section is encrypted without the value needed to read "
              "it. Haulbay can't download this video.")
MAP_CHANGE = ("This video changes its format part-way (a second start section). "
              "Haulbay can't join such parts into one file yet.")
GAP = ("This video has missing parts (gaps marked by the site). Haulbay can't save "
       "it as one file.")


def _refuse_protected(attrs: dict) -> None:
    """Only AES-128 with the identity key format is downloaded; any
    other method (SAMPLE-AES, SAMPLE-AES-CTR, ...) or a DRM key format is
    copy protection and is refused before any part is fetched."""
    method = (attrs.get("METHOD") or "NONE").upper()
    keyformat = (attrs.get("KEYFORMAT") or "identity").lower()
    if method == "NONE":
        return
    if method != "AES-128" or keyformat != "identity":
        raise HlsError(PROTECTED)


def segment_iv(playlist: "MediaPlaylist", index: int) -> bytes | None:
    """The AES-128 IV of segment `index`: the key's IV attribute, else the
    segment's media sequence number as 16 big-endian bytes (RFC 8216 5.2)."""
    key = playlist.segments[index].key
    if not key or key.method != "AES-128" or not key.uri:
        return key.iv if key else None
    if key.iv is not None:
        return key.iv
    return (playlist.media_sequence + index).to_bytes(16, "big")


def parse_playlist(text: str, base_url: str) -> MasterPlaylist | MediaPlaylist:
    if not text.lstrip().startswith("#EXTM3U"):
        raise HlsError(
            "The link is not an HLS playlist (it does not start with '#EXTM3U'). "
            "It may be a protected or unsupported stream."
        )
    lines = [ln.strip() for ln in text.splitlines()]
    variants: list[Variant] = []
    renditions: list[Rendition] = []
    segments: list[Segment] = []
    pending: Variant | None = None
    target_duration = None
    is_vod = False
    playlist_type = None
    discontinuities = 0
    media_sequence = 0
    independent = False
    iframe_only = False
    has_bitrate = False
    current_key: Key | None = None
    map_uri: str | None = None
    map_br: tuple[int, int] | None = None
    map_key: Key | None = None
    last_br_end: int | None = None
    pending_range: tuple[int, int] | None = None    # for the next segment address
    last_duration = 0.0
    saw_stream_inf = False

    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        if not line or line.startswith("#EXTM3U"):
            continue
        upper = line.upper()
        if upper.startswith("#EXT-X-STREAM-INF:"):
            attrs = _attr_list(line.split(":", 1)[1])
            pending = Variant(
                uri="",
                bandwidth=int(float(attrs.get("BANDWIDTH", 0) or 0)),
                average_bandwidth=int(float(attrs.get("AVERAGE-BANDWIDTH", 0) or 0)),
                resolution=attrs.get("RESOLUTION"),
                codecs=attrs.get("CODECS"),
                audio_group=attrs.get("AUDIO"),
                frame_rate=attrs.get("FRAME-RATE"),
                video_range=attrs.get("VIDEO-RANGE"),
            )
            saw_stream_inf = True
            continue
        if upper.startswith("#EXT-X-I-FRAME-STREAM-INF:"):
            iframe_only = True
            continue
        if upper.startswith("#EXT-X-MEDIA:"):
            attrs = _attr_list(line.split(":", 1)[1])
            renditions.append(
                Rendition(
                    type=attrs.get("TYPE", ""),
                    group_id=attrs.get("GROUP-ID", ""),
                    name=attrs.get("NAME", ""),
                    language=attrs.get("LANGUAGE"),
                    default=(attrs.get("DEFAULT", "NO") or "NO").upper() == "YES",
                    uri=urljoin(base_url, attrs["URI"]) if attrs.get("URI") else None,
                    channels=attrs.get("CHANNELS"),
                    autoselect=(attrs.get("AUTOSELECT", "NO") or "NO").upper() == "YES",
                    forced=(attrs.get("FORCED", "NO") or "NO").upper() == "YES",
                    characteristics=attrs.get("CHARACTERISTICS", "") or "",
                )
            )
            continue
        if upper.startswith("#EXT-X-TARGETDURATION:"):
            try:
                target_duration = float(line.split(":", 1)[1])
            except ValueError:
                pass
            continue
        if upper.startswith("#EXT-X-PLAYLIST-TYPE:"):
            playlist_type = line.split(":", 1)[1].strip()
            continue
        if upper.startswith("#EXT-X-MEDIA-SEQUENCE:"):
            try:
                media_sequence = max(0, int(line.split(":", 1)[1].strip()))
            except ValueError:
                media_sequence = 0
            continue
        if upper.rstrip() == "#EXT-X-DISCONTINUITY":     # not -SEQUENCE
            discontinuities += 1
            continue
        if upper.startswith("#EXT-X-ENDLIST"):
            is_vod = True
            continue
        if upper.startswith("#EXT-X-INDEPENDENT-SEGMENTS"):
            independent = True
            continue
        if upper.startswith("#EXT-X-BITRATE:"):
            has_bitrate = True
            continue
        if upper.startswith("#EXT-X-MAP:"):
            attrs = _attr_list(line.split(":", 1)[1])
            new_uri = urljoin(base_url, attrs.get("URI", ""))
            new_br = None
            if attrs.get("BYTERANGE"):
                br = attrs["BYTERANGE"].split("@")
                length = int(br[0])
                offset = int(br[1]) if len(br) > 1 else 0
                new_br = (offset, length)
            if map_uri is not None and (new_uri, new_br) != (map_uri, map_br):
                raise HlsError(MAP_CHANGE)
            map_uri, map_br = new_uri, new_br
            if current_key is not None and current_key.method == "AES-128":
                if current_key.iv is None:
                    raise HlsError(INIT_NO_IV)
                map_key = current_key
            continue
        if upper.startswith("#EXT-X-GAP"):
            raise HlsError(GAP)
        if upper.startswith("#EXT-X-SESSION-KEY:"):
            _refuse_protected(_attr_list(line.split(":", 1)[1]))
            continue
        if upper.startswith("#EXT-X-KEY:"):
            attrs = _attr_list(line.split(":", 1)[1])
            _refuse_protected(attrs)
            method = (attrs.get("METHOD") or "NONE").upper()
            iv_hex = attrs.get("IV")
            iv = None
            if iv_hex:
                try:
                    iv = bytes.fromhex(iv_hex[2:] if iv_hex.lower().startswith("0x") else iv_hex)
                except ValueError:
                    raise HlsError("The playlist uses an unreadable encryption IV.")
            current_key = Key(
                method=method,
                uri=urljoin(base_url, attrs["URI"]) if attrs.get("URI") else None,
                iv=iv,
                keyformat=attrs.get("KEYFORMAT"),
            )
            if method == "NONE":
                current_key = None
            continue
        if upper.startswith("#EXT-X-BYTERANGE:"):
            val = line.split(":", 1)[1].split("@")
            length = int(float(val[0]))
            offset = int(float(val[1])) if len(val) > 1 else (last_br_end or 0)
            last_br_end = offset + length
            # applies to the next segment address, whatever tags come between
            # (cleanup: RFC 8216 fixes no order)
            pending_range = (offset, length)
            continue
        if upper.startswith("#EXTINF:"):
            try:
                last_duration = float(line.split(":", 1)[1].split(",")[0])
            except ValueError:
                last_duration = 0.0
            continue
        if line.startswith("#"):
            continue
        # plain segment URI (extension is irrelevant - we treat it as opaque bytes)
        seg_uri = urljoin(base_url, line)
        if pending is not None:
            pending.uri = seg_uri
            variants.append(pending)
            pending = None
        else:
            segments.append(Segment(len(segments), seg_uri, last_duration, pending_range,
                                    current_key))
            last_duration, pending_range = 0.0, None

    if saw_stream_inf and variants:
        return MasterPlaylist(uri=base_url, variants=variants, renditions=renditions,
                              independent_segments=independent, iframe_only=iframe_only)
    if not segments:
        raise HlsError("The playlist contains no video segments - it may be empty or protected.")
    media = MediaPlaylist(
        uri=base_url,
        segments=segments,
        target_duration=target_duration,
        is_vod=is_vod,
        playlist_type=playlist_type,
        init_map=(map_uri, map_br) if map_uri else None,
        independent_segments=independent,
        media_sequence=media_sequence,
        has_bitrate=has_bitrate,
        init_key=map_key if map_uri else None,
        discontinuities=discontinuities,
    )
    if not is_vod:
        raise HlsError(
            "This looks like a live stream (no end marker). "
            "Recording live streams is not supported yet - this will be added in a later version."
        )
    if media.duration is not None and media.duration <= 0:
        raise HlsError("The playlist reports a zero-length video.")
    return media
