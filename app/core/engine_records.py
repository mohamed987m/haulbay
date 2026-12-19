"""The engine's records (a JobEngine mixin): a fresh link for a kept job,
history adoption, kept parts, startup recovery and the work-folder sweep,
remove/discard and the history row."""

from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path
from ..hls import audio, fetch, planner, playlist
from ..hls import size as hls_size
from ..hls import variants as hls_variants
from ..hls.capture import Capture
from ..media import assemble
from . import categories, recovery, size_restore, states
from . import resume as core_resume
from ..store import workdir
from ..privacy.scrub import scrub_url
from .resume import ResumeInspection
from .naming import default_filename, safe_basename
from ..hls.keys import stable_url_key
from .job import Job, StreamInfo, settle_handover

log = logging.getLogger("haulbay")


class EngineRecords:
    """JobEngine methods for history, kept parts, recovery and fresh links."""

    def rebind(self, job_id, capture: Capture | None = None, *,
               playlist_url: str | None = None, page_url: str | None = None,
               name: str | None = None, start_over: bool = False,
               wait: float = 5.0, reason: str = "fresh_link",
               saved_link: bool = False) -> bool:
        """The ONE entry that continues a kept job (replaces retry,
        apply_resume, resume_same_video, resolve_redetect).

        Takes the fresh capture/URLs and the confirmed name, then queues the
        same job id. A job whose runner still works gets the capture handed
        over (the runner reads job.capture on every fetch; a failed run is
        restarted with it). Otherwise the old runner must be dead first: it
        is waited for up to `wait` seconds, and while it lives nothing - the
        folder least of all - is touched and False is returned.
        `saved_link`: an expired link makes the job need a
        new one instead of failing."""
        job = self._jobs.get(job_id)
        if not job or self._closing:
            return False
        if capture is not None:
            job.capture = capture
        if playlist_url:
            job.stream.playlist_url = playlist_url
        if page_url:
            job.stream.page_url = page_url
        if name:
            clean = safe_basename(name)
            if clean and clean != job.filename_base:
                job.filename_base = clean
                job.name_is_default = None      # the one rule (a 0.6.x range name too)
                job.name_is_default = self._name_is_default(job)
        self.links.save(job, remember=bool(self._settings.remember_cookies))
        with job.state_lock:
            if (not start_over and job.state in states.RUNNING | {states.PAUSED}
                    and self.runner_alive(job.id)):
                job.pending_restart = True
                log.info("job %s: fresh link handed to the running download", job.id)
                self._emit(job)
                return True
        if self.runner_alive(job.id):
            self.join_runner(job.id, wait)
        if self.runner_alive(job.id):
            log.info("job %s: not continued yet, the old run is still stopping",
                     job.id)
            return False
        if not states.allowed(job.state, states.QUEUED):
            log.info("job %s: not continued in state %s", job.id, job.state)
            self._emit(job)
            return False
        if start_over:
            self._drop_work_folder(job)
            if job.mode == "range-full":
                job.mode = "range" if job.start is not None else "full"
        job.cancel_flag.clear()
        job.worker_error = None
        job.fallback = False
        job.pending_restart = False
        job.retry_attempt = bool(saved_link)
        job.waiting_until = None
        job.note = ""
        job.stage = "prepare"
        job.pause_flag.set()
        if self.transition(job, states.QUEUED, reason, error=None,
                           name=job.filename_base,
                           name_is_default=self._name_is_default(job),
                           tmp_dir=job.tmp_dir):
            self._start(job)
            return True
        return False

    def inspect_resume(self, job: Job, capture: Capture,
                       stream_url: str) -> ResumeInspection:
        """Compare a fresh playlist with the kept resume descriptor.

        Read-only: the job is not changed and no folder is touched. Raises the
        normal HLS/network errors when the new link cannot be read.
        """
        text = fetch.fetch_playlist(stream_url, capture.replay(stream_url))
        parsed = playlist.parse_playlist(text, stream_url)
        audio_rend = None
        master = variant = None
        selected_variant = stream_url
        quality = job.quality
        if isinstance(parsed, playlist.MasterPlaylist):
            master = parsed
            # the same choice as a fresh start
            variant, rule = core_resume.choose_variant(
                master, quality=job.quality, variant_uri=job.variant_uri or "",
                attrs=job.variant_attrs, index=job.variant_index)
            if variant is None:
                raise playlist.HlsError(
                    "The new page no longer lists a video stream.")
            vtext = fetch.fetch_playlist(variant.uri,
                                       capture.replay(variant.uri))
            vparsed = playlist.parse_playlist(vtext, variant.uri)
            if isinstance(vparsed, playlist.MasterPlaylist):
                raise playlist.HlsError(
                    "This playlist only points to other playlists - not supported.")
            parsed = vparsed
            selected_variant = variant.uri
            quality = (core_resume.label(variant) if rule in ("label", "highest")
                       else hls_variants.variant_label(variant))
            audio_rend, _rule, _warn = audio.choose_variant_audio(
                master.renditions, variant,
                tab_playlists=job.tab_playlists, want_key=job.audio_key)
        duration = parsed.duration
        if duration is None or not parsed.segments:
            raise playlist.HlsError("This stream is live or empty; it cannot be resumed.")
        # the SAME planner as _plan, so a kept download is compared with
        # exactly what a download of this link would fetch
        t0, t1 = self._resolve_range(job, duration)
        whole = job.mode in ("range-full", "full")
        durations = planner.span_durations(
            parsed, planner.segment_span(parsed, t0, t1, duration, whole))
        audio_durations: list[float] = []
        audio_uri = None
        if audio_rend is not None:
            audio_uri = audio_rend.uri
            atext = fetch.fetch_playlist(audio_uri, capture.replay(audio_uri))
            aparsed = playlist.parse_playlist(atext, audio_uri)
            if isinstance(aparsed, playlist.MediaPlaylist):
                audio_durations = planner.span_durations(
                    aparsed, planner.segment_span(aparsed, t0, t1, duration, whole))
        descriptor = planner.descriptor(
            durations={"v": durations, "a": audio_durations},
            variant_key=self._resume_key(selected_variant),
            audio_key=self._resume_key(audio_uri) if audio_uri else None,
            start=job.start, end=job.end, mode=job.mode,
            identity=core_resume.identity(master, variant, audio_rend))
        old = self._read_resume(job)
        decision = core_resume.decide(old, descriptor)
        matches, reasons = decision.matches, list(decision.reasons)
        old_count = int((old or {}).get("segment_count") or 0)
        return ResumeInspection(
            matches=matches, reasons=reasons, quality=quality or "",
            duration=duration, segment_count=descriptor["segment_count"],
            old_segment_count=old_count,
            new_key=stable_url_key(stream_url)[-1] if stream_url else "",
            old_key=stable_url_key(job.stream.playlist_url)[-1]
            if job.stream.playlist_url else "",
        )

    def adopt_history(self, row: dict) -> Job:
        """Recreate a live job from an earlier session's history row.

        A kept failed/cancelled row can be re-detected without a
        fresh download dialog. The capture is empty until the extension sends
        it; no resume logic changes here.
        """
        with self.adopt_lock:      # the queue's worker and the window may adopt one row
            return self._adopt_row(row)

    def _adopt_row(self, row: dict) -> Job:
        jid = row.get("id")
        existing = self._jobs.get(jid)
        if existing is not None:
            return existing
        path = row.get("path") or ""
        if path:
            out_dir = str(Path(path).parent)
            filename_base = row.get("name") or Path(path).stem
        else:
            # a file row keeps its own category's folder
            out_dir = self._settings.folder_for(
                categories.category(row.get("name") or "") if row.get("kind", "hls") == "file" else "Video")
            filename_base = row.get("name") or row.get("title") or "video"
        stream = StreamInfo(
            playlist_url=row.get("stream_url") or "",
            is_master=bool(row.get("quality")),
            page_url=row.get("page_url") or "",
            page_title=row.get("title") or "",
        )
        job = Job(
            stream=stream, capture=Capture(),
            mode=row.get("mode") or "full",
            start=row.get("start"), end=row.get("end"),
            exact=bool(row.get("exact")), quality=row.get("quality") or "",
            title=row.get("title") or "video", filename_base=filename_base,
            out_dir=out_dir, id=jid, state=self._adopted_state(row),
            error=row.get("error") or "", path=path,
            size=row.get("size") or 0, tmp_dir=row.get("tmp_dir") or "",
            segments_total=row.get("segments_total") or 0,
            segments_done=row.get("segments_done") or 0,
            kind="file" if row.get("kind", "hls") == "file" else "hls",
            queue_id=row.get("queue_id"), queue_pos=row.get("queue_pos"),
            reason=row.get("reason") or "",
        )
        if row.get("name_is_default") is not None:
            job.name_is_default = bool(row.get("name_is_default"))
        if row.get("identity_page") or row.get("identity_stream"):
            from ..identity import Identity

            job.identity = Identity(row.get("identity_page"),
                                    row.get("identity_stream"),
                                    row.get("identity_duration"),
                                    row.get("identity_quality"),
                                    row.get("identity_audio"),
                                    row.get("identity_content"))
        # the kept bytes and the total come from the startup
        # scan, or are counted now in the background (never on the GUI
        # thread); the saved estimate is there at once
        job.size_estimate = size_restore.restore_total(row, None, 0)
        if job.size_estimate:     # how good the saved total is
            job.size_quality = int(row.get("size_estimated") or hls_size.ROUGH)
        info = self.kept_info(jid)
        if info is not None:
            self._apply_kept(job, info)
        else:
            threading.Thread(target=self._count_kept, args=(job, row),
                             name=f"kept-{jid}", daemon=True).start()
        self.links.apply(job)
        job.clock = self._clock
        self._jobs[jid] = job
        return job

    def kept_info(self, job_id) -> tuple[int, int | None] | None:
        """(kept bytes on disk, total estimate) of a stopped row, once
        counted; None before."""
        with self._kept_lock:
            return self._kept.get(job_id)

    def _kept_of_row(self, row: dict) -> tuple[int, int | None]:
        folder = workdir.WorkDir(row.get("tmp_dir") or "")
        kept = folder.kept_bytes() if row.get("tmp_dir") else 0
        resume = folder.read_resume() if row.get("tmp_dir") else None
        return kept, size_restore.restore_total(row, resume, kept)

    def _apply_kept(self, job: Job, info: tuple[int, int | None]) -> None:
        kept, total = info
        with self._counters_lock:
            if job.state in states.RUNNING:
                return       # its run counts from the kept parts itself
            job.bytes_done = kept
        if not job.size_estimate and total:
            job.size_estimate = total
            job.size_quality = hls_size.ROUGH

    def _count_kept(self, job: Job, row: dict) -> None:
        try:
            info = self._kept_of_row(row)
        except Exception:
            log.exception("job %s: could not count the kept parts", job.id)
            return
        with self._kept_lock:
            self._kept[job.id] = info
        self._apply_kept(job, info)
        self._on_event(job)

    def start_kept_scan(self) -> threading.Thread:
        """Count the kept parts of every stopped row once, in the background,
        then call `kept_callback` (the History tab redraws)."""
        def scan():
            try:
                rows = self._history.recent(1_000_000)
            except Exception:
                rows = []
            for row in rows:
                if states.normalise(row.get("state")) not in (
                        states.CANCELLED, states.FAILED, states.PAUSED):
                    continue
                try:
                    info = self._kept_of_row(row)
                except Exception:
                    log.exception("could not count kept parts of row %s", row.get("id"))
                    continue
                with self._kept_lock:
                    self._kept.setdefault(row["id"], info)
            if self.kept_callback is not None:
                try:
                    self.kept_callback()
                except Exception:    # the window may be gone already (quit)
                    log.debug("kept-scan callback failed", exc_info=True)
        runner = threading.Thread(target=scan, name="kept-scan", daemon=True)
        runner.start()
        return runner

    @staticmethod
    def _adopted_state(row: dict) -> str:
        """An earlier session's row keeps its resting state; a row still
        marked as running has no runner here, so it counts as failed until
        startup recovery reconciles it."""
        state = states.normalise(row.get("state"))
        if state in (states.PAUSED, states.CANCELLED, states.FAILED,
                     states.DONE, states.NEEDS_LINK):
            return state
        return states.FAILED

    def note_converted(self, job_id, new_path: str) -> None:
        """A saved .ts was converted later; the
        row points to the new file and its "Not converted" mark is gone."""
        size = os.path.getsize(new_path)
        name = Path(new_path).stem
        self._history.update(job_id, path=new_path, size=size, size_bytes=size,
                             name=name, not_converted="")
        job = self._jobs.get(job_id)
        if job is not None:
            with job.state_lock:      # transition() writes these under it too
                job.path, job.size, job.filename_base = new_path, size, name
                if assemble.is_mark(job.note):
                    job.note = job.note.split(assemble.NOT_CONVERTED, 1)[0].strip()
            self._emit(job)

    def note_not_converted(self, job_id, reason: str) -> None:
        """Convert to MP4 kept the original (its MP4
        came out too big); the row carries the mark, so the next Convert to
        MP4 warns first."""
        mark = f"{assemble.NOT_CONVERTED}: {reason}"
        self._history.update(job_id, not_converted=mark)
        job = self._jobs.get(job_id)
        if job is not None:
            with job.state_lock:
                note = job.note or ""
                if assemble.is_mark(note):
                    note = note.split(assemble.NOT_CONVERTED, 1)[0].strip()
                job.note = f"{note} {mark}".strip()
            self._emit(job)

    def remove_history(self, row: dict) -> None:
        """Delete an earlier session's row and only this app's kept folder."""
        jid = row.get("id")
        job = self._jobs.pop(jid, None)
        if job is not None:
            job.cancel_flag.set()
            job.pause_flag.set()
            with self._threads_lock:
                runner = self._threads.get(jid)
            if runner is not None and runner.is_alive():
                runner.join(timeout=5.0)
            self._scrub_capture(job)
            self._drop_file_part(job)           # Remove deletes a file job's part
        else:
            self._drop_row_part(row)
        if self.queue_book is not None and row.get("queue_id"):
            self.queue_book.removed(row.get("queue_id"))
        tmp = row.get("tmp_dir") or ""
        if tmp:
            workdir.WorkDir(tmp, lambda: self._runner_busy(jid)).delete()
        self.links.delete(jid)
        self._history.delete(jid)

    def recover_interrupted(self) -> int:
        """Startup recovery (core/recovery.py): rows left
        running or paused become cancelled (reason `recovered`, parts kept);
        then the saved links and work folders are swept - not in a
        start whose database was moved aside. Returns how many rows
        were reconciled."""
        paused: list = []
        n = recovery.recover_rows(self._history, restarted=paused)
        for jid in paused:          # its link file is as young as its parts
            if self.links.exists(jid):
                recovery.restart_age(self.links.path(jid))
        if not recovery.may_sweep(self._history):
            return n
        try:
            self.links.sweep(self._history.recent(100000),
                             self._cleanup_hours())
        except Exception:
            log.exception("could not sweep saved links")
        self._sweep_job_folders()
        return n

    def _sweep_job_folders(self) -> None:
        """Startup cleanup of leftover jobs/<id>-* folders (store/workdir):
        orphaned and done ones always; unfinished ones, and then their
        cancelled/failed rows and link files, only when automatic cleanup is
        switched on and they are older than partials_keep_hours."""
        try:
            rows = self._history.recent(1_000_000)
        except Exception:
            rows = []
        hours = self._cleanup_hours()
        for row_id in workdir.sweep(rows, hours,
                                    runner_alive=self._runner_busy):
            try:
                self._history.update(row_id, tmp_dir="")
            except Exception:
                log.exception("could not clear deleted tmp_dir")
        if hours is None:
            return
        cutoff = time.time() - hours * 3600
        for row in rows:
            if (row.get("state") or "") not in ("failed", "cancelled"):
                continue
            last = row.get("last_attempt") or row.get("updated") or row.get("created") or 0
            if hours > 0 and last >= cutoff:
                continue
            if self._runner_busy(row["id"]) or row["id"] in self._jobs:
                continue
            tmp = row.get("tmp_dir") or ""
            if tmp:
                workdir.WorkDir(tmp).delete()
            self._drop_row_part(row)            # and a file job's part
            self.links.delete(row["id"])
            try:
                self._history.delete(row["id"])
            except Exception:
                log.exception("could not clean an old unfinished row")

    def _drop_row_part(self, row: dict) -> None:
        """The .part of an earlier session's unfinished file row."""
        if row.get("kind", "hls") != "file" or states.normalise(row.get("state")) == states.DONE:
            return
        if row.get("id") in self._jobs:
            return self._drop_file_part(self._jobs[row["id"]])
        job = self._adopt_row(row)              # where its part is
        self._jobs.pop(job.id, None)
        self._drop_file_part(job)

    def _runner_busy(self, job_id) -> bool:
        """A runner of this job is alive and it is not the calling thread
        (a runner may always delete its own folder)."""
        with self._threads_lock:
            runner = self._threads.get(job_id)
        return bool(runner is not None and runner.is_alive()
                    and runner is not threading.current_thread())

    def _workdir(self, job: Job) -> workdir.WorkDir:
        return workdir.WorkDir(job.tmp_dir, lambda: self._runner_busy(job.id))

    def remove(self, job_id) -> None:
        job = self._jobs.get(job_id)
        if job is not None:
            settle_handover(job, False)     # Firefox keeps its copy
        self.links.delete(job_id)
        self.dismiss(job_id)
        self._history.delete(job_id)

    def _row(self, job: Job) -> dict:
        return {
            "title": job.title, "kind": job.kind,
            "page_url": scrub_url(job.stream.page_url),
            "stream_url": scrub_url(job.stream.playlist_url),
            "quality": job.quality, "mode": job.mode,
            "start": job.start, "end": job.end, "exact": int(bool(job.exact)),
            "state": job.state, "path": job.path, "size": job.size,
            "tmp_dir": job.tmp_dir, "segments_total": job.segments_total,
            "segments_done": job.segments_done, "error": None,
            "name": job.filename_base or job.title,
            "name_is_default": self._name_is_default(job),
            "identity_page": getattr(job.identity, "page_hash", None),
            "identity_stream": getattr(job.identity, "stream_hash", None),
            "identity_duration": getattr(job.identity, "duration", None),
            "identity_quality": getattr(job.identity, "quality", None),
            "identity_audio": getattr(job.identity, "audio", None),
            "identity_content": getattr(job.identity, "content", None),
            "queue_id": job.queue_id, "queue_pos": job.queue_pos,
            # the real size once there is one, else the estimate
            "size_bytes": job.size or job.size_estimate,
            "size_estimated": (None if not (job.size or job.size_estimate)
                               else 0 if job.size
                               else (job.size_quality or hls_size.ROUGH)),
        }

    @staticmethod
    def _name_is_default(job: Job) -> bool:
        """Computed once (submit, adopt); afterwards `job.name_is_default`."""
        if job.name_is_default is not None:
            return bool(job.name_is_default)
        base = job.filename_base
        plain = default_filename(job.title, None, None)
        return (not base or base == default_filename(job.title, job.start, job.end)
                or base == plain
                # the dialog's range form of the default ("Title [12-41]")
                or (base.startswith(plain + " [") and base.endswith("]")))
