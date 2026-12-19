"""The job runner (a JobEngine mixin): run a job through planning, wait
for a fresh link, the range fallback, size estimates, the resume file and
the work folder."""

from __future__ import annotations

import errno
import logging
import json
import os
import threading
from pathlib import Path
import requests
from ..hls import audio, fetch, planner, playlist
from ..hls import variants as hls_variants
from ..hls.cancel import Cancelled
from ..hls.fetch import ExpiredError
from ..util import format_time
from ..media import tools
from . import diag, size_estimate, size_record, states
from . import resume as core_resume
from ..store import workdir
from ..hls.keys import stable_url_key
from .job import Job, SegTask
from .engine_shared import (AudioMissingError, BadMediaError, DiskSpaceError,
    JobCancelled, LINK_WAITING_MESSAGE, NO_SPACE, SectionError, is_link_expired)

log = logging.getLogger("haulbay")


class EngineRun:
    """JobEngine methods that run and plan a job."""

    def _run(self, job: Job) -> None:
        try:
            job.stage = "prepare"
            self._prepare(job)
            if job.cancel_flag.is_set():
                raise JobCancelled()
            self._stage(job, states.DOWNLOADING, "planned",
                        segments_total=job.segments_total)
            job.stage = "download"
            self._download(job)
            if job.cancel_flag.is_set():
                job.worker_error = None   # cancel always wins over a worker error
                raise JobCancelled()
            self._raise_worker_error(job)
            self._stage(job, states.MERGING, "downloaded")
            job.stage = "merge"
            final = self._assemble(job)
            self._finalize(job, final)
        except (JobCancelled, Cancelled):
            if job.state == states.CANCELLING:
                self._finish_cancel(job, "user_cancel")
            else:
                # a stop without a user cancel (a superseded runner)
                log.info("job %s: runner stopped in state %s", job.id, job.state)
        except (tools.MediaToolsError, playlist.HlsError, ExpiredError, DiskSpaceError,
               AudioMissingError, ValueError) as e:
            if isinstance(e, (AudioMissingError, BadMediaError)):
                # a bad segment must never be reused by Retry
                self._drop_work_folder(job)
            if (job.retry_attempt and is_link_expired(e)
                    and not job.cancel_flag.is_set()):
                self._begin_waiting(job)
            else:
                self._fail(job, e)
        except (requests.RequestException, SectionError) as e:
            if job.stage == "download" and job.mode == "range":
                self._fallback_full(job)  # FR: full video + trim instead
                return
            if isinstance(e, requests.RequestException):
                e = SectionError(f"Network error while reaching the stream ({e.__class__.__name__}). "
                                 "Check the connection, then retry.")
            self._fail(job, e)
        except OSError as e:
            if e.errno == errno.ENOSPC:         # the save ran out of room
                self._fail(job, DiskSpaceError(NO_SPACE))
            else:
                # never the file name: it can be a home path
                log.error("unexpected job failure: %s", e.__class__.__name__)
                self._fail(job, SectionError(f"Unexpected problem: {e.__class__.__name__}: "
                                             f"{e.strerror or 'a file could not be used'}"))
        except Exception as e:  # SC-006: never surface a traceback
            log.exception("unexpected job failure")
            self._fail(job, SectionError(f"Unexpected problem: {e.__class__.__name__}: {e}"))
        finally:
            with self._threads_lock:
                mine = self._threads.get(job.id) is threading.current_thread()
            if mine:   # never the record of a runner that replaced us
                size_record.note_end(job)   # the totals a stop would lose
            # a self-restart (full-video fallback) replaced us already: never
            # drop the new runner's entry on the way out
            with self._threads_lock:
                if self._threads.get(job.id) is threading.current_thread():
                    del self._threads[job.id]
            if job.pending_restart and job.state == states.DONE:
                # a fresh link that landed during a run that then
                # finished starts nothing; its cookies go now (FR-009)
                job.pending_restart = False
                self._scrub_capture(job)
            if job.pending_restart and not job.cancel_flag.is_set():
                # a re-detect/retry arrived while we were running: run it now,
                # unless the user cancelled in the meantime; a run that
                # finished needs no second pass
                job.pending_restart = False
                if job.state == states.QUEUED:
                    self._start(job)
                elif job.state in (states.FAILED, states.NEEDS_LINK):
                    if self.transition(job, states.QUEUED, "fresh_link", error=None):
                        self._start(job)

    def _raise_worker_error(self, job: Job) -> None:
        if job.worker_error is not None:
            err = job.worker_error
            job.worker_error = None
            raise err

    def _begin_waiting(self, job: Job, reason: str = "link_expired",
                       error: str = LINK_WAITING_MESSAGE) -> None:
        """The job needs a fresh link (expired, none saved, or the user's
        Re-detect): the reason is shown and the browser is asked."""
        job.retry_attempt = False
        job.worker_error = None
        if not self.transition(job, states.NEEDS_LINK, reason,
                               error=error, note=""):
            return
        if self.waiting_callback:
            try:
                self.waiting_callback(job)
            except Exception:
                log.exception("waiting handler failed")

    def begin_waiting(self, job_id) -> bool:
        """User-initiated Re-detect: enter the same wait as an expired Retry."""
        job = self._jobs.get(job_id)
        if not job or job.state not in (states.FAILED, states.CANCELLED):
            return self._refuse(job_id, "re-detect", job)
        self._begin_waiting(job, reason="user_redetect")
        return job.state == states.NEEDS_LINK

    def stop_waiting(self, job_id, state: str = "failed",
                     error: str = "") -> bool:
        """Leave the browser-wait state without deleting the kept parts.

        Link expires are retryable: the partial folder and link file stay.
        """
        job = self._jobs.get(job_id)
        if not job or job.state != states.NEEDS_LINK:
            return self._refuse(job_id, "stop waiting", job)
        job.waiting_until = None
        reason = "user_cancel" if state == states.CANCELLED else "no_fresh_link"
        self.links.save(job, remember=bool(self._settings.remember_cookies))
        return self.transition(job, state, reason, error=error, note="")

    def _fallback_full(self, job: Job) -> None:
        if not self.has_capture(job):
            self._fail(job, ExpiredError(
                "The browser session for this page is gone. Reload the page and start "
                "the download again, or click Re-detect."
            ))
            return
        log.info("job %s: section download failed -> fallback to full + trim", job.id)
        job.fallback = True
        job.mode = "range-full"
        job.exact = True   # copy mode cannot trim reliably; trim exactly here
        job.note = ("Downloading only the chosen range kept failing, so the full video was "
                    "downloaded and the range was cut from it.")
        job.stage = "prepare"
        job.worker_error = None
        size_record.note_end(job)   # the range run ends here (its runner is replaced)
        if self.transition(job, states.QUEUED, "range_fallback", error=None,
                           mode=job.mode, exact=int(bool(job.exact))):
            self._start(job)

    def _plan(self, job: Job) -> None:
        if job.kind == "file":
            return self._plan_file(job)
        text = fetch.fetch_playlist(
            job.stream.playlist_url, job.capture.replay(job.stream.playlist_url),
            cancel=self._token(job))
        parsed = playlist.parse_playlist(text, job.stream.playlist_url)

        audio_rend = None
        master = variant = None
        rule = "none"
        selected_variant = job.stream.playlist_url
        if isinstance(parsed, playlist.MasterPlaylist):
            master = parsed
            # the ONE variant choice: the dialog's choice found again in
            # THIS master (its URIs are re-signed; hls.variants.match_variant),
            # else the typed quality label, else the highest
            variant, rule = core_resume.choose_variant(
                master, quality=job.quality, variant_uri=job.variant_uri or "",
                attrs=job.variant_attrs, index=job.variant_index)
            if variant is None:
                raise playlist.HlsError(
                    "The master playlist lists no video variants." if rule == "none"
                    else "The stream no longer lists any video. Re-detect the "
                    "video and try again.")
            if rule == "closest" and job.variant_uri:
                # never fail hard: say what was actually used
                job.note = (f"Chosen quality was not found; used "
                            f"{hls_variants.variant_label(variant)}")
            if rule in ("label", "highest"):
                job.quality = core_resume.label(variant)
            variant_uri = variant.uri
            vtext = fetch.fetch_playlist(variant_uri, job.capture.replay(variant_uri),
                                         cancel=self._token(job))
            vparsed = playlist.parse_playlist(vtext, variant_uri)
            if isinstance(vparsed, playlist.MasterPlaylist):
                raise playlist.HlsError("This playlist only points to other playlists - not supported.")
            parsed = vparsed
            selected_variant = variant_uri
            # the audio track the browser plays: match the tab's playlists by
            # stable key first, then "original", then DEFAULT, then the first
            audio_rend, audio_rule, audio_warn = audio.choose_variant_audio(
                master.renditions, variant,
                tab_playlists=job.tab_playlists, want_key=job.audio_key)
            if audio_warn:
                job.note = f"{job.note} {audio_warn}".strip()
            if audio_rend is not None:
                job.audio_name = audio_rend.name
                job.audio_lang = (audio_rend.language or "").lower()
                if job.audio_key is not None and audio_rule != "user":
                    job.note = (f"{job.note} The chosen audio track was not listed any "
                                f"more, so '{audio_rend.name}' was used.").strip()
        if not isinstance(parsed, playlist.MediaPlaylist):
            raise playlist.HlsError("The selected stream has no downloadable segments.")

        duration = parsed.duration
        if duration is None:
            raise playlist.HlsError(
                "This stream is live (it has no end marker). Recording live streams is "
                "not supported in this version yet.")
        said = job.stream.duration      # the window's (or the last plan's), diag F3
        job.stream.duration = duration

        t0, t1 = self._resolve_range(job, duration)

        streams: list[tuple[str, playlist.MediaPlaylist]] = [("v", parsed)]
        if audio_rend:
            a_text = fetch.fetch_playlist(audio_rend.uri, job.capture.replay(audio_rend.uri),
                                          cancel=self._token(job))
            a_parsed = playlist.parse_playlist(a_text, audio_rend.uri)
            if isinstance(a_parsed, playlist.MediaPlaylist):
                streams.append(("a", a_parsed))

        v_tasks: list[SegTask] = []
        a_tasks: list[SegTask] = []
        durations = {"v": [], "a": []}
        seg_total = 0
        trim_start = None
        first_start = 0.0
        for track, pl in streams:
            i0, i1 = planner.segment_span(pl, t0, t1, duration,
                                          whole=job.mode in ("range-full", "full"))
            starts = pl.segment_starts
            if track == "v":
                first_start = starts[i0]
                last_end = starts[i1] + pl.segments[i1].duration
                if job.mode in ("range", "range-full"):
                    # fast mode saves these whole segments; exact mode trims
                    job.saved_range = (first_start, last_end)
                if job.mode != "full":
                    trim_start = t0 - first_start
            if pl.init_map:
                # every track needs its own init segment (fMP4), not just video
                uri, br = pl.init_map
                tasks = v_tasks if track == "v" else a_tasks
                # an encrypted init is decrypted with its key + IV
                ikey = pl.init_key
                tasks.append(SegTask("i", -1, uri,
                                     str(Path(job.tmp_dir) / f"init-{track}.seg"),
                                     br, ikey, ikey.iv if ikey else None))
            for idx in range(i0, i1 + 1):
                seg = pl.segments[idx]
                key = seg.key
                iv = playlist.segment_iv(pl, idx)
                tasks = v_tasks if track == "v" else a_tasks
                tasks.append(SegTask(track, idx, seg.uri,
                                     str(Path(job.tmp_dir) / f"{track}{idx:08d}.seg"),
                                     seg.byte_range, key, iv,
                                     whole=len(pl.segments) == 1 and seg.byte_range is None))
            durations[track].extend(planner.span_durations(pl, (i0, i1)))
            seg_total += i1 - i0 + 1

        descriptor = planner.descriptor(
            durations=durations, variant_key=self._resume_key(selected_variant),
            audio_key=(self._resume_key(audio_rend.uri)
                       if audio_rend is not None else None),
            start=job.start, end=job.end, mode=job.mode,
            identity=core_resume.identity(master, variant, audio_rend),
            bandwidth=getattr(variant, "bandwidth", 0) or None)
        old = self._read_resume(job)
        decision = core_resume.decide(old, descriptor) if old is not None else None
        if decision is not None and not decision.matches:
            log.info("job %s: stream changed (%s), clearing the old partials",
                     job.id, " ".join(decision.reasons))
            self._clear_tmp(job)
            if not job.fallback:
                job.note = "The stream changed, starting over"
            old = None
        if old is not None:
            job.segments_done = self._mark_resumed(v_tasks, a_tasks)
            if job.segments_done:
                job.note = (f"Resumed: {job.segments_done} of {seg_total} "
                            "segments were already downloaded")
        else:
            job.segments_done = 0
        # the parts the Download window measured are this plan's parts
        job.size_reused = size_estimate.adopt(job, v_tasks, a_tasks)
        job.segments_done += job.size_reused
        # the downloaded amount starts from the kept parts (never a
        # stale count of an earlier run or session)
        kept = sum(os.path.getsize(t.out_path) for t in (*v_tasks, *a_tasks) if t.skip)
        with self._counters_lock:
            job.bytes_done = kept
        job.meter.reset()       # a new run's speed counts from its own start
        with self._kept_lock:
            self._kept.pop(job.id, None)    # the run counts from here on
        size_estimate.start(job, v_tasks, a_tasks, durations)
        size_record.begin(job, streams, durations, v_tasks, a_tasks, variant)
        start_quality = job.size_quality        # before the plan
        size_record.note_plan_start(job, job.size_estimate)
        self._plan_estimate(job, v_tasks, a_tasks, variant, durations)
        size_record.note_plan(job, v_tasks, a_tasks, start_quality)
        self._write_resume(job, descriptor)

        job.segments_total = seg_total
        job.v_tasks, job.a_tasks = v_tasks, a_tasks
        job.meta = {"duration": duration, "trim_start": trim_start,
                     "trim_end": (t1 - first_start) if (t1 is not None and job.mode != "full") else None,
                     "full": job.mode == "full",
                     "had_audio": audio_rend is not None}
        diag.write(lambda: diag.plan_line(job, master, variant, rule, streams,
                                          v_tasks, a_tasks, said))

    @staticmethod
    def _resolve_range(job: Job, duration: float):
        """The planner's clamped range, with the user-facing message."""
        try:
            return planner.resolve_range(duration, job.mode == "full",
                                         job.start, job.end)
        except planner.RangeError as e:
            if e.kind == "empty":
                raise ValueError("The chosen range is empty - the end time must "
                                 "come after the start time.")
            raise ValueError(
                "The start time is past the end of the video "
                f"(total length {format_time(duration)}).")

    def _plan_estimate(self, job: Job, v_tasks, a_tasks, variant, durations) -> None:
        """The total from the parts on disk (the Download window's measured
        parts, adopted, and kept ones; nearest parts), else the window's
        measured total. Never a declared rate x duration: without parts
        the row shows no total until the first parts arrive. Saved to the
        history row."""
        total, quality = size_estimate.current(job)
        if not total:
            if job.size_estimate:
                size_record.note_shown(job, job.size_estimate, job.size_quality)
            return
        job.size_estimate, job.size_quality = total, quality
        job.size_error = size_estimate.error(job)   # review 16I: never the window's old bar
        size_record.note_shown(job, total, quality)
        try:
            self._history.update(job.id, size_bytes=total, size_estimated=quality)
        except Exception:
            log.exception("could not record the size estimate")

    def _mark_resumed(self, *task_lists) -> int:
        done = 0
        for lst in task_lists:
            for t in lst:
                if os.path.exists(t.out_path) and os.path.getsize(t.out_path) > 0:
                    t.skip = True
                    if t.track in ("v", "a"):
                        done += 1
        return done

    @staticmethod
    def _resume_key(url: str) -> list:
        """stable_url_key as plain JSON data (tuples become lists)."""
        return json.loads(json.dumps(list(stable_url_key(url))))

    def _read_resume(self, job: Job) -> dict | None:
        return self._workdir(job).read_resume() if job.tmp_dir else None

    def _write_resume(self, job: Job, descriptor: dict) -> None:
        if job.tmp_dir and not self._workdir(job).write_resume(descriptor):
            log.warning("job %s: could not write the resume descriptor", job.id)

    def _clear_tmp(self, job: Job) -> None:
        if job.tmp_dir:
            self._workdir(job).clear()

    def _prepare(self, job: Job) -> None:
        if not self.has_capture(job):
            raise ExpiredError(
                "The captured browser session is gone. Reload the page and start the "
                "download again, or click Re-detect.")
        self._ensure_tmp(job)
        self._stage(job, states.PREPARING, "start", tmp_dir=job.tmp_dir)
        self._plan(job)

    def _ensure_tmp(self, job: Job) -> None:
        if not job.tmp_dir:
            job.tmp_dir = str(workdir.new_folder(job.id))
        try:
            self._workdir(job).ensure()
        except workdir.WorkDirError as e:
            raise DiskSpaceError(str(e))
