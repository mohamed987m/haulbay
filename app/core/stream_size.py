"""The size of a stream BEFORE it is downloaded: for the extension's toolbar popup, the quality list and the
Download form. The extension computes no size; it asks the app.

Every quality is
measured by 2 REAL parts fetched whole with plain GETs (the download's own
segment function, so the bytes are the download's unit), at the same two
positions in every quality (`hls/size.measure_positions`); a separate
audio track is measured once and added; byte-range parts are exact from the
playlist. No HEAD is used for a size and a declared
rate is never a size: a quality whose parts fail has no total and says why.
After the user picks a quality only that quality refines (`refine`), in
anytime order, up to REFINE_PARTS per track or REFINE_BYTES.

`SizeService` answers on a pool of WORKERS threads (never the GUI or a
socket thread), every request inside the shared per-host cap
(core/host_limit). The measured parts are kept in ONE private folder
(`<cache>/jobs/measure-<hex>`, 0700) so the download reuses the chosen
quality's parts (`take_parts`, never fetched twice); `release` deletes a
stream's parts when its dialog closes without a download, `close` all of
them at exit, and the startup sweep removes a folder a crash left behind.
"""

from __future__ import annotations

import logging
import os
import queue
import shutil
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from ..hls import audio, fetch, planner, playlist, segments
from ..hls import size as hls_size
from ..hls import variants as hls_variants
from ..hls.cancel import Cancelled, CancelToken
from ..hls.capture import host_of
from ..hls.keys import stable_url_key
from ..platform import paths
from ..store import workdir
from . import diag, host_limit
from . import resume as core_resume

log = logging.getLogger("haulbay")

WORKERS = 5                 # parts at once, under the cap of 8
PART_TIMEOUT = (5, 15)      # connect, read: a measuring part, not a download

WHY_REFUSED = "The site refused the parts (the link may have expired)."
WHY_FAILED = "The parts could not be read."
WHY_UNREAD = "The stream could not be read."
WHY_WORDS = {"": "none", WHY_REFUSED: "refused", WHY_FAILED: "failed", WHY_UNREAD: "unread"}
QUALITY_WORDS = {hls_size.REAL: "real", hls_size.ROUGH: "rough", hls_size.SAMPLED: "sampled",
                 hls_size.MEASURED: "measured"}


def answer_line(kind: str, answer) -> str:
    """One fresh size answer, numbers and fixed words."""
    if answer is None:
        return f"diag size answer {kind}: no-answer"
    media = answer.media or {}
    parts = sum(len(pl.segments) for pl in media.values())
    measured = sum(len(t.samples) for t in (answer.sizes or {}).values())
    crypt = any(seg.key is not None and (seg.key.method or "NONE").upper() != "NONE"
                for pl in media.values() for seg in pl.segments)
    return (f"diag size answer {kind}: total={diag.mib(answer.total)} "
            f"quality={QUALITY_WORDS.get(answer.quality, 'other')} measured={measured}/{parts} "
            f"encrypted={'yes' if crypt else 'no'} why={WHY_WORDS.get(answer.why, 'other')}")


@dataclass
class StreamSize:
    total: int
    quality: int                                  # hls/size SAMPLED or MEASURED
    media: dict = field(default_factory=dict)     # track -> MediaPlaylist
    sizes: dict | None = None                     # track -> TrackSizes (measured)
    label: str = ""                               # the quality measured ("1080p60")
    why: str = ""                                 # why there is no total (hover)
    error: int = 0                                # the total's error bar
    check: dict | None = None                     # the record's diagnosis

    def replaces(self, shown: "StreamSize") -> bool:
        """A refined answer moves the shown size only beyond its error
        bar (or when it is exact); review 16I: or when it is much surer (half
        the bar or less: the 2-part answer's bar is the whole total)."""
        return hls_size.worth_showing(shown.total, self.total, self.error) or (
            bool(self.total) and self.total != shown.total and self.error * 2 <= shown.error)

    def range_total(self, start: float | None, end: float | None, full: bool) -> int | None:
        """The total for a time range (the parts the planner would take),
        each part from its nearest measured parts, by duration."""
        video = self.media.get("v")
        if video is None or video.duration is None or not self.sizes:
            return None
        try:
            t0, t1 = planner.resolve_range(video.duration, full, start, end)
        except planner.RangeError:
            return None
        total = 0
        for name, pl in self.media.items():
            sample = self.sizes.get(name)
            if not (sample and sample.samples):
                return None             # never a guess for a track
            i0, i1 = planner.segment_span(pl, t0, t1, video.duration, full)
            parts = hls_size.part_estimates(
                [seg.duration for seg in pl.segments], len(pl.segments),
                dict(zip(sample.positions, sample.samples)))
            total += round(sum(parts[i0:i1 + 1])) + (sample.init or 0)
        return total or None


@dataclass
class _Track:
    sizes: hls_size.TrackSizes
    stream: str                              # the stream it belongs to (release)
    parts: dict = field(default_factory=dict)  # position -> kept file
    keys: dict = field(default_factory=dict)   # position -> (stable key, byte range)
    why: str = ""
    fetched: int = 0                         # bytes fetched for this track
    handed: int = 0                          # bumped by take/release


class TrackStore:
    """The measured tracks of the session, by media playlist URI; one lock
    per track, so a track shared by several qualities (the audio) is
    measured once and the others wait for it."""

    def __init__(self, folder: Path | None = None, keep: bool = True):
        self._folder = folder
        self._keep = keep
        self._lock = threading.Lock()
        self._tracks: dict[str, _Track] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._closed = False

    def _dir(self) -> Path | None:
        with self._lock:
            if self._closed:
                return None          # never a new folder after close
            if self._folder is None:
                self._folder = workdir.jobs_root() / f"measure-{uuid.uuid4().hex[:8]}"
            folder = self._folder
        paths.ensure_private_dir(folder)
        return folder

    def _lock_for(self, uri: str) -> threading.Lock:
        with self._lock:
            return self._locks.setdefault(uri, threading.Lock())

    def measure(self, uri: str, pl: playlist.MediaPlaylist, capture, positions,
                *, stream: str = "", cancel=None) -> _Track:
        """Measure the given positions of one track (those not known yet);
        a copy of what is known after. A refusal ends the track's asking."""
        count = len(pl.segments)
        durations = [s.duration for s in pl.segments]
        with self._lock_for(uri):
            with self._lock:
                track = self._tracks.get(uri)
            if track is None:
                track = _Track(hls_size.TrackSizes(count=count, init=0, durations=durations),
                               stream=stream)
                if count and all(s.byte_range for s in pl.segments):
                    # exact from the playlist, no request
                    track.sizes.positions = list(range(count))
                    track.sizes.samples = [int(s.byte_range[1]) for s in pl.segments]
                    if pl.init_map and pl.init_map[1]:
                        track.sizes.init = int(pl.init_map[1][1])
                with self._lock:
                    self._tracks[uri] = track
            for p in positions:
                if track.why == WHY_REFUSED or p in track.sizes.positions or not 0 <= p < count:
                    continue
                self._fetch(track, pl, p, capture, cancel)
            with self._lock:
                return _Track(hls_size.TrackSizes(count, list(track.sizes.samples),
                                                  track.sizes.init, list(track.sizes.positions),
                                                  durations),
                              stream, dict(track.parts), dict(track.keys), track.why,
                              track.fetched)

    def _fetch(self, track: _Track, pl, p: int, capture, cancel) -> None:
        seg = pl.segments[p]
        if seg.byte_range:          # exact from the playlist (F1-R1): no request
            with self._lock:
                track.sizes.positions.append(p)
                track.sizes.samples.append(int(seg.byte_range[1]))
            return
        folder = self._dir()
        if folder is None:
            return
        path = str(folder / f"{uuid.uuid4().hex}.seg")
        with self._lock:
            handed = track.handed
        try:
            with host_limit.SHARED.slot(host_of(seg.uri), first=True,
                                        cancel=getattr(cancel, "check", None)):
                written = segments.download_segment(
                    seg.uri, capture.replay(seg.uri), path, cancel=cancel, timeout=PART_TIMEOUT)
        except Cancelled:
            raise
        except fetch.ExpiredError:
            track.why = WHY_REFUSED
            return
        except Exception as e:      # noqa: BLE001 - a failed measurement only
            log.info("a part could not be measured (%s)", type(e).__name__)
            track.why = track.why or WHY_FAILED
            return
        with self._lock:
            track.sizes.positions.append(p)
            track.sizes.samples.append(written)
            track.fetched += written
            # an encrypted part is counted, not kept: its key is fetched only
            # by a download the user started; a part that finished after its
            # track was handed over or released is not kept either
            keep = (self._keep and seg.key is None and track.handed == handed
                    and not self._closed)
            if keep:
                track.parts[p] = path
                # the place too; two parts may share a stable key
                track.keys[p] = (stable_url_key(seg.uri), (), p)
        if not keep:
            _unlink(path)

    def take(self, uris) -> dict:
        """Hand the kept parts of these tracks to a download:
        {(stable segment key, byte range, position): file}; they are no
        longer ours. A place two tracks claim is handed to neither and its files are deleted."""
        out, shared, drop = {}, set(), []
        with self._lock:
            for uri in uris:
                track = self._tracks.get(uri)
                if track is None:
                    continue
                for p, path in track.parts.items():
                    key = track.keys[p]
                    if key in out:
                        shared.add(key)
                        drop.append(path)
                    else:
                        out[key] = path
                track.parts, track.keys = {}, {}
                track.handed += 1
            drop += [out.pop(key) for key in shared]
        for path in drop:
            _unlink(path)
        return out

    def release(self, stream: str) -> None:
        """Delete the kept parts of one stream (its dialog closed)."""
        with self._lock:
            files = [path for t in self._tracks.values() if t.stream == stream
                     for path in t.parts.values()]
            for t in self._tracks.values():
                if t.stream == stream:
                    t.parts, t.keys = {}, {}
                    t.handed += 1
        for path in files:
            _unlink(path)

    def close(self) -> None:
        """At quit: delete every kept part; no part is kept after this."""
        with self._lock:
            self._closed = True
            folder, self._folder = self._folder, None
            for t in self._tracks.values():
                t.parts, t.keys = {}, {}
        if folder is not None and workdir.is_own(folder):
            shutil.rmtree(folder, ignore_errors=True)


def _unlink(path) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def _resolve(playlist_url: str, capture, variant_uri: str, audio_uri: str, cancel):
    """(video URI, video playlist, audio URI or "", audio playlist or None,
    variant or None). A given variant URI is read directly (it is seconds
    old); else the master's choice (the highest, as a download without
    a choice) and its audio (the default rendition)."""
    def get(url):
        return playlist.parse_playlist(
            fetch.fetch_playlist(url, capture.replay(url), cancel=cancel), url)

    variant = None
    video_uri = variant_uri if variant_uri and variant_uri != playlist_url else ""
    if not video_uri or not audio_uri:
        parsed = get(playlist_url)
        if isinstance(parsed, playlist.MasterPlaylist):
            variant, rule = core_resume.choose_variant(parsed, variant_uri=variant_uri,
                                                       quiet=True)
            if variant is None:
                raise playlist.HlsError("no variant")
            if not audio_uri:
                rend, _r, _w = audio.choose_variant_audio(parsed.renditions, variant,
                                                          log_choice=False)
                audio_uri = rend.uri if rend is not None else ""
            if not video_uri:
                video_uri = variant.uri
            elif rule == "closest":
                variant = None      # not named uniquely: no label rather than a wrong one
        elif not video_uri:
            video_uri = playlist_url
    video = get(video_uri)
    sound = get(audio_uri) if audio_uri else None
    if not isinstance(sound, playlist.MediaPlaylist):
        audio_uri, sound = "", None
    return video_uri, video, audio_uri, sound, variant


def measure(playlist_url: str, capture, *, variant_uri: str = "",
            audio_uri: str = "", cancel=None, store: TrackStore | None = None,
            positions=None, label: str = "") -> StreamSize | None:
    """Measure one quality: its video playlist and audio playlist, then
    2 real parts per track (`positions(count)` chooses them). None when the
    stream cannot be read at all; an answer without a total says why."""
    own = store is None
    store = store if store is not None else TrackStore(keep=False)
    choose = positions or hls_size.measure_positions
    try:
        video_uri, video, audio_uri, sound, variant = _resolve(
            playlist_url, capture, variant_uri, audio_uri, cancel)
        if not isinstance(video, playlist.MediaPlaylist) or video.duration is None:
            return None
        media = {"v": video}
        uris = {"v": video_uri}
        if sound is not None:
            media["a"], uris["a"] = sound, audio_uri
        tracks = {name: store.measure(uris[name], pl, capture, choose(len(pl.segments)),
                                      stream=playlist_url, cancel=cancel)
                  for name, pl in media.items()}
        label = label or (hls_variants.quality_label(variant) if variant is not None else "")
        return answer_of(media, tracks, label)
    except fetch.ExpiredError:
        return StreamSize(0, hls_size.ROUGH, why=WHY_REFUSED, label=label)
    except Cancelled:
        return None
    except Exception as e:     # never a traceback for a size question
        log.info("could not measure a stream (%s)", e.__class__.__name__)
        return StreamSize(0, hls_size.ROUGH, why=WHY_UNREAD, label=label)
    finally:
        if own:
            store.close()


def answer_of(media: dict, tracks: dict, label: str = "") -> StreamSize:
    """The answer from measured tracks: a total only when every track has a
    measured part (never a declared rate)."""
    sizes = {name: t.sizes for name, t in tracks.items()}
    why = next((t.why for t in tracks.values() if not t.sizes.samples), "")
    if any(not t.sizes.samples for t in tracks.values()):
        return StreamSize(0, hls_size.ROUGH, media, None, label, why or WHY_FAILED)
    answer = StreamSize(0, hls_size.SAMPLED, media, sizes, label)
    progress = {name: (0, 0, len(pl.segments), 0, {}, [s.duration for s in pl.segments])
                for name, pl in media.items()}
    total, err = hls_size.estimate(progress, sizes)
    answer.total = answer.range_total(None, None, True) or total or 0
    answer.error = err
    answer.quality = hls_size.MEASURED if err <= answer.total * hls_size.SHOWN_EXACT \
        else hls_size.SAMPLED
    return answer


class SizeService:
    """A pool of WORKERS threads answers size questions, with a cache per
    question and the session's measured tracks (TrackStore)."""

    def __init__(self, measure_fn=None, workers: int = WORKERS, folder: Path | None = None):
        self._measure = measure_fn
        self._workers = max(1, workers)
        self.store = TrackStore(folder)
        self._cache: dict[tuple, StreamSize | None] = {}
        self._lock = threading.Lock()
        self._queue: "queue.Queue[tuple]" = queue.Queue()
        self._threads: list[threading.Thread] = []
        self._checks: dict[str, dict] = {}     # stream -> F1 diagnosis

    @staticmethod
    def key(playlist_url: str, variant_uri: str = "", audio_uri: str = "") -> tuple:
        # the exact variant and audio URIs too: two qualities whose
        # URIs differ only in a parameter the stable key drops (`id=`) are
        # two answers; the popup sends neither, so its key survives re-signing
        return tuple(stable_url_key(u) if u else () for u in
                     (playlist_url, variant_uri, audio_uri)) + (variant_uri, audio_uri)

    def cached(self, key: tuple):
        """(True, answer) when this stream was measured in this session."""
        with self._lock:
            if key in self._cache:
                return True, self._cache[key]
        return False, None

    def _submit(self, job: tuple) -> None:
        with self._lock:
            self._queue.put(job)
            self._threads = [t for t in self._threads if t.is_alive()]
            if len(self._threads) < self._workers:
                t = threading.Thread(target=self._run, daemon=True, name="stream-size")
                self._threads.append(t)
                t.start()

    def request(self, playlist_url: str, capture, callback, *,
                variant_uri: str = "", audio_uri: str = "") -> None:
        """Measure (or take from the cache) and call `callback(answer)` on a
        worker thread; the answer may be None. Requests run in parallel."""
        self._submit(("measure", playlist_url, capture, callback, variant_uri, audio_uri, None))

    def refine(self, playlist_url: str, capture, callback, *, variant_uri: str = "",
               audio_uri: str = "") -> threading.Event:
        """The chosen quality only, more spread parts in anytime
        order (up to REFINE_PARTS per track or REFINE_BYTES fetched); ONE
        callback with the refined answer at the end. Set the returned event
        to stop it."""
        stop = threading.Event()
        self._submit(("refine", playlist_url, capture, callback, variant_uri, audio_uri, stop))
        return stop

    def take_parts(self, playlist_url: str, uris) -> dict:
        """The kept parts of the chosen tracks for the download; the other
        parts of the stream are deleted."""
        parts = self.store.take([u for u in uris if u])
        self.store.release(playlist_url)
        return parts

    def release(self, playlist_url: str) -> None:
        self.store.release(playlist_url)

    def check(self, playlist_url: str) -> dict | None:
        with self._lock:
            return self._checks.get(playlist_url)

    def close(self) -> None:
        self.store.close()

    def _run(self) -> None:
        while True:
            try:
                job = self._queue.get(timeout=30)
            except queue.Empty:
                with self._lock:      # never leave a queued job unserved
                    if self._queue.empty():
                        self._threads = [t for t in self._threads
                                         if t is not threading.current_thread()]
                        return
                continue
            kind, url, capture, callback, variant_uri, audio_uri, stop = job
            try:
                if kind == "refine":
                    answer = self._refine(url, capture, variant_uri, audio_uri, stop)
                    diag.write(lambda: answer_line("refine", answer))
                else:
                    answer = self._answer(url, capture, variant_uri, audio_uri)
            except Exception:
                log.exception("a size question failed")
                answer = None
            if kind == "refine":
                if answer is None or not answer.total:
                    continue
                with self._lock:     # the popup gets the same numbers
                    self._cache[self.key(url, variant_uri, audio_uri)] = answer
            try:
                callback(answer)
            except Exception:
                log.exception("a size answer could not be delivered")
            if kind == "measure" and self._measure is None:
                try:     # after the answer, never delaying it
                    self._diagnose(url, capture, answer)
                except Exception:
                    log.info("the size diagnosis failed")

    def _answer(self, url, capture, variant_uri, audio_uri):
        key = self.key(url, variant_uri, audio_uri)
        hit, answer = self.cached(key)
        if hit:
            return answer
        if self._measure is not None:
            answer = self._measure(url, capture, variant_uri=variant_uri, audio_uri=audio_uri)
        else:
            answer = measure(url, capture, variant_uri=variant_uri, audio_uri=audio_uri,
                             store=self.store)
        diag.write(lambda: answer_line("measure", answer))     # fresh, never a cache hit
        if answer is not None and not answer.total and answer.why == WHY_UNREAD:
            return answer           # a read error is not cached: the next ask tries again
        with self._lock:
            self._cache[key] = answer
        return answer

    def _diagnose(self, url, capture, answer) -> None:
        """Once per stream, the old sampler's checks on one
        measured part (headers only; never a size) for the size record."""
        if answer is None or "v" not in answer.media:
            return
        with self._lock:
            if url in self._checks:
                return
            self._checks[url] = {}
        pl = answer.media["v"]
        positions = hls_size.measure_positions(len(pl.segments))
        if not positions or pl.segments[positions[0]].byte_range:
            return
        seg = pl.segments[positions[0]]
        try:
            with host_limit.SHARED.slot(host_of(seg.uri), first=True):
                facts = fetch.part_check(seg.uri, capture.replay(seg.uri))
        except Exception:     # noqa: BLE001 - a diagnosis only
            return
        sample = (answer.sizes or {}).get("v")
        if sample is not None and positions[0] in sample.positions:
            facts["bytes"] = sample.samples[sample.positions.index(positions[0])]
        with self._lock:
            self._checks[url] = facts

    def _refine(self, url, capture, variant_uri, audio_uri, stop):
        token = CancelToken(stop)
        try:
            video_uri, video, a_uri, sound, variant = _resolve(
                url, capture, variant_uri, audio_uri, token)
        except Exception:     # noqa: BLE001 - nothing to refine
            return None
        if not isinstance(video, playlist.MediaPlaylist) or video.duration is None:
            return None
        media, uris = {"v": video}, {"v": video_uri}
        if sound is not None:
            media["a"], uris["a"] = sound, a_uri
        orders = {n: hls_size.sample_order(len(pl.segments), hls_size.REFINE_PARTS)
                  for n, pl in media.items()}
        tracks = {}
        start = {}
        try:
            for n, pl in media.items():
                tracks[n] = self.store.measure(uris[n], pl, capture, [], stream=url)
                start[n] = tracks[n].fetched
            step = 0
            while not stop.is_set() and any(step < len(o) for o in orders.values()):
                for n, pl in media.items():
                    if step < len(orders[n]):
                        tracks[n] = self.store.measure(uris[n], pl, capture, [orders[n][step]],
                                                       stream=url, cancel=token)
                step += 1
                if sum(tracks[n].fetched - start[n] for n in tracks) >= hls_size.REFINE_BYTES:
                    break
        except Cancelled:
            return None
        if stop.is_set():
            return None
        label = hls_variants.quality_label(variant) if variant is not None else ""
        return answer_of(media, tracks, label)
