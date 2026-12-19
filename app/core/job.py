"""The job data: what to download (StreamInfo), one segment fetch (SegTask)
and the job itself with its live counters (Job)."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field

from ..hls import playlist
from ..hls.capture import Capture
from . import states
from .speed import Meter, TokenBucket


@dataclass
class StreamInfo:
    playlist_url: str
    is_master: bool
    page_url: str = ""
    page_title: str = ""
    duration: float | None = None
    # the browser's page title for naming a file
    # whose address ends in a token; empty unless the add-on sent one
    name_title: str = ""
    # >0 when the site hands the file out in pieces of this size
    # (the byte range in the address, app/files/pieces.py)
    piece_size: int = 0


@dataclass
class SegTask:
    track: str  # 'v' video, 'a' audio, 'i' init segment
    index: int
    uri: str
    out_path: str
    byte_range: tuple[int, int] | None = None
    key: playlist.Key | None = None
    iv: bytes | None = None
    skip: bool = False
    whole: bool = False     # the track's only part, no byte range: the whole file


@dataclass
class Job:
    stream: StreamInfo
    capture: Capture
    # what the dialog knew about the chosen quality (used to find it again in
    # a master whose URIs were re-signed between the dialog and the download)
    variant_attrs: dict | None = None
    variant_index: int | None = None
    mode: str = "range"  # 'full' | 'range' | 'range-full' (range downloaded via full+trim)
    start: float | None = None
    end: float | None = None
    exact: bool = False
    quality: str = ""
    title: str = "video"    # the page title (never replaced by the typed name)
    filename_base: str = ""  # the file name without extension: `name`
    # True when `name` is the default made from the page title; None
    # until the engine computes it at submit
    name_is_default: bool | None = None
    out_dir: str = ""
    id: int | None = None
    # written only by JobEngine.transition (core/states.py has the table)
    state: str = "queued"
    reason: str = ""        # fixed word of the last transition (never a URL)
    # its queue and place (stored), whether the user started it
    # (outside the queue's limit), its skipped turns and the
    # reason word a requested cancel ends with
    queue_id: int | None = None
    queue_pos: float | None = None
    by_hand: bool = True
    skipped: int = 0
    cancel_reason: str = ""
    stage: str = "prepare"
    error: str = ""
    note: str = ""
    path: str = ""
    size: int = 0
    size_estimate: int | None = None   # raw bytes, an estimate (hls/size.py)
    size_quality: int = 0   # of size_estimate: hls/size ROUGH/SAMPLED/MEASURED
    size_error: int = 0     # the shown total's error bar (bytes; 0 unknown)
    tmp_dir: str = ""
    segments_total: int = 0
    segments_done: int = 0
    bytes_done: int = 0
    variant_uri: str = ""   # the media playlist picked in the dialog (if any)
    saved_range: tuple | None = None  # what the file actually covers (fast cut)
    # audio the browser plays: a stable key (never an exact URI - the site
    # re-signs every rendition between the dialog and the download)
    audio_key: tuple | None = None
    audio_name: str = ""    # NAME of the chosen rendition (shown on the row)
    # the chosen subtitle track, saved as a .vtt
    subtitle_uri: str = ""
    subtitle_lang: str = ""
    audio_lang: str = ""    # LANGUAGE of the chosen rendition (file metadata)
    tab_playlists: list[str] = field(default_factory=list)  # what the tab loaded
    # same-video identity: hashes + probed duration, full only
    identity: object | None = None
    created: float = field(default_factory=time.time)
    last_attempt: float = field(default_factory=time.time)
    # bytes as they arrive -> the smoothed speed (core/speed.py)
    meter: Meter = field(default_factory=Meter, repr=False, compare=False)
    # this download's own speed limit (its rate set on each read)
    bucket: TokenBucket = field(default_factory=TokenBucket, repr=False, compare=False)
    size_progress: dict = field(default_factory=dict)   # core/size_estimate
    # what the Download window measured (handed over once)
    measured_parts: dict | None = None    # (stable key, range, place) -> kept part file
    size_measured: dict | None = None     # track -> hls/size.TrackSizes
    size_reused: int = 0                  # measured parts this run reused
    size_why: str = ""                    # why the measuring got no total
    size_check: dict | None = None        # the diagnosis of the old checks
    # a taken-over browser download: called once with True when
    # the job's first request worked, False when Firefox should keep its copy
    on_handover: object = None
    # "hls" (every older row) or "file"; the file runner's state
    kind: str = "hls"
    file_info: object = None     # files.probe.FileInfo
    file_folder: str = ""        # the folder the file is saved in, as is
    file_part: str = ""          # <name>.<id>.part next to the target
    file_done: list = field(default_factory=list)   # byte ranges on disk
    size_record: object | None = None   # core/size_record
    size_diag: dict | None = None       # this run's shown totals
    run_diag: dict | None = None        # this run's retries
    pause_flag: threading.Event = field(default_factory=threading.Event)
    state_lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    paused_from: str = ""   # the stage a pause interrupted (resume returns to it)
    cancel_flag: threading.Event = field(default_factory=threading.Event)
    fallback: bool = False
    worker_error: Exception | None = None
    pending_restart: bool = False
    # state changes so far, counted by JobEngine.transition under state_lock;
    # the queue book trusts `state` only once it has seen this change
    state_seq: int = 0
    # the last state_seq whose change step the queue book ran (its worker
    # writes it); state_seq above it: a change still on its way to the book
    seen_seq: int = 0
    retry_attempt: bool = False
    # the engine's clock (JobEngine.set_clock); speed and ETA read it
    clock: object = field(default=time.monotonic, repr=False)
    waiting_until: float | None = None

    def __post_init__(self) -> None:
        # set = the runner may go on; a pause clears it
        if self.state != states.PAUSED:
            self.pause_flag.set()

    @property
    def name(self) -> str:
        """The file name (typed or default), without extension."""
        return self.filename_base or self.title

    @property
    def page_title(self) -> str:
        """The page title the browser sent; separate from `name`."""
        return self.stream.page_title or self.title

    def is_cancel_requested(self) -> bool:
        """Test/UI hook: True once a cancel has been asked for this job."""
        return self.cancel_flag.is_set()

    def is_restart_pending(self) -> bool:
        """Test/UI hook: True while a re-detect restart waits for the runner."""
        return bool(self.pending_restart)

    # ---- UI helpers ----------------------------------------------------

    def display_range(self) -> str:
        from ..util import format_time

        if self.mode == "full" or (self.start is None and self.end is None):
            return "" if self.kind == "file" else "Full"   # 0.6.1: ranges are for videos
        if self.saved_range is not None:
            # fast mode saved whole segments: show what the file really covers
            s, e = self.saved_range
            return f"{format_time(s)} - {format_time(e)}"
        s = format_time(self.start) if self.start is not None else "00:00"
        e = format_time(self.end) if self.end is not None else "end"
        return f"{s} - {e}"

    def speed_bps(self) -> float:
        return self.meter.speed(self.clock())

    def eta_seconds(self) -> float | None:
        """The time left from the slower average."""
        if self.state == "downloading" and self.kind == "file":
            # 0.6.1: one piece: the bytes left at the current speed
            spd = self.meter.eta_speed(self.clock())
            left = (self.size_estimate or 0) - self.bytes_done
            return left / spd if spd > 0 and left > 0 else None
        if self.state != "downloading" or not self.segments_total:
            return None
        remaining = self.segments_total - self.segments_done
        if remaining <= 0 or self.segments_done <= 0:
            return None
        spd = self.meter.eta_speed(self.clock())
        if spd <= 0:
            return None
        avg = self.bytes_done / self.segments_done
        return remaining * avg / spd


_HANDOVER_LOCK = threading.Lock()


def settle_handover(job, taken: bool) -> None:
    """Answer Firefox ONCE about a taken-over download (the
    answer is taken under a lock: a cancel and the runner may race)."""
    with _HANDOVER_LOCK:
        answer, job.on_handover = getattr(job, "on_handover", None), None
    if callable(answer):
        try:
            answer(bool(taken))
        except Exception:       # noqa: BLE001 - the link may be gone
            pass

