"""Download engine: plan, fetch segments (browser headers replayed), decrypt
AES-128, assemble, pause/resume/cancel/retry.

Privacy (FR-009): the Capture (headers/cookies/user agent) and AES key bytes
live in memory only and are scrubbed when the job leaves the active queue.
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

import requests

from ..store import settings as cfg
from ..hls.capture import Capture
from ..privacy.scrub import user_message
from . import states
from ..store.links import LinkStore
from .job import Job, settle_handover
from .speed import TokenBucket
from .engine_shared import (AudioMissingError, BadMediaError, DiskSpaceError,
                            JobCancelled, LINK_WAITING_MESSAGE, MAX_ATTEMPTS,
                            RETRY_STATUS, SectionError, is_link_expired)
from .engine_records import EngineRecords
from .engine_run import EngineRun
from .engine_fetch import EngineFetch
from .engine_file import EngineFile

log = logging.getLogger("haulbay")

# the shared names (and `requests`, which tests patch through this module)
# stay importable from here
__all__ = ["JobEngine", "requests", "AudioMissingError", "BadMediaError", "DiskSpaceError",
           "JobCancelled", "LINK_WAITING_MESSAGE", "MAX_ATTEMPTS", "RETRY_STATUS",
           "SectionError", "is_link_expired"]

# job fields a transition may set on the job besides the stored row
_JOB_FIELDS = ("error", "note", "path", "size", "tmp_dir", "segments_total")
_NOT_STORED = frozenset({"note"})   # the history table has no column for it


class JobEngine(EngineRecords, EngineRun, EngineFetch, EngineFile):
    def __init__(self, settings: cfg.Settings, history, on_event,
                 link_store: LinkStore | None = None):
        self._settings = settings
        self._history = history
        # job ids are the history PRIMARY KEY, so a new session must continue
        # after the last one instead of restarting at 1 (UNIQUE constraint).
        try:
            self._next_id = int(getattr(history, "max_id", lambda: 0)()) + 1
        except Exception:
            self._next_id = 1
        self._on_event = on_event
        self._jobs: dict[int, Job] = {}
        self._threads: dict[int, threading.Thread] = {}
        self._threads_lock = threading.Lock()
        self._settings_lock = threading.Lock()
        self._counters_lock = threading.Lock()   # segments_done / bytes_done
        self._concurrency = max(1, int(settings.concurrency))
        # the limit of all downloads together, and per queue
        self._all_bucket = TokenBucket()
        self._queue_buckets: dict[int, TokenBucket] = {}
        self._save_lock = threading.Lock()     # one save at a time
        self._clock = time.monotonic
        self._capture_lock = threading.Lock()
        self.links = link_store or LinkStore()
        self.links.capture_factory = Capture
        self.waiting_callback = None
        self._closing = False      # Quit has begun (core/lifecycle.py)
        self.quit_report = None    # set once by core.lifecycle.shutdown
        self._on_start_hook = None
        self._on_assemble_hook = None
        # job id -> (kept bytes, restored total) of stopped
        # rows, counted off the GUI thread (start_kept_scan, adopt_history)
        self._kept: dict[int, tuple[int, int | None]] = {}
        self._kept_lock = threading.Lock()
        self.kept_callback = None   # called (no arguments) when a scan ends
        self.queue_book = None      # core/queue_book.QueueBook, when the app has queues
        self.adopt_lock = threading.Lock()   # one Job per row (the queue and the window adopt)

    # ---- public API ------------------------------------------------------

    @property
    def history(self):
        """Test/UI hook: the history store this engine writes (read-only)."""
        return self._history

    @property
    def settings(self) -> cfg.Settings:
        """Test/UI hook: the settings this engine runs with (read-only)."""
        return self._settings

    @property
    def next_id(self) -> int:
        """Test hook: the id the next submitted job will get."""
        return self._next_id

    @property
    def counters_lock(self) -> threading.Lock:
        """Test hook: the lock that guards segments_done / bytes_done."""
        return self._counters_lock

    def set_clock(self, fn) -> None:
        """Test hook: replace the monotonic clock the engine measures time
        with (download speed and ETA). Wall-clock timestamps stay on
        time.time()."""
        self._clock = fn
        for job in list(self._jobs.values()):
            job.clock = fn

    def register(self, job: Job, runner: threading.Thread | None = None) -> Job:
        """Test/UI hook: put a job that already has an id into the engine
        without starting it (no history row, no runner). `runner` is recorded
        as the job's running thread."""
        job.clock = self._clock
        self._jobs[job.id] = job
        if runner is not None:
            with self._threads_lock:
                self._threads[job.id] = runner
        return job

    def unregister(self, job_id) -> Job | None:
        """Test hook: drop a registered job from the engine without any
        cleanup (the opposite of `register`)."""
        return self._jobs.pop(job_id, None)

    def runner_alive(self, job_id) -> bool:
        """Test/UI hook: True while a runner thread of this job is alive."""
        with self._threads_lock:
            runner = self._threads.get(job_id)
        return bool(runner is not None and runner.is_alive())

    def planned_tasks(self, job: Job) -> tuple[list, list]:
        """Test hook: the (video, audio) segment tasks planned for the job."""
        return (list(getattr(job, "v_tasks", [])),
                list(getattr(job, "a_tasks", [])))

    def history_row(self, job: Job) -> dict:
        """Test hook: the history row the engine writes for this job."""
        return self._row(job)

    def prepare(self, job: Job) -> None:
        """Test hook: run the prepare stage (work folder + plan) inline."""
        self._prepare(job)

    def remove_work_folder(self, job: Job) -> None:
        """Test hook: delete the job's work folder if it is this app's own."""
        self._remove_tmp(job)

    def set_test_hooks(self, *, on_start=None, on_assemble=None) -> None:
        """Test hook: callables told about each runner start (`on_start(job)`)
        and each assemble (`on_assemble(job)`) before it happens. None clears."""
        self._on_start_hook = on_start
        self._on_assemble_hook = on_assemble

    def set_concurrency(self, n: int) -> None:
        with self._settings_lock:
            self._concurrency = max(1, int(n))   # the next download started uses it

    def jobs(self) -> list[Job]:
        return sorted(self._jobs.values(), key=lambda j: j.created, reverse=True)

    def job(self, job_id) -> Job | None:
        return self._jobs.get(job_id)

    def has_capture(self, job) -> bool:
        # captures live until Remove, done or app exit - never a
        # 60-minute deadline. Persisted link files cover the restart case.
        if job is not None and job.kind == "file":
            # a file link works without a browser session; its host is
            # known from creation or the link file (never the history's
            # scrubbed address alone)
            return bool(job.capture and job.capture.origin_host and job.stream.playlist_url)
        return bool(job and job.capture and job.capture.headers)

    def shutdown(self) -> None:
        """The app is exiting: sensitive captures must not stay referenced,
        batched history progress is written."""
        if self.queue_book is not None:
            self.queue_book.close()      # its last steps run before the store closes
        for job in list(self._jobs.values()):
            self._scrub_capture(job)
        flush = getattr(self._history, "flush", None)
        if flush is not None:
            flush()

    def submit(self, job: Job, start: bool = True, paused: bool = False) -> Job:
        """A new download. It joins the main queue at the end; `start=False`
        ("Add to queue") leaves it queued without a runner for its
        queue to start, `paused` paused from the first moment."""
        if job.name_is_default is None:
            job.name_is_default = self._name_is_default(job)
        job.id = self._next_id
        self._next_id += 1
        job.clock = self._clock
        if self.queue_book is not None and job.queue_id is None:
            self.queue_book.place_new(job, by_hand=start)
        if paused:      # "by hand" until its paused step: no queue takes it first
            job.by_hand = True
        self._jobs[job.id] = job
        self._history.insert(job.id, self._row(job))
        self.links.save(job, remember=bool(self._settings.remember_cookies))
        if self._closing:
            # Quit has begun: the job is kept as cancelled, nothing starts
            job.cancel_flag.set()
            self.transition(job, states.CANCELLING, "quit")
            self.transition(job, states.CANCELLED, "quit")
            return job
        if start:
            self._start(job)
        elif self.queue_book is not None:
            if paused:      # never a user pause; now it waits for its queue
                self.transition(job, states.PAUSED, "added_paused")
                job.by_hand = False
            self.queue_book.add_waiting(job.queue_id)   # its queue may start it
        self._emit(job)
        return job

    @staticmethod
    def _refuse(job_id, action: str, job=None) -> bool:
        """A user action the job's state does not allow: one
        log line, no change. The window never offers it; this is the second
        line of defence."""
        state = job.state if job is not None else "unknown job"
        log.info("job %s: %s refused in state %s", job_id, action, state)
        return False

    def pause(self, job_id) -> bool:
        """A user pause: honoured while queued, preparing or downloading (the
        runner waits before its next stage); ffmpeg cannot be paused."""
        job = self._jobs.get(job_id)
        if not job:
            return self._refuse(job_id, "pause")
        with job.state_lock:
            if job.state not in states.PAUSABLE:
                return self._refuse(job_id, "pause", job)
            job.paused_from = job.state
            job.pause_flag.clear()
            return self.transition(job, states.PAUSED, "user_pause")

    def resume(self, job_id, by_hand: bool = True) -> bool:
        """`by_hand` False only when a queue resumes its member."""
        job = self._jobs.get(job_id)
        if not job:
            return self._refuse(job_id, "resume")
        with job.state_lock:
            if job.state != states.PAUSED:
                return self._refuse(job_id, "resume", job)
            job.by_hand = by_hand
            if by_hand:
                job.skipped = 0
            if self.runner_alive(job.id):
                back = job.paused_from or states.DOWNLOADING
                ok = self.transition(job, back, "user_resume")
                job.meter.reset()       # the pause is never counted
                job.pause_flag.set()
                return ok
            # no runner (a paused row from an earlier session): start one
            job.pause_flag.set()
            self.transition(job, states.QUEUED, "user_resume", error=None)
        self._start(job)
        return True

    def cancel(self, job_id, reason: str = "user_cancel") -> bool:
        if not self.request_cancel(job_id, reason):
            return False
        # wait for the workers to exit (bounded) BEFORE the folder is
        # removed, so no worker raises on a deleted .seg.part
        self.join_runner(job_id, timeout=5.0)
        return True

    def request_cancel(self, job_id, reason: str = "user_cancel") -> bool:
        """Flag a job cancelled without waiting for its workers. `reason` is
        the fixed word the row ends with (`queue_stopped`, `queue_removed`
        when a queue asks)."""
        job = self._jobs.get(job_id)
        if not job:
            return self._refuse(job_id, "cancel")
        with job.state_lock:
            # a save (join, trim, convert) is never cancelled: a stopped save
            # can destroy the file; only Quit stops it
            if job.state in states.RESTING or job.state in (states.CANCELLING, states.MERGING):
                return self._refuse(job_id, "cancel", job)
            # the reason first, so a runner that sees the flag
            # and winds down at once still ends with it
            job.cancel_reason = reason
            job.cancel_flag.set()
            job.pause_flag.set()
            if job.state == states.NEEDS_LINK:
                job.waiting_until, job.cancel_reason = None, ""     # no runner to tell
                return self.transition(job, states.CANCELLED, reason)
            if not self.transition(job, states.CANCELLING, reason):
                job.cancel_reason = ""
                return False
            if not self.runner_alive(job.id):
                # nothing will wind down (a paused row, or one never started)
                self._finish_cancel(job, reason)
        return True

    def join_runner(self, job_id, timeout: float) -> None:
        with self._threads_lock:
            runner = self._threads.get(job_id)
        if runner is not None and runner.is_alive() and timeout > 0:
            runner.join(timeout=timeout)

    def continue_job(self, job_id, by_hand: bool = True) -> bool:
        """Continue a kept download: try the saved link (the private
        link file after a restart); when no usable link is left, the job
        needs a link - with a reason, and the browser is asked for one. An
        expired saved link ends the same way while the run starts
        (`link_expired`). Nothing here reads the add-on's file state: the
        live connection decides."""
        job = self._jobs.get(job_id)
        if not job or self._closing:
            return self._refuse(job_id, "continue", job)
        if job.state not in (states.FAILED, states.CANCELLED):
            # a running, paused, waiting or finished job is not continued
            return self._refuse(job_id, "continue", job)
        job.by_hand = by_hand      # False only when its queue continues it
        if by_hand:
            job.skipped = 0
        if not self.has_capture(job):
            # use the private link file, with no arbitrary time
            # limit. Only an explicit age cleanup removes it.
            self.links.apply(job)
        if not self.has_capture(job):
            has_link = self.links.exists(job_id)
            error = ("No saved link is left for this download. Open the video "
                     "page and press play: it continues with the fresh link."
                     if not has_link else
                     "The saved link has no usable headers. Open the video page "
                     "and press play: it continues with the fresh link.")
            if states.allowed(job.state, states.NEEDS_LINK):
                self._begin_waiting(job, reason="no_link", error=error)
                return True
            return self._refuse(job_id, "continue", job)
        return self.rebind(job_id, reason="continue", saved_link=True)

    def start_over(self, job_id) -> bool:
        """Explicit Start over: the kept parts are deleted (once the old
        runner is dead), then the job runs again with its link."""
        return self.rebind(job_id, start_over=True, reason="start_over")

    def dismiss(self, job_id) -> bool:
        job = self._jobs.pop(job_id, None)
        if job is None:
            return self._refuse(job_id, "remove")
        job.cancel_flag.set()
        job.pause_flag.set()
        with self._threads_lock:
            runner = self._threads.get(job.id)
        if runner is not None and runner.is_alive():
            runner.join(timeout=5.0)
        self._remove_tmp(job)
        job.tmp_dir = ""
        self._scrub_capture(job)
        self.links.delete(job.id)
        if self.queue_book is not None:
            self.queue_book.removed(job.queue_id)
        return True

    # ---- quit (core/lifecycle.py drives these) -------------------------------

    def refuse_new_work(self) -> None:
        """Quit has begun: no new runner starts from now on."""
        self._closing = True

    @property
    def closing(self) -> bool:
        return self._closing

    def quit_jobs(self, reason: str = "quit") -> int:
        """Write every job that is not resting as cancelled NOW (store
        first), then signal every cancel token. Paused jobs too: their
        runner ends with the app. Returns how many jobs were
        written as cancelled."""
        self.refuse_new_work()
        n = 0
        for job in list(self._jobs.values()):
            with job.state_lock:
                job.pending_restart = False
                if job.state in states.RUNNING or job.state == states.PAUSED:
                    self.transition(job, states.CANCELLING, reason)
                if job.state in (states.CANCELLING, states.NEEDS_LINK):
                    job.waiting_until = None
                    if self.transition(job, states.CANCELLED, reason,
                                       tmp_dir=job.tmp_dir):
                        n += 1
        flush = getattr(self._history, "flush", None)
        if flush is not None:
            flush()
        for job in list(self._jobs.values()):
            if job.state == states.CANCELLED or self.runner_alive(job.id):
                job.cancel_flag.set()
                job.pause_flag.set()
        return n

    def join_all(self, deadline_at: float, clock=time.monotonic) -> int:
        """Join every runner against one shared deadline; returns how many
        are still alive when it has passed (they are daemon threads)."""
        with self._threads_lock:
            runners = list(self._threads.values())
        for runner in runners:
            left = deadline_at - clock()
            if left <= 0:
                break
            runner.join(timeout=left)
        return sum(1 for r in runners if r.is_alive())

    def transition(self, job: Job, new: str, reason: str, *,
                   after_store=None, **fields) -> bool:
        """The ONLY writer of `job.state`.

        Under the job's lock: check the table (an illegal move is logged as
        an error and refused, the job is left as it was), write the store
        row, then the in-memory job, one INFO line `job <id>: <old> -> <new>
        (<reason>)` (`reason` is a fixed word, never a URL or title), and
        one event. `fields` go to the store row; the ones the job carries
        (error, note, path, size, tmp_dir, segments_total) are set on it too.
        `after_store` runs between the store write and the in-memory change.
        """
        with job.state_lock:
            old = job.state
            if not states.allowed(old, new):
                # after Quit a late runner result is expected, not a bug
                level = logging.INFO if self._closing else logging.ERROR
                log.log(level, "job %s: refused %s -> %s (%s)", job.id, old, new, reason)
                return False
            try:
                self._history.update(job.id, new, reason=reason,
                                     **{k: v for k, v in fields.items()
                                        if k not in _NOT_STORED})
            except Exception:
                log.exception("job %s: could not record %s in history", job.id, new)
            if after_store is not None:
                after_store()
            for key in _JOB_FIELDS:
                if key in fields:
                    value = fields[key]
                    if value is None:
                        value = 0 if key in ("size", "segments_total") else ""
                    setattr(job, key, value)
            job.reason = reason
            job.state = new
            job.state_seq += 1
            seq = job.state_seq
            log.info("job %s: %s -> %s (%s)", job.id, old, new, reason)
        if new not in (states.QUEUED, states.PREPARING):
            # a taken-over download not answered by its
            # first request (cancelled, paused, failed while queued): Firefox
            # resumes its own copy
            settle_handover(job, False)
        self._emit(job)
        if self.queue_book is not None:
            self.queue_book.changed(job, old, new, reason, seq)
        return True

    def _stage(self, job: Job, new: str, reason: str, **fields) -> None:
        """The runner moves to its next stage: it waits while the user has
        the job paused (a pause is never overwritten) and stops on cancel."""
        while True:
            if job.cancel_flag.is_set():
                raise JobCancelled()
            with job.state_lock:
                if job.state != states.PAUSED:
                    if not self.transition(job, new, reason, **fields):
                        raise JobCancelled() if job.cancel_flag.is_set() else \
                            SectionError(f"Unexpected state {job.state} before {new}.")
                    return
            job.pause_flag.wait(0.25)

    def _finish_cancel(self, job: Job, reason: str) -> None:
        """cancelling -> cancelled; parts are kept unless cleanup is at 0 h."""
        # a cancelled job is never revived by a pending re-detect
        job.pending_restart = False
        if reason == "user_cancel" and job.cancel_reason:
            reason = job.cancel_reason      # the word the cancel was asked with
        job.cancel_reason = ""
        self._retain_partials(job)
        self.transition(job, states.CANCELLED, reason, tmp_dir=job.tmp_dir)

    def _emit(self, job: Job) -> None:
        prev = getattr(job, "last_emitted_state", None)
        if prev is not None and prev != job.state:
            job.last_attempt = time.time()
        job.last_emitted_state = job.state
        try:
            self._on_event(job)
        except Exception:
            log.exception("event handler failed")

    def start_runner(self, job: Job) -> None:
        """Start a runner for a job that is queued without one (its queue's
        turn, or Start now)."""
        self._start(job)

    def _start(self, job: Job) -> None:
        # one runner per job: a second start (re-detect, retry) while another
        # thread still runs this job would race with it over the job's tmp
        # directory and surface as "FileExistsError ... /jobs/<id>-<uuid>".
        # Restarting from the job's own runner (full-video fallback) is fine.
        if self._closing:
            log.info("job %s: not started, the app is quitting", job.id)
            return
        if self._on_start_hook is not None:
            self._on_start_hook(job)
        current = threading.current_thread()
        with self._threads_lock:
            existing = self._threads.get(job.id)
            if (existing is not None and existing.is_alive()
                    and existing is not current):
                log.info("job %s is still running; not starting another runner",
                         job.id)
                return
            t = threading.Thread(target=self._run, args=(job,), daemon=True,
                                 name=f"job-{job.id}")
            self._threads[job.id] = t
        t.start()

    def _remove_tmp(self, job: Job) -> bool:
        # only ever this app's own jobs/ folders, never under a live runner
        self._drop_file_part(job)       # a file job's part
        if not job.tmp_dir:
            return False
        return self._workdir(job).delete()

    def _drop_work_folder(self, job: Job) -> None:
        """Delete the kept parts but keep the job and its saved link."""
        self._remove_tmp(job)
        job.tmp_dir = ""
        job.segments_done = 0

    def _cleanup_hours(self) -> int | None:
        """None: nothing automatic deletes kept parts (the default); else the
        age limit in hours (0 = delete them when the job stops)."""
        try:
            return self._settings.cleanup_hours()
        except Exception:
            return None

    def _delete_parts_on_stop(self) -> bool:
        return self._cleanup_hours() == 0

    def _retain_partials(self, job: Job) -> None:
        """Cancel/failure: keep the folder and capture for a later resume."""
        if not self._delete_parts_on_stop():
            return  # the capture stays until done/Remove/exit
        self._remove_tmp(job)
        job.tmp_dir = ""
        self.links.delete(job.id)
        if job.capture and not job.pending_restart:
            self._scrub_capture(job)

    def _scrub_capture(self, job: Job) -> None:
        with self._capture_lock:
            if job.capture:
                job.capture.scrub()

    def _fail(self, job: Job, exc: BaseException, prefix: str = "") -> None:
        # keep the folder + in-memory capture (for Retry/Re-detect)
        # unless the user asked for the old delete-on-failure behaviour.
        error = user_message(f"{prefix}{exc}".strip())     # scrubbed for the row too
        if job.cancel_flag.is_set() and job.state == states.CANCELLING:
            # cancel always beats a worker error
            self._finish_cancel(job, "user_cancel")
            return
        self._retain_partials(job)      # BEFORE the failed state is published
        tmp = job.tmp_dir if job.tmp_dir and Path(job.tmp_dir).is_dir() else ""
        if self.transition(job, states.FAILED, "error", error=error, tmp_dir=tmp):
            log.warning("job %s failed: %s", job.id, job.error)



