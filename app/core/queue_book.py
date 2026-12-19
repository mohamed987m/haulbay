"""The queues at run time.

`QueueBook` owns the queues and their running/stopped status, and applies
the pure rules of `core/queues.py`. Everything it does runs on ONE worker
thread (`haulbay-queue`): the engine's `transition` only drops an event in
its inbox, so no job lock is ever held while another job is started, and
the public methods return at once. Tests call `settle()` to wait until the
inbox is empty.

It never changes a job's state itself: it asks the engine (`start_runner`,
`resume`, `continue_job`, `request_cancel`), whose `transition` stays the
only writer. It never opens a page or asks the browser for a link.
"""

from __future__ import annotations

import logging
import queue as queue_module
import threading
import time

from . import queues, retry, states
from .queues import MAIN, Member, Queue
from .speed import clean_limit

log = logging.getLogger("haulbay")

WAITS_FOR_QUEUE = "Retry waits until its queue starts"


class QueueBook:
    def __init__(self, engine, history, settings):
        self._engine = engine
        self._history = history
        self._settings = settings
        self._queues: dict[int, Queue] = {}
        for row in history.queue_rows():
            q = Queue(**{k: row[k] for k in Queue.__dataclass_fields__ if k in row})
            q.enabled, q.repeat, q.remember = bool(q.enabled), bool(q.repeat), bool(q.remember)
            q.convert_mp4 = None if q.convert_mp4 is None else bool(q.convert_mp4)
            self._queues[q.id] = q
        self._running: set[int] = set()        # never stored: all stopped at launch
        self._waiting: set[int] = set()        # stopped rows Start queue continues
        # failed members moved to the end after their retries (memory only);
        # failing again there gives up
        self._moved: set[int] = set()
        self._run_counts: dict[int, list[int]] = {}   # queue -> [saved, failed]
        # callables(queue, saved, failed); they run on the queue's worker
        # thread: a window handler must go through a Qt signal
        self.on_finished = []
        # callables(): a queue was saved, created or deleted (main.py keeps
        # the system timer in step); on the caller's or the worker's thread
        self.on_changed = []
        # failed downloads tried again (memory only; worker thread only)
        self.retries = retry.Retries()
        self.on_job_note = []             # callables(job): a retry note or "Gave up" was set
        self.clock = time.monotonic       # tests inject their own
        self._inbox: queue_module.Queue = queue_module.Queue()
        self._post_lock = threading.Lock()
        self._place_lock = threading.Lock()
        # save/create (caller's thread) against delete (worker): a deleted
        # queue is never brought back by a save in between
        self._queues_lock = threading.Lock()
        self._closed = False
        # started by the first step (`_post`): an App that never queues
        # anything leaves no idle thread behind (Q3 gate: 75 idle workers
        # of earlier tests hid the crashing thread from faulthandler)
        self._thread: threading.Thread | None = None
        self.idle_seconds = 30.0          # an idle worker ends after this
        engine.queue_book = self
        # what changed before this book existed sent no
        # notice; it counts as seen (synced after the hook, so none is missed)
        for j in engine.jobs():
            j.seen_seq = max(j.seen_seq, j.state_seq)

    # ---- the worker ------------------------------------------------------

    def _work(self) -> None:
        while True:
            try:
                item = self._inbox.get(timeout=self.idle_seconds)
            except queue_module.Empty:
                # an idle worker ends (the test Apps never close
                # their book); the next step starts a new one under this lock
                with self._post_lock:
                    if self._inbox.empty():
                        if self._thread is threading.current_thread():
                            self._thread = None
                        return
                continue
            try:
                if item is None:
                    return
                fn, args = item
                fn(*args)
            except Exception:
                log.exception("queue step failed")
            finally:
                self._inbox.task_done()

    def _post(self, fn, *args) -> None:
        with self._post_lock:          # nothing is posted after the closing mark
            if self._closed:
                return
            self._inbox.put((fn, args))
            if self._thread is None:
                self._thread = threading.Thread(target=self._work, name="haulbay-queue",
                                                daemon=True)
                self._thread.start()

    def settle(self) -> None:
        """Wait until every queued step has run (tests). Never from a
        worker callback or while holding a job lock."""
        self._inbox.join()

    def close(self, timeout: float = 2.0) -> None:
        """Quit: the steps already posted run, then the worker ends."""
        with self._post_lock:
            if self._closed:
                return
            self._closed = True
            if self._thread is None:       # never had work: nothing to stop
                return
            self._inbox.put(None)
            worker = self._thread
        if threading.current_thread() is not worker:
            worker.join(timeout)

    # ---- reads (any thread) ----------------------------------------------

    def queue(self, queue_id) -> Queue | None:
        return self._queues.get(queue_id)

    def all(self) -> list[Queue]:
        """Any thread (the status line): a snapshot, safe while the worker
        adds or deletes queues."""
        return sorted(list(self._queues.values()), key=lambda q: q.id)

    def running(self, queue_id) -> bool:
        return queue_id in self._running

    def connections(self, job) -> int:
        """Connections for this download: its queue's own value when ticked,
        else the main setting."""
        q = self._queues.get(job.queue_id)
        base = int(self._settings.concurrency)
        if q is None:
            return max(1, base)
        return queues.effective(q, self._settings.max_running, base)[1]

    def convert_mp4(self, job, main: bool) -> bool:
        """The queue's own "Convert to MP4" when ticked, else `main`."""
        q = self._queues.get(job.queue_id)
        return main if q is None or q.convert_mp4 is None else bool(q.convert_mp4)

    def speed_limits(self, job, each: int) -> tuple[int | None, int]:
        """KiB/s: (its queue's downloads together, or None when the
        queue follows Settings; each download: the queue's own when ticked,
        else `each`, the main setting)."""
        q = self._queues.get(job.queue_id)
        if q is None:
            return None, each
        together = None if q.limit_all is None else clean_limit(q.limit_all)
        return together, each if q.limit_each is None else clean_limit(q.limit_each)

    def summary(self, queue_id) -> tuple[int, int]:
        """(running, waiting) of a queue, for the status line."""
        members = self._members(queue_id)
        give_up = self._give_up()
        running = sum(1 for m in members if m.runner and m.state in states.RUNNING)
        return running, sum(1 for m in members if queues.is_waiting(m, give_up))

    def place(self, job) -> int | None:
        """The member's place number counted from 1 (for "#3"), or None."""
        members = self._members(job.queue_id) if job.queue_id else []
        order = [m.id for m in sorted(members, key=lambda m: m.pos)]
        return order.index(job.id) + 1 if job.id in order else None

    # ---- engine hooks (called from the engine, any thread) ---------------

    def place_new(self, job, by_hand: bool = True, queue_id: int = MAIN) -> None:
        """A download the user confirmed joins the main queue at the end,
        before its history row is written; "Add to queue"
        names the running queue it waits in."""
        if queue_id not in self._queues:
            return
        job.by_hand = by_hand
        with self._place_lock:         # two downloads at once never share a place
            last = max([self._history.max_queue_pos(queue_id)]
                       + [float(j.queue_pos or 0) for j in self._jobs(queue_id)])
            job.queue_pos = last + 1.0
            job.queue_id = queue_id

    def removed(self, queue_id) -> None:
        """A member was removed from the list: its queue may be finished."""
        if queue_id:
            self._post(self._fill, queue_id)

    def changed(self, job, old: str, new: str, reason: str, seq: int | None = None) -> None:
        """Every state change (from `JobEngine.transition`, outside its lock;
        `seq` is the job's `state_seq` of this change)."""
        self._post(self._on_change, job, old, new, reason, seq)

    def run_retries(self) -> None:
        """The schedule thread, every second: continue the failed
        downloads whose 10 s wait is over. Nothing is posted while no
        retry waits (the tick runs every second)."""
        if self.retries.any_pending():
            self._post(self._run_retries)

    # ---- commands (any thread; they run on the worker) -------------------

    def start_queue(self, queue_id) -> None:
        self._post(self._start_queue, queue_id)

    def stop_queue(self, queue_id) -> None:
        self._post(self._stop_queue, queue_id)

    def start_now(self, job_id) -> None:
        self._post(self._start_now, job_id)

    def remove_from_queue(self, job_id) -> None:
        self._post(self._remove, job_id)

    def move_to_queue(self, job_id, queue_id) -> None:
        self._post(self._move, job_id, queue_id)

    def add_waiting(self, queue_id) -> None:
        """"Add to queue": the job was submitted without a runner;
        a running queue starts it when its turn comes."""
        if queue_id:
            self._post(self._fill, queue_id)

    def create_queue(self, name: str) -> Queue:
        q = Queue(id=0, name=name.strip() or "Queue")
        with self._queues_lock:
            q.id = self._history.save_queue(vars(q))
            self._queues[q.id] = q
        self._changed()
        return q

    def save_queue(self, q: Queue) -> None:
        with self._queues_lock:
            if q.id not in self._queues:       # deleted meanwhile: never brought back
                return
            self._history.save_queue(vars(q))
            self._queues[q.id] = q
        self._changed()

    def update_queue(self, queue_id, change) -> None:
        """Read, change and save one queue in one step, so a save made in
        between (the schedule tick, the window) is never overwritten.
        `change(queue)` returns the new queue, or the
        same object for "no change"."""
        with self._queues_lock:
            q = self._queues.get(queue_id)
            new = change(q) if q is not None else q
            if new is q:
                return
            self._history.save_queue(vars(new))
            self._queues[new.id] = new
        self._changed()

    def _changed(self) -> None:
        for fn in list(self.on_changed):
            try:
                fn()
            except Exception:
                log.exception("queue change hook failed")

    def delete_queue(self, queue_id) -> None:
        if queue_id == MAIN:
            return
        self._post(self._delete, queue_id)

    # ---- steps (worker thread only) --------------------------------------

    def _limits(self, q: Queue) -> tuple[int, int]:
        return queues.effective(q, self._settings.max_running,
                                self._settings.concurrency)

    def _give_up(self) -> int:
        return max(1, int(self._settings.retries))

    def _jobs(self, queue_id) -> list:
        return [j for j in self._engine.jobs() if j.queue_id == queue_id]

    def _members(self, queue_id) -> list[Member]:
        return [Member(id=j.id, pos=float(j.queue_pos or 0.0), state=j.state,
                       runner=self._engine.runner_alive(j.id), by_hand=j.by_hand,
                       waiting=j.id in self._waiting, skipped=j.skipped,
                       # an unseen change holds the slot and the finish, like a due retry
                       retrying=(j.state == states.FAILED and self.retries.pending(j.id))
                       or j.state_seq > j.seen_seq)
                for j in self._jobs(queue_id)]

    def _retries_for(self, job) -> int:
        """The queue's own retries when ticked, else the main setting."""
        q = self._queues.get(job.queue_id) if job.queue_id else None
        main = int(self._settings.retries)
        return main if q is None else queues.effective_retries(q, main)

    def _row_members(self, queue_id) -> list[Member]:
        """Members only in the history (stopped rows of an earlier session)."""
        live = {j.id for j in self._engine.jobs()}
        return [Member(id=r["id"], pos=float(r.get("queue_pos") or 0.0), state=r["state"])
                for r in self._history.queue_members(queue_id) if r["id"] not in live]

    def _write_place(self, job) -> None:
        self._history.update(job.id, queue_id=job.queue_id, queue_pos=job.queue_pos)

    def _start_queue(self, queue_id) -> None:
        q = self._queues.get(queue_id)
        if q is None:
            return
        for row in self._history.queue_members(queue_id):
            job = self._engine.job(row["id"]) or self._engine.adopt_history(row)
            if (job.state == states.CANCELLED
                    and (row.get("reason") or job.reason) in queues.CONTINUED_REASONS):
                self._waiting.add(job.id)
            elif job.state == states.FAILED and job.id in self._moved:
                self._waiting.add(job.id)       # moved to the end, its turn comes
        members = self._members(queue_id)
        # a failed member's due retry is something to start too
        if (not any(queues.is_waiting(m, self._give_up()) for m in members)
                and not any(self.retries.pending(m.id) for m in members)):
            log.info("queue %s: nothing to start", queue_id)
            return
        if queue_id not in self._running:      # pressed again: keep the counts
            self._running.add(queue_id)
            self._run_counts[queue_id] = [0, 0]
            log.info("queue %s: started", queue_id)
        self._fill(queue_id)

    def _stop_queue(self, queue_id) -> None:
        if queue_id not in self._running:
            return
        self._running.discard(queue_id)
        for job in self._jobs(queue_id):
            self._waiting.discard(job.id)
            # what the queue started stops; a member that never started keeps
            # waiting; a save (merging) finishes, so
            # the state is read under its lock (review: it could turn merging)
            with job.state_lock:
                if (not job.by_hand and job.state in states.RUNNING - {states.MERGING}
                        and self._engine.runner_alive(job.id)):
                    self._engine.request_cancel(job.id, reason="queue_stopped")
        log.info("queue %s: stopped", queue_id)

    def _start_now(self, job_id) -> None:
        job = self._engine.job(job_id)
        if job is None:
            return
        self._waiting.discard(job_id)
        self._begin(job, by_hand=True)

    def _begin(self, job, by_hand: bool) -> bool:
        """Start one member through the engine; False when it refused."""
        if job.state == states.PAUSED:
            return self._engine.resume(job.id, by_hand=by_hand)
        if job.state == states.QUEUED and not self._engine.runner_alive(job.id):
            job.by_hand = by_hand
            self._engine.start_runner(job)
            return True
        if job.state in (states.CANCELLED, states.FAILED):
            return self._engine.continue_job(job.id, by_hand=by_hand)
        return False

    def _fill(self, queue_id) -> None:
        q = self._queues.get(queue_id)
        if q is None or queue_id not in self._running:
            return
        limit, _ = self._limits(q)
        for job_id in queues.to_start(self._members(queue_id), limit, self._give_up()):
            job = self._engine.job(job_id)
            self._waiting.discard(job_id)
            if job is None or not self._begin(job, by_hand=False):
                log.info("queue %s: job %s could not continue; skipped", queue_id, job_id)
        self._check_finished(queue_id)

    def _check_finished(self, queue_id) -> None:
        if queue_id not in self._running or self._engine.closing:
            return          # Quit stops the members; it is no finish
        if not queues.finished(self._members(queue_id), self._give_up()):
            return
        if any(self.retries.pending(j.id) for j in self._jobs(queue_id)):
            return          # a retry is still due: not finished (ARCHITECTURE 6)
        self._running.discard(queue_id)
        saved, failed = self._run_counts.pop(queue_id, [0, 0])
        log.info("queue %s: finished (%s saved, %s failed)", queue_id, saved, failed)
        for fn in list(self.on_finished):
            try:
                q = self._queues.get(queue_id)
                if q is not None:       # deleted meanwhile: nothing to report
                    fn(q, saved, failed)
            except Exception:
                log.exception("queue finished handler failed")

    def _follow_retry(self, job, old: str, new: str) -> str | None:
        """A failure is retried in place 10 s later, moved to
        the end of its queue after its retries, or given up (failing at the
        end: it stays in its queue as failed); a success or the user's own
        Continue resets the count. Returns the verdict of a failure."""
        if new == states.FAILED:
            tries, limit = self.retries.tries(job.id), self._retries_for(job)
            # no kept link (parts deleted at stop): Continue could not work
            error = job.error or "" if self._engine.has_capture(job) else ""
            at_end = True
            if job.queue_id:
                others = [m for m in self._members(job.queue_id) if m.id != job.id]
                at_end = job.id in self._moved or not any(
                    queues.is_waiting(m, self._give_up()) for m in others)
            verdict = self.retries.failed(job.id, error, limit, self.clock(), at_end)
            with job.state_lock:
                if job.state != states.FAILED:      # the user acted meanwhile
                    self.retries.reset(job.id)
                    return None
                if verdict == "retry":
                    job.note = f"Retry {tries + 1} of {limit} in {int(retry.WAIT)} s"
                elif verdict == "to_end":
                    job.note = (f"Tried again {tries} {'time' if tries == 1 else 'times'}; "
                                "moved to the end of its queue")
                    log.info("job %s: moved to the end of its queue after %s retries",
                             job.id, tries)
                elif verdict == "give_up":
                    job.error = retry.gave_up(tries, job.error or "")
                    job.note = ""
                    log.info("job %s: gave up after %s retries", job.id, tries)
            if verdict == "to_end":
                job.by_hand = False             # its turn is the queue's from now on
                self._moved.add(job.id)
                job.queue_pos = queues.next_place(self._members(job.queue_id)
                                                  + self._row_members(job.queue_id))
                self._write_place(job)
            elif verdict == "give_up":
                self._moved.discard(job.id)
                self._history.update(job.id, error=job.error)
            if verdict:
                for fn in list(self.on_job_note):      # the row shows the note now
                    fn(job)
            return verdict
        # a wait for a fresh link ends the retries (the link is the user's act)
        elif new in (states.DONE, states.CANCELLED, states.NEEDS_LINK) or (
                old in (states.FAILED, states.CANCELLED, states.NEEDS_LINK)
                and not self.retries.ours(job.id)):
            self.retries.reset(job.id)      # a success, a stop, or the user's own Continue
            if new == states.DONE or job.by_hand:
                self._moved.discard(job.id)     # the queue's own turn keeps the mark

    def _run_retries(self) -> None:
        now = self.clock()
        dropped = set()         # their queue may be finished now
        for job_id in self.retries.take_due(now):
            job = self._engine.job(job_id)
            if job is None or job.state != states.FAILED or not self._engine.has_capture(job):
                self.retries.reset(job_id)     # removed, continued, or no link: never re-detected
                if job is not None:
                    dropped.add(job.queue_id)
                    if job.state == states.FAILED:      # its failure counts after all
                        self._run_counts.get(job.queue_id, [0, 0])[1] += 1
                continue
            q = self._queues.get(job.queue_id) if job.queue_id else None
            # its slot was kept; it only waits while its queue is stopped
            if q is not None and not job.by_hand and q.id not in self._running:
                self.retries.put_back(job_id, now)
                if job.note != WAITS_FOR_QUEUE:
                    job.note = WAITS_FOR_QUEUE        # no stale countdown
                    for fn in list(self.on_job_note):
                        fn(job)
                continue
            log.info("job %s: retry %s", job_id, self.retries.tries(job_id))
            if not self._engine.continue_job(job_id, by_hand=job.by_hand):
                if job.state == states.FAILED:      # its old run still stopping: next tick
                    self.retries.put_back(job_id, now)
                else:
                    self.retries.reset(job_id)
                    dropped.add(job.queue_id)
        for queue_id in dropped - {None}:
            self._check_finished(queue_id)

    def _on_change(self, job, old: str, new: str, reason: str, seq: int | None = None) -> None:
        if seq is not None:
            job.seen_seq = max(job.seen_seq, seq)
        if (new == states.NEEDS_LINK and reason != "user_redetect"
                and self.retries.ours(job.id)):
            # a retry never asks the browser. Its wait ends here, not in
            # the window, which raced this thread for the `ours` mark; the
            # FAILED step that follows counts it and refills the queue.
            if job.state == states.NEEDS_LINK:
                self._engine.stop_waiting(job.id, error=retry.RETRY_EXPIRED)
            return
        verdict = self._follow_retry(job, old, new)
        queue_id = job.queue_id
        if not queue_id:
            return
        if new != states.CANCELLED or reason not in queues.CONTINUED_REASONS:
            self._waiting.discard(job.id)   # started, or stopped by the user: not ours
        if verdict == "to_end":
            self._waiting.add(job.id)       # it waits at the end for its turn
        counts = self._run_counts.get(queue_id)
        if new == states.DONE:
            if counts is not None:
                counts[0] += 1
            job.queue_id = None          # a saved download leaves its queue
            self._write_place(job)
        elif new == states.FAILED and counts is not None and verdict in (None, "give_up"):
            counts[1] += 1      # once per download, not per try (at its end)
        elif new == states.PAUSED and reason == "user_pause":
            self._after_pause(job)
        self._fill(queue_id)

    def _after_pause(self, job) -> None:
        """A pause never restarts the member at once."""
        if job.state != states.PAUSED:     # resumed before this step ran: nothing to do
            return
        started_by_queue = not job.by_hand
        job.by_hand = False
        q = self._queues.get(job.queue_id)
        if q is None:
            return
        limit, _ = self._limits(q)
        members = self._members(job.queue_id)
        me = next((m for m in members if m.id == job.id), None)
        if me is None:
            return
        pos, skipped = queues.place_after_pause(
            me, members, limit, self._give_up(), started_by_queue,
            job.queue_id in self._running)
        if pos != job.queue_pos:
            job.queue_pos = pos
            self._write_place(job)
        job.skipped = skipped

    def _remove(self, job_id) -> None:
        job = self._engine.job(job_id)
        if job is None:
            self._history.update(job_id, queue_id=None, queue_pos=None)
            return
        queue_id = job.queue_id
        self._waiting.discard(job_id)
        self._moved.discard(job_id)
        job.queue_id, job.queue_pos = None, None
        self._write_place(job)
        if job.state == states.QUEUED and not self._engine.runner_alive(job_id):
            self._engine.request_cancel(job_id, reason="queue_removed")
        if queue_id:
            self._fill(queue_id)

    def _move(self, job_id, queue_id) -> None:
        if queue_id not in self._queues:
            return
        job = self._engine.job(job_id)
        place = queues.next_place(self._members(queue_id) + self._row_members(queue_id))
        if job is None:
            self._history.update(job_id, queue_id=queue_id, queue_pos=place)
            return
        old = job.queue_id
        self._waiting.discard(job_id)
        job.queue_id, job.queue_pos = queue_id, place
        self._write_place(job)
        for q in {old, queue_id} - {None}:
            self._fill(q)

    def _delete(self, queue_id) -> None:
        place = queues.next_place(self._members(MAIN) + self._row_members(MAIN))
        for job in self._jobs(queue_id):
            job.queue_id, job.queue_pos = MAIN, place
            place += 1.0
            self._write_place(job)
        for row in self._history.queue_members(queue_id):
            self._history.update(row["id"], queue_id=MAIN, queue_pos=place)
            place += 1.0
        self._running.discard(queue_id)
        with self._queues_lock:
            self._queues.pop(queue_id, None)
            self._history.delete_queue(queue_id)
        self._changed()
