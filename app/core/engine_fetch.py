"""Part download and finishing (a JobEngine mixin): the segment pool and
workers, key fetch, assemble, finalize and the audio report."""

from __future__ import annotations

import errno
import logging
import os
import queue as queue_module
import shutil
import threading
import time
from contextlib import contextmanager
from pathlib import Path
import requests
from ..hls import playlist, segments, subtitles
from ..hls import size as hls_size
from ..hls.cancel import CancelToken, Cancelled
from ..hls.capture import host_of
from ..hls.fetch import EXPIRED_STATUS, ExpiredError
from ..media import assemble, contents, encoders, tools
from .speed import TokenBucket
from . import diag, size_estimate, size_record, states
from .naming import ensure_unique_path
from .naming import default_filename
from ..util import format_time, iso_639_2
from .host_limit import SHARED as HOST_LIMIT
from .job import Job, SegTask
from .engine_shared import (AudioMissingError, BadMediaError, DiskSpaceError,
    JobCancelled, MAX_ATTEMPTS, NO_SPACE, RETRY_STATUS, SectionError, space_short)

log = logging.getLogger("haulbay")
SUBTITLES_FAILED = "The subtitles could not be added; the video is saved without them."


WAITING_TO_SAVE = "Waiting to save"


class EngineFetch:
    """JobEngine methods that download the parts and finish the file."""

    def _download(self, job: Job) -> None:
        self._ensure_tmp(job)
        if job.kind == "file":
            return self._download_file(job)
        diag.fetch_begin(job)
        tasks = (job.v_tasks, job.a_tasks)      # this run's, even if a new run starts
        try:
            return self._download_parts(job)
        finally:    # once, on every way out
            diag.write(lambda: diag.fetch_line(job, *tasks, job.cancel_flag.is_set()))

    def _download_parts(self, job: Job) -> None:
        tasks = interleaved([t for t in job.v_tasks if not t.skip],
                             [t for t in job.a_tasks if not t.skip])
        if not tasks:
            if job.segments_done:
                return
            raise playlist.HlsError("Nothing left to download for this job.")
        keys: dict[str, bytes] = {}
        for t in tasks:
            if t.key and t.key.method == "AES-128" and t.key.uri and t.key.uri not in keys:
                keys[t.key.uri] = self._fetch_key(job, t.key.uri)

        # one thread per segment explodes on long playlists (thousands of
        # waiting threads); a fixed worker pool sized by the concurrency
        # setting pulls from the pending list instead. The pool is this
        # download's own: one download never shares it.
        queue: "queue_module.Queue[SegTask]" = queue_module.Queue()
        for t in tasks:
            queue.put(t)
        workers = []
        pool_size = max(1, min(len(tasks), self._pool_size(job)))
        for n in range(pool_size):
            w = threading.Thread(target=self._pool_worker,
                                 args=(job, queue, keys),
                                 daemon=True, name=f"sg-seg-{job.id}-{n}")
            workers.append(w)
            w.start()
        cancelled = False
        for w in workers:
            w.join()
            if job.cancel_flag.is_set():
                cancelled = True
        if cancelled:
            return

        missing = [t for t in tasks
                   if not os.path.exists(t.out_path) or os.path.getsize(t.out_path) == 0]
        if missing and not job.cancel_flag.is_set() and job.worker_error is None:
            raise SectionError(
                "The download stopped early: a segment kept failing "
                f"(segment {missing[0].index}). This is usually a network or site problem.")

    def _pool_size(self, job: Job | None = None) -> int:
        """Connections of this download: its queue's own value when ticked,
        else the main setting."""
        book = self.queue_book
        if job is not None and book is not None and job.queue_id:
            return book.connections(job)
        with self._settings_lock:
            return max(1, int(self._concurrency))

    def _pool_worker(self, job: Job, queue, keys: dict) -> None:
        while not job.cancel_flag.is_set():
            # a refusal from the site is final for this job: stop taking work
            # instead of hammering the site with the remaining segments
            if job.worker_error is not None:
                return
            try:
                task = queue.get_nowait()
            except queue_module.Empty:
                return
            try:
                self._seg_worker(job, task, keys)
            except Cancelled:     # cancelled while waiting for a host slot
                return
            finally:
                queue.task_done()

    def _fetch_key(self, job: Job, uri: str) -> bytes:
        # a key is tried again like a part (it failed the job at once)
        for attempt in range(MAX_ATTEMPTS):
            self._token(job).check()
            try:
                with HOST_LIMIT.slot(host_of(uri), cancel=self._token(job).check):
                    r = requests.get(uri, headers=job.capture.replay(uri), timeout=(10, 60))
                if r.status_code not in RETRY_STATUS:
                    break
                if attempt == MAX_ATTEMPTS - 1:
                    r.raise_for_status()
            except requests.RequestException:
                if attempt == MAX_ATTEMPTS - 1:
                    raise
            if self._token(job).sleep(min(8.0, 0.5 * (2 ** attempt))):
                raise Cancelled()
        if r.status_code in EXPIRED_STATUS:
            raise ExpiredError("The site refused the decryption key - the link has probably expired.")
        r.raise_for_status()
        if len(r.content) != 16:
            raise playlist.HlsError("The stream uses an unsupported key length (only AES-128 is supported).")
        return r.content

    def _seg_worker(self, job: Job, task: SegTask, keys: dict) -> None:
        if job.cancel_flag.is_set():
            return
        for attempt in range(MAX_ATTEMPTS):
            if job.cancel_flag.is_set():
                return
            try:
                self._fetch_in_slot(job, task, keys)
                with self._counters_lock:
                    job.segments_done += 1
                    done = job.segments_done
                    # the total from what is on disk now;
                    # only a change beyond the error bar, or exact
                    better, total, quality = size_estimate.update(job)
                    if better:
                        job.size_estimate, job.size_quality = total, quality
                        job.size_error = size_estimate.error(job)   # the stated range
                if better:     # the same write, so a restart finds it
                    self._history.update(job.id, segments_done=done,
                                         size_bytes=total, size_estimated=quality)
                    size_record.note_shown(job, total, quality)
                else:
                    self._history.update(job.id, segments_done=done)
                if done % 2 == 0 or done == job.segments_total:
                    self._emit(job)
                return
            except Cancelled:
                return
            except ExpiredError as e:
                if job.worker_error is None and not job.cancel_flag.is_set():
                    job.worker_error = e
                return
            except requests.RequestException as e:
                # NOTE: requests exceptions ARE OSError subclasses, so this
                # clause must come BEFORE the OSError handler below or it
                # would swallow connection errors and never retry.
                code = getattr(getattr(e, "response", None), "status_code", None)
                if job.cancel_flag.is_set():
                    return          # cancel always wins over a worker error
                if code in RETRY_STATUS or code is None:
                    diag.write(lambda e=e: diag.fetch_retry(job, task, e, code))
                    if attempt == MAX_ATTEMPTS - 1:
                        return
                    # the back-off ends at once on cancel
                    if self._token(job).sleep(min(8.0, 0.5 * (2 ** attempt))):
                        return
                    continue
                if code in EXPIRED_STATUS:
                    if job.worker_error is None:
                        job.worker_error = ExpiredError(
                            f"The site refused a stream segment ({code}) - the link has "
                            "probably expired or the session ended. "
                            "Reload the page, then click Re-detect.")
                    return
                if job.worker_error is None:
                    job.worker_error = SectionError(f"The site returned HTTP {code} for a segment.")
                return
            except (OSError, FileNotFoundError) as e:
                # the job folder may have been removed (cancel/remove/close):
                # treat as a normal cancel, not an error
                if job.cancel_flag.is_set():
                    return
                if job.worker_error is None:
                    job.worker_error = (DiskSpaceError(NO_SPACE) if e.errno == errno.ENOSPC
                                        else SectionError(
                                            "Could not write a segment "
                                            f"({e.strerror or e.__class__.__name__})."))
                return
            except Exception as e:  # keep the first real error, no traceback leaking
                if job.worker_error is None and not job.cancel_flag.is_set():
                    job.worker_error = e
                return

    def _fetch_in_slot(self, job: Job, task: SegTask, keys: dict) -> None:
        """One segment request inside a host slot. The slot is held only for
        the request (never during a back-off or a write), and a paused job
        holds none: it gives the slot back and waits for Resume."""
        while True:
            job.pause_flag.wait()
            with HOST_LIMIT.slot(host_of(task.uri), cancel=self._token(job).check):
                if job.cancel_flag.is_set():
                    raise Cancelled()
                if job.pause_flag.is_set():
                    return self._download_segment(job, task, keys)

    def _download_segment(self, job: Job, task: SegTask, keys: dict) -> None:
        key = (keys[task.key.uri]
               if task.key and task.key.method == "AES-128" else None)
        written = segments.download_segment(
            task.uri, job.capture.replay(task.uri), task.out_path,
            byte_range=task.byte_range, key=key, iv=task.iv,
            cancel=self._token(job),
            max_bytes=(segments.WHOLE_FILE_MAX_BYTES if task.whole
                       else segments.MAX_SEGMENT_BYTES),
            on_chunk=lambda n: self.on_wire(job, n))
        with self._counters_lock:
            job.bytes_done += written
            size_estimate.count_part(job, task, written)

    def on_wire(self, job: Job, n: int) -> None:
        """Bytes off the wire, per read chunk (any download thread): every
        speed limit that applies is kept (the read waits, on the cancel
        flag), then they feed the speed only; the progress counts
        finished parts. The limits run on real time, never the test clock."""
        now, wait = time.monotonic(), 0.0
        for bucket, rate in self.speed_buckets(job):
            bucket.set_rate(rate)
            wait = max(wait, bucket.take(n, now))
        job.meter.add(n, self._clock())
        end = now + wait     # review: a Pause or a Cancel ends the wait at once
        while (wait > 0 and job.pause_flag.is_set() and not job.cancel_flag.is_set()
               and (left := end - time.monotonic()) > 0):
            job.cancel_flag.wait(min(0.2, left))

    def speed_buckets(self, job: Job) -> list:
        """(bucket, bytes per second) of every limit for this download: all
        downloads, its queue's together when the queue has its own, and its
        own (the queue's value when ticked, else Settings). Rate 0: none."""
        s = self._settings
        each, out = int(s.limit_each_kib), [(self._all_bucket, int(s.limit_all_kib) * 1024)]
        book = self.queue_book
        if book is not None and job.queue_id:
            together, each = book.speed_limits(job, each)
            if together is not None:
                with self._settings_lock:
                    bucket = self._queue_buckets.setdefault(job.queue_id, TokenBucket())
                out.append((bucket, int(together) * 1024))
        out.append((job.bucket, int(each) * 1024))
        return out

    @staticmethod
    def _token(job: Job) -> CancelToken:
        """The job's cancel token (shares the job's cancel flag)."""
        return CancelToken(job.cancel_flag)

    def _assemble(self, job: Job) -> str:
        if job.kind == "file":
            return self._assemble_file(job)
        if self._on_assemble_hook is not None:
            self._on_assemble_hook(job)
        meta = job.meta
        v_files = [t.out_path for t in sorted(job.v_tasks, key=lambda t: t.index)]
        a_files = [t.out_path for t in sorted(job.a_tasks, key=lambda t: t.index)]
        if not v_files:
            raise playlist.HlsError("No segments were available for this range.")
        out_base = str(Path(job.tmp_dir) / "output")
        # Fast cut copies whole segments: trimming a stream copy cannot start
        # between keyframes, so the video would start up to a segment late
        # while the audio started on time. Only the exact (re-encoded) cut
        # may trim.
        # the exact cut only on a graphics chip; a range download
        # without one keeps its whole parts; a whole video is cut by copy
        convert, encoder = self.save_options(job)
        exact, trim, chip_note = assemble.cut_plan(job.mode, job.exact, encoder)
        if trim:
            job.saved_range = None      # the file holds the asked range itself
            trim_start = meta.get("trim_start") or 0.0
            trim_end = meta.get("trim_end")
        else:
            trim_start, trim_end = None, None
        audio_meta = None
        if a_files and job.audio_name:
            audio_meta = (iso_639_2(job.audio_lang), job.audio_name)
        try:
            vtt = self._read_subtitles(job)        # before the save lock
            with self.one_save(job), tools.error_lines() as said:
                final, note = assemble.assemble(v_files, a_files, out_base, trim_start,
                                                trim_end, exact, audio_meta,
                                                cancel=self._token(job), convert=convert,
                                                encoder=encoder or None)
                self._save_notes(job, chip_note, note)
                final = self._add_subtitles(job, final, vtt)
            diag.write(lambda: diag.save_begin(job, (
                trim_end - trim_start if trim and trim_end is not None
                else meta.get("duration") if job.saved_range is None
                else job.saved_range[1] - job.saved_range[0]), said))
        except (tools.MediaCancelled, Cancelled):
            assemble.cleanup_sidecars(out_base)
            raise JobCancelled()
        return final

    def save_options(self, job: Job) -> tuple:
        """(Convert to MP4: its queue's own value when ticked, else Settings;
        the graphics chip's encoder or None) for this save."""
        convert = bool(self._settings.convert_mp4)
        book = self.queue_book
        if book is not None and job.queue_id:
            convert = book.convert_mp4(job, convert)
        # an encoder, None (no chip) or False (the check has not finished)
        return convert, encoders.known(tools.find_tool("ffmpeg"))

    @staticmethod
    def _save_notes(job: Job, *notes) -> None:
        notes = [n for n in notes if n and n not in (job.note or "")]
        if notes:   # the run's own note (resumed, a fallback) stays in front
            job.note = " ".join(([job.note] if job.note else []) + notes)

    @contextmanager
    def one_save(self, job: Job):
        """One save at a time across all downloads; the others wait
        and say so, and a cancel ends the wait."""
        if not self._save_lock.acquire(blocking=False):
            before = job.note
            job.note = WAITING_TO_SAVE
            self._emit(job)
            try:
                while not self._save_lock.acquire(timeout=0.2):
                    if job.cancel_flag.is_set():
                        raise JobCancelled()
            finally:
                if job.note == WAITING_TO_SAVE:
                    job.note = before
        try:
            yield
        finally:
            self._save_lock.release()

    def _finalize(self, job: Job, assembled: str) -> None:
        if job.kind == "file":
            return self._finalize_file(job, assembled)
        ext = os.path.splitext(assembled)[1] or ".mp4"
        base = job.filename_base or "video"
        if job.saved_range is not None and (job.start, job.end) != job.saved_range:
            # fast cut grew the range to whole segments: name the file for what
            # was really saved, not for what was asked - but only while the
            # name is still the default one; a typed name is the user's
            if self._name_is_default(job):
                base = default_filename(job.title, job.saved_range[0],
                                        job.saved_range[1])
        size = os.path.getsize(assembled)
        # check the file BEFORE it is moved out
        # of the tmp dir, so a failure leaves no output behind (FR-007).
        # A segment that was secretly an error page leaves a file with no
        # playable video - never present that as a finished download.
        if contents.has_video(assembled) is False:
            raise BadMediaError(
                "The downloaded file has no playable video - one of the "
                "segments was probably an error page. It was removed. "
                "Try downloading again.")
        audio_note = self._audio_report(job, assembled)
        # straight into the job's folder (the user's choice or
        # the system's own folder of the category, decided by the window)
        folder = Path(job.out_dir)
        made = not folder.exists()      # a failed save removes only what it made
        try:
            folder.mkdir(parents=True, exist_ok=True)
            free = shutil.disk_usage(folder).free
            short = space_short(size, free)
            if short:
                raise DiskSpaceError(f"Not enough disk space to save the file. {short} "
                                     f"in '{folder}' or choose another folder.")
        except DiskSpaceError:
            if made:                    # review 16J: never leave a folder it made
                try:
                    folder.rmdir()
                except OSError:
                    pass
            raise
        except OSError as e:
            self._fail(job, DiskSpaceError(
                f"The output folder '{folder}' can't be written: {e.strerror or e}. "
                "Check that it exists and is writable in Settings."))
            return
        if job.cancel_flag.is_set():
            # Cancel landed while ffmpeg was finishing; nothing is
            # moved in, and the run's cancel path ends the row "cancelled"
            _remove_made(folder, made)
            raise JobCancelled()
        target, moved = "", False
        try:
            # claims the name (an empty file), then moves over the claim
            target = ensure_unique_path(str(folder / f"{base}{ext}"))
            shutil.move(assembled, target)
            moved = True
        except OSError as e:
            self._fail(job, DiskSpaceError(
                f"Could not save to '{folder}': {e.strerror or e}"))
            return
        finally:
            if target and not moved:
                try:
                    os.unlink(target)   # our claim or a partial copy
                except OSError:
                    pass
                if made:
                    try:
                        folder.rmdir()  # the folder this save made, if empty
                    except OSError:
                        pass
        assemble.cleanup_sidecars(str(Path(job.tmp_dir) / "output"))
        job.size = size
        # every field the UI reads must be set BEFORE the state flips to
        # "done" - a watcher can otherwise observe "done" without the note
        if audio_note:
            job.note = f"{job.note} {audio_note}".strip()
        # publish "done" only after history and tmp_dir are settled: a watcher
        # that polls the job state must never see done while History still
        # says merging or while the finished job still claims a work folder
        job.filename_base = Path(target).stem    # the real file name

        def settle() -> None:
            # history says done first; the folder goes before a watcher can
            # see "done" on the job (it must never still claim a work folder)
            self.links.delete(job.id)
            self._remove_tmp(job)

        job.size_quality = hls_size.REAL
        size_record.note_finish(job, size)
        if not self.transition(job, states.DONE, "finished", path=target,
                               size=job.size, size_bytes=job.size, size_estimated=0,
                               error=None, name=Path(target).stem,
                               not_converted=_mark_of(job.note),   # kept in history
                               tmp_dir="", after_store=settle):
            if job.state == states.CANCELLING:
                # the cancel won the race after the move; the saved
                # file goes (the kept parts stay for Continue)
                try:
                    os.unlink(target)
                except OSError:
                    pass
                _remove_made(folder, made)
                raise JobCancelled()
            return
        self._history.prune_success(self._settings.keep_success)
        # a re-detect that landed during the run still needs this capture
        if not job.pending_restart:
            self._scrub_capture(job)  # FR-009: nothing sensitive outlives the job
        self._emit(job)

    def _read_subtitles(self, job: Job) -> str | None:
        """The chosen track as one WebVTT file in the work folder, its cues
        from the saved file's own start; "" when it cannot be read; None when
        no track was chosen."""
        if not job.subtitle_uri:
            return None
        start, end = 0.0, None
        if job.mode != "full":
            start, end = job.saved_range or (job.start or 0.0, job.end)
        vtt = str(Path(job.tmp_dir) / "subtitles.vtt")
        try:
            subtitles.save_vtt(job.subtitle_uri, job.capture, vtt, start, end,
                               cancel=self._token(job))
            return vtt
        except Cancelled:
            raise
        except Exception as e:  # noqa: BLE001 - the video is saved; said on the row
            log.warning("job %s: the subtitles were not read (%s)", job.id,
                        e.__class__.__name__)
            return ""

    def _add_subtitles(self, job: Job, video: str, vtt: str | None) -> str:
        """The video with the chosen track inside (inside
        only). Never fails the video: a track that could not be read or
        added is said on the row; a .ts kept without it gets the mark."""
        if vtt is None:
            return video
        try:
            if not vtt:
                raise tools.MediaToolsError("the subtitles could not be read")
            out = assemble.add_subtitles(video, vtt, iso_639_2(job.subtitle_lang),
                                         cancel=self._token(job))
        except tools.MediaCancelled:
            raise
        except Exception as e:  # noqa: BLE001 - the video is saved; said on the row
            log.warning("job %s: the subtitles were not added (%s)", job.id,
                        e.__class__.__name__)
            ts = video.endswith(".ts") and not assemble.is_mark(job.note)
            with job.state_lock:
                self._save_notes(job, assemble.MARK_NO_SUBTITLES if ts else SUBTITLES_FAILED)
            return video
        # an earlier mark said "joined as they came"; this ffmpeg copy redid the file
        for mark in (assemble.MARK_FAILED, assemble.MARK_NO_FFMPEG):
            if mark in (job.note or ""):
                with job.state_lock:
                    job.note = " ".join(job.note.replace(mark, "").split())
        return out

    def _audio_report(self, job: Job, path: str) -> str:
        """What the finished file actually carries.

        (i) the stream offered audio but the file has none -> FAIL the job
            (unless the user allowed soundless files in Settings);
        (ii) an audio track much shorter than the video -> a visible warning;
        (iii) a silent track -> a visible warning.

        Returns the note to append to the job (empty when all is well). The
        existing note (a substituted quality, the full-video fallback) is
        appended to, never replaced.
        """
        had_audio = bool(getattr(job, "meta", {}).get("had_audio"))
        state = contents.probe_audio_state(path)
        diag.write(lambda: diag.save_line(job, state))
        notes: list[str] = []
        if not state.get("audio"):
            if had_audio and not getattr(self._settings, "allow_no_audio", False):
                raise AudioMissingError(
                    "The stream said it has an audio track, but the saved file has "
                    "none, so it was removed. Download it again; if it keeps "
                    "happening, switch on 'Allow files without audio' in Settings "
                    "and download the video without sound.")
            return "No audio track in this file"
        v_dur = state.get("video_duration")
        a_dur = state.get("audio_duration")
        if v_dur and a_dur and a_dur < 0.9 * v_dur:
            notes.append(
                f"the audio track is much shorter than the video "
                f"({format_time(a_dur)} of {format_time(v_dur)}) - part of the sound is missing")
        mean = contents.audio_mean_volume(path)
        if mean is not None and mean < -60:
            notes.append(f"the audio looks silent (mean volume {mean:.1f} dB)")
        return "; ".join(notes)


def interleaved(v_tasks: list, a_tasks: list) -> list:
    """Video and audio parts in media order (init parts
    first), so every track has parts on disk early and the running size
    has no track without a known part (audio waited for the whole video).
    Each track's first SAMPLES_PER_TRACK parts are a spread
    sample in anytime order (the first, the last, the middle, ...), so the
    running size rests on parts from the whole video within seconds; no
    extra request (the parts are assembled by index)."""
    def order(tasks):
        n = max(1, len(tasks))
        media = [k for k, t in enumerate(tasks) if t.track != "i"]
        rank = {media[p]: r for r, p in enumerate(
            hls_size.sample_order(len(media), hls_size.SAMPLES_PER_TRACK))}
        return [((0, 0.0) if t.track == "i" else
                 (1, rank[k] / hls_size.SAMPLES_PER_TRACK) if k in rank else (2, k / n), k, t)
                for k, t in enumerate(tasks)]
    merged = sorted(order(v_tasks) + order(a_tasks), key=lambda row: (row[0], row[1]))
    return [t for _f, _k, t in merged]


def _mark_of(note: str | None) -> str:
    """The "Not converted" mark in a save note, or ""."""
    return next((m for m in (assemble.MARK_FAILED, assemble.MARK_NO_FFMPEG,
                             assemble.MARK_NO_SUBTITLES)
                 if m in (note or "")), "")


def _remove_made(folder: Path, made: bool) -> None:
    """The folder a save made, when it is empty again."""
    if made:
        try:
            folder.rmdir()
        except OSError:
            pass
