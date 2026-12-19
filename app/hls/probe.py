"""Probing a detected stream: classify master vs media, list qualities,
read the duration - replaying the captured browser request (FR-002).

Results are plain data for the UI. Nothing here persists headers (FR-009).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import requests

from . import audio, fetch, keys, playlist, subtitles
from . import variants as hls_variants
from .capture import Capture


@dataclass
class Quality:
    label: str
    uri: str
    height: int = 0
    bandwidth: int = 0
    average_bandwidth: int = 0     # AVERAGE-BANDWIDTH, when listed
    master_index: int | None = None
    resolution: str | None = None
    codecs: str | None = None
    frame_rate: str | None = None
    video_range: str | None = None
    audio_group: str | None = None

    @property
    def desc(self) -> str:
        return f"{self.label}" + (f"  ({self.bandwidth // 1000}k)" if self.bandwidth else "")

    @property
    def attrs(self) -> dict:
        """Everything the engine needs to find this quality again in a master
        whose URIs were re-signed between the dialog and the download."""
        return {
            "height": self.height,
            "bandwidth": self.bandwidth,
            "average_bandwidth": self.average_bandwidth,
            "resolution": self.resolution,
            "codecs": self.codecs,
            "frame_rate": self.frame_rate,
            "video_range": self.video_range,
            "audio_group": self.audio_group,
        }


@dataclass
class ProbeResult:
    ok: bool = False
    is_master: bool = False
    qualities: list[Quality] = field(default_factory=list)
    duration: float | None = None
    error: str = ""
    has_audio_renditions: bool = False
    subtitle_tracks: int = 0
    subtitle_choices: list[dict] = field(default_factory=list)
    # every audio track of the variant's group, as the dialog must list them
    audio_tracks: list[dict] = field(default_factory=list)
    audio_choice: tuple | None = None    # stable key of the preselected track
    audio_choice_name: str = ""
    audio_rule: str = "none"
    audio_warning: str = ""
    playing: int | None = None   # the quality the tab plays (index)
    # what was read, for one-entry-per-video grouping
    # (`parsed`) and the size estimate (`media`: the probed media playlist,
    # or the first variant's for a master)
    parsed: object | None = None
    media: object | None = None


def probe(playlist_url: str, capture: Capture, timeout: float = 15.0,
          tab_playlists=()) -> ProbeResult:
    try:
        text = fetch.fetch_playlist(playlist_url, capture.replay(playlist_url), timeout=timeout)
        parsed = playlist.parse_playlist(text, playlist_url)
    except playlist.HlsError as e:
        return ProbeResult(ok=False, error=str(e))
    except requests.RequestException as e:
        return ProbeResult(ok=False, error=f"Could not open the playlist ({e.__class__.__name__}).")
    except Exception as e:  # keep messages plain
        return ProbeResult(ok=False, error=f"Could not read this stream: {e.__class__.__name__}")

    result = ProbeResult(ok=True)
    result.parsed = parsed
    if isinstance(parsed, playlist.MediaPlaylist):
        result.media = parsed
    uri = playlist_url
    if isinstance(parsed, playlist.MasterPlaylist):
        result.is_master = True
        result.has_audio_renditions = any(r.type == "AUDIO" and r.uri for r in parsed.renditions)
        result.subtitle_tracks = sum(1 for r in parsed.renditions if r.type == "SUBTITLES")
        result.subtitle_choices = subtitles.choices(parsed)
        all_variants = [v for v in parsed.variants if v.uri]
        variants = sorted(all_variants,
                          key=lambda v: (v.height, v.bandwidth), reverse=True)
        shown = variants[:8]
        for v, label in zip(shown, hls_variants.ladder_labels(shown)):
            result.qualities.append(Quality(
                label=label, uri=v.uri, height=v.height, bandwidth=v.bandwidth,
                average_bandwidth=v.average_bandwidth,
                resolution=v.resolution, codecs=v.codecs, frame_rate=v.frame_rate,
                video_range=v.video_range, audio_group=v.audio_group,
                master_index=all_variants.index(v)))
        if not result.qualities:
            return ProbeResult(ok=False, error="The master playlist lists no variants.")
        result.playing = hls_variants.playing_variant(shown, tab_playlists)
        uri = result.qualities[0].uri
        _fill_audio_choice(result, parsed, tab_playlists)
    try:
        vtext = fetch.fetch_playlist(uri, capture.replay(uri), timeout=timeout)
        vplay = playlist.parse_playlist(vtext, uri)
        if isinstance(vplay, playlist.MediaPlaylist):
            result.duration = vplay.duration
            if result.media is None:
                result.media = vplay
    except Exception:
        pass  # duration just stays unknown
    if result.is_master and result.duration is None and len(result.qualities) > 1:
        # try a second variant for its duration before giving up
        for q in result.qualities[1:3]:
            try:
                vt = fetch.fetch_playlist(q.uri, capture.replay(q.uri), timeout=timeout)
                vp = playlist.parse_playlist(vt, q.uri)
                if isinstance(vp, playlist.MediaPlaylist) and vp.duration:
                    result.duration = vp.duration
                    break
            except Exception:
                continue
    return result


def audio_tracks(master: playlist.MasterPlaylist) -> list[dict]:
    """Every separate audio track a quality of this stream uses, each with its
    group: the window lists those of the chosen quality's group only, as the
    engine downloads. A quality naming no group has
    its audio built in: no separate track."""
    used = {v.audio_group for v in master.variants if v.audio_group}
    return [{"label": f"{r.name} - {r.language}" if r.language else (r.name or "audio"),
             "name": r.name, "language": r.language or "", "uri": r.uri,
             "key": keys.stable_url_key(r.uri), "group": r.group_id}
            for r in master.renditions
            if r.type == "AUDIO" and r.uri and r.group_id in used]


def _fill_audio_choice(result: ProbeResult, master: playlist.MasterPlaylist,
                       tab_playlists) -> None:
    """List every audio track the dialog may offer and preselect the one the
    BROWSER plays (the playlist the tab loaded matched a rendition)."""
    result.audio_tracks = audio_tracks(master)
    if not result.audio_tracks:
        return
    group = next(v.audio_group for v in master.variants if v.audio_group)
    chosen, rule, warn = audio.choose_audio(master.renditions, group=group,
                                          tab_playlists=tab_playlists,
                                          log_choice=False)
    result.audio_rule = rule
    result.audio_warning = warn
    if chosen is not None:
        result.audio_choice = keys.stable_url_key(chosen.uri)
        result.audio_choice_name = chosen.name
