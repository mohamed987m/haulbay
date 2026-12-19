"""App context: owns settings/history/engine and bridges them to the UI.

Also decodes the extension's detection payload. The `Capture` (headers,
cookies, user agent) is kept only in memory for the lifetime of a job and
is scrubbed when the job ends (FR-009).
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field

from .ui.bridge import new_bridge

from .store import settings as cfg
from .core.engine import JobEngine
from .core.queue_book import QueueBook
from .core.stream_size import SizeService
from .core.job import Job, StreamInfo
from .hls.capture import Capture, host_of
from .core import resume as core_resume, states
from .core.naming import safe_basename
from .store.history import History
from .platform import paths
from .privacy.scrub import scrub_message
from .core.resume import ResumeInspection
from .identity import Identity, identity_of, same_video
from .hls.keys import stable_url_key


def _page_key(url: str) -> str:
    return (url or "").split("#", 1)[0]


def pick_fresh_stream(payload: dict, old_url: str) -> dict:
    """A waiting job's playlist: from `streams` the one with the job's
    stable key, else the first seen (`stream`, all that 0.3.x sends)."""
    first = payload.get("stream")
    listed = payload.get("streams")
    candidates = [s for s in (listed if isinstance(listed, list) else [])
                  if isinstance(s, dict) and s.get("playlistUrl") and s.get("capture")]
    if old_url:
        old_key = stable_url_key(old_url)
        for s in candidates:
            if stable_url_key(s["playlistUrl"]) == old_key:
                return s
    if isinstance(first, dict) and first:
        return first
    return candidates[0] if candidates else {}


def _readable_redetect_error(exc: Exception) -> str:
    text = scrub_message(str(exc) or exc.__class__.__name__)
    return ("The fresh link could not be read. Open the page, press play, "
            "then click Continue again. " + text)


@dataclass
class DetectedStream:
    """One playlist captured in the browser tab."""
    playlist_url: str
    capture: dict = field(default_factory=dict)
    at: float = 0.0  # when the tab loaded it (the extension stamps this)
    candidate: bool = False  # maybe a hidden playlist (probe decides)


@dataclass
class DetectionRequest:
    """What the extension told us about a tab; feeds the download dialog."""
    request_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    tab_id: int = 0
    title: str = "video"
    page_url: str = ""
    position: float | None = None
    video_duration: float | None = None
    streams: list[DetectedStream] = field(default_factory=list)
    preferred_stream: str = ""  # playlist URL chosen in the popup, if any
    subtitles: list = field(default_factory=list)  # the page's files {url, at}


@dataclass
class RedetectOffer:
    job: Job
    capture: Capture
    stream_url: str
    page_url: str
    inspection: ResumeInspection
    key_changed: bool


def is_full_download(mode: str, start, end) -> bool:
    """A full video, never a time-range cut."""
    return mode == "full" and start is None and end is None


# core/states.py has the one list of states
ACTIVE_STATES = states.RUNNING | {states.CANCELLING}


@dataclass
class SameVideoMatch:
    """An earlier download of the same video: a live job or a history row."""
    kind: str                 # "active" | "resumable" | "done"
    job: Job | None = None
    row: dict | None = None


def _match_kind(state: str) -> str | None:
    if state in ACTIVE_STATES:
        return "active"
    if state in states.RESUMABLE:
        return "resumable"
    if state == "done":
        return "done"
    return None


class App:
    def __init__(self):
        super().__init__()
        self.settings = cfg.Settings.load()
        self.history = History(paths.db_path())
        self.signals = new_bridge()
        self.sizes = SizeService()        # sizes before Start
        self._clock = time.monotonic
        self.engine = JobEngine(self.settings, self.history, self.signals.job_event.emit)
        self.engine.waiting_callback = self.signals.waiting_for_browser.emit
        self.queues = QueueBook(self.engine, self.history, self.settings)
        # a previous run may have died mid-download (kill -9, crash): mark
        # those rows failed and clean their tmp dirs before anything runs
        self.engine.recover_interrupted()
        # count the kept parts of stopped rows in the background
        self.engine.kept_callback = self.signals.kept_scanned.emit
        self.engine.start_kept_scan()
        self.pending_redetect: dict[str, str] = {}  # nonce -> purpose
        self._redetect_jobs: dict[str, int] = {}
        self._redetect_acks: dict[str, bool] = {}
        self._waiting: dict[int, str] = {}  # job id -> active nonce
        self._inspections: list[threading.Thread] = []

    # ---- detection payload decoding -------------------------------------

    def handle_size_request(self, payload: dict, reply) -> None:
        """The sizes of the streams the popup lists. Measured
        on the size service's worker (never on the socket thread), cached for
        the session; `reply` gets ONE `size.result` once every stream has an
        answer. A stream without an answer gets `total: null` - the popup
        then shows nothing, never a guess."""
        streams = [s for s in (payload.get("streams") or [])[:8] if isinstance(s, dict)]
        answers: list = [None] * len(streams)
        left = [len(streams)]
        lock = threading.Lock()

        def result():
            reply({"v": 2, "type": "size.result", "ok": True, "sizes": answers})

        if not streams:
            result()
            return
        for n, stream in enumerate(streams):
            url = str(stream.get("playlistUrl") or "")
            sid = str(stream.get("streamId") or url)

            def done(answer, n=n, sid=sid):
                with lock:
                    answers[n] = {"streamId": sid,
                                  # a measured total or nothing, never a guess
                                  "total": (answer.total or None) if answer else None,
                                  "quality": answer.quality if answer and answer.total else None,
                                  "label": answer.label if answer else None}
                    left[0] -= 1
                    finished = left[0] == 0
                if finished:
                    result()

            if not url:
                done(None)
                continue
            self.sizes.request(url, self._capture_from(stream.get("capture") or {}, url), done)

    @staticmethod
    def parse_detect(payload: dict) -> DetectionRequest:
        req = DetectionRequest(tab_id=int(payload.get("tabId", 0) or 0))
        page = payload.get("page") or {}
        req.title = (page.get("title") or "video").strip() or "video"
        req.page_url = page.get("url") or ""
        try:
            position = payload.get("position")
            req.position = float(position) if position is not None else None
        except (TypeError, ValueError):
            req.position = None
        video = payload.get("video") or {}
        req.video_duration = video.get("duration")
        req.preferred_stream = payload.get("streamId") or ""
        req.subtitles = [dict(s) for s in payload.get("subtitles") or [] if isinstance(s, dict)
                         and isinstance(s.get("url"), str)][:6]        # as ipc
        for s in payload.get("streams") or []:
            req.streams.append(DetectedStream(
                playlist_url=s.get("playlistUrl") or "", capture=s.get("capture") or {},
                at=float(s.get("at") or 0), candidate=s.get("candidate") is True,
            ))
        return req

    @staticmethod
    def capture_from(detected: DetectedStream) -> Capture:
        cap = detected.capture or {}
        headers = dict(cap.get("headers") or {})
        # a cookie string given alongside takes precedence if present
        if cap.get("cookie") is not None:
            headers["Cookie"] = cap["cookie"]
        return Capture(headers=headers, user_agent=cap.get("userAgent") or "",
                       captured_at=float(cap.get("capturedAt") or 0),
                       origin_host=host_of(detected.playlist_url))

    # ---- jobs --------------------------------------------------------------

    def create_job(self, *, stream_url: str, capture: Capture, mode: str,
                   start: float | None, end: float | None, exact: bool,
                   quality: str, title: str, filename_base: str,
                   out_dir: str, page_url: str, is_master: bool,
                   variant_uri: str = "", variant_attrs: dict | None = None,
                   variant_index: int | None = None,
                   audio_key: tuple | None = None,
                   audio_name: str = "",
                   tab_playlists: list[str] | None = None,
                   duration: float | None = None, subtitle_uri: str = "",
                   subtitle_lang: str = "", identity_content: str | None = None) -> Job:
        # a typed name must never reach outside out_dir
        filename_base = safe_basename(filename_base)
        stream = StreamInfo(
            playlist_url=stream_url,
            is_master=is_master,
            page_url=page_url,
            page_title=title,
        )
        job = Job(
            stream=stream, capture=capture, mode=mode, start=start, end=end,
            exact=exact, quality=quality, title=title,
            filename_base=filename_base, out_dir=out_dir,
            variant_uri=variant_uri,
            variant_attrs=variant_attrs,
            variant_index=variant_index,
            audio_key=audio_key,
            audio_name=audio_name or "",
            tab_playlists=list(tab_playlists or []),
            subtitle_uri=subtitle_uri or "", subtitle_lang=subtitle_lang or "",
        )
        # full downloads only: computed here, where the unscrubbed page URL is
        # known, with the PROBED playlist duration
        if is_full_download(mode, start, end):
            job.identity = self.identity_for(page_url, stream_url, duration, variant_attrs,
                                             variant_index, audio_name, content=identity_content)
        return job

    @staticmethod
    def identity_for(page_url, stream_url, duration, variant_attrs=None,
                     variant_index=None, audio_name="", content=None) -> Identity:
        """The ONE "same video" identity: page and
        duration as before, plus the quality and audio chosen in the dialog
        (core/resume's variant/audio identity, never a URL key); content."""
        variant = (core_resume.variant_identity_from_attrs(variant_attrs, variant_index)
                   if variant_attrs or variant_index is not None else None)
        sound = core_resume.audio_identity(audio_name, "") if audio_name else None
        return identity_of(page_url, stream_url, duration, variant=variant, audio=sound,
                           content=content)

    def find_same_video(self, ident) -> SameVideoMatch | None:
        """The newest earlier download of the same FULL video:
        live jobs first, then history rows. Cuts carry no identity and
        never match."""
        if ident is None:
            return None
        live = self.engine.jobs()  # newest first
        for job in live:
            kind = _match_kind(job.state)
            if kind and job.identity is not None and same_video(job.identity, ident):
                return SameVideoMatch(kind, job=job)
        live_ids = {job.id for job in live}
        for row in self.history.recent(1000):  # newest first
            if row.get("id") in live_ids:
                continue
            if not (row.get("identity_page") or row.get("identity_stream")):
                continue
            kind = _match_kind(row.get("state") or "")
            stored = Identity(*(row.get(f"identity_{k}") for k in
                                ("page", "stream", "duration", "quality", "audio", "content")))
            if kind and same_video(stored, ident):
                return SameVideoMatch(kind, row=row)
        return None

    def resume_same_video(self, job: Job, capture: Capture, stream_url: str,
                          page_url: str, name: str, start_over: bool) -> None:
        """Continue (or start over) an earlier download of the same video with
        the capture the click just delivered: same job id, no waiting state."""
        if self.engine.job(job.id) is not job:
            return
        if job.state == states.NEEDS_LINK:
            self._clear_wait(job.id)
            job.waiting_until = None
        elif job.state == states.PAUSED:
            self.engine.cancel(job.id)  # joins the paused worker first
        self.engine.rebind(job.id, capture, playlist_url=stream_url,
                           page_url=page_url or None,
                           name=name or job.filename_base or job.title,
                           start_over=start_over)

    # ---- re-detect flow (FR-008) -------------------------------------------

    def ask_redetect(self, job_id: int, push) -> str:
        """Register a job for re-detection and push a request to the extension."""
        self._clear_wait(job_id)
        nonce = uuid.uuid4().hex[:10]
        self._redetect_jobs[nonce] = job_id
        self._redetect_acks.pop(nonce, None)
        self.pending_redetect[nonce] = job_id
        job = self.engine.job(job_id)
        if not job:
            return nonce
        self._waiting[job_id] = nonce
        job.waiting_until = self._clock() + 120.0
        push({
            "v": 2,
            "type": "redetect.request",
            "id": nonce,
            "job_id": job_id,
            "page_url": job.stream.page_url,
            "stream_key": job.stream.playlist_url,
        })
        return nonce

    def _clear_wait(self, job_id: int) -> str:
        nonce = self._waiting.pop(job_id, None)
        if not nonce:
            for key, value in list(self._redetect_jobs.items()):
                if value == job_id:
                    nonce = key
                    break
        if nonce:
            self._redetect_jobs.pop(nonce, None)
            self.pending_redetect.pop(nonce, None)
            self._redetect_acks.pop(nonce, None)
        return nonce or ""

    def note_needs_link(self, job_id: int, text: str) -> None:
        """A job that needs a link but cannot ask the browser now (it is not
        connected) keeps waiting and shows why."""
        job = self.engine.job(job_id)
        if job is None or job.state != states.NEEDS_LINK:
            return
        job.error = text
        try:
            self.history.update(job_id, None, error=text)
        except Exception:
            pass
        self.signals.job_event.emit(job)

    def keep_waiting_without_browser(self, job_id: int, message: str) -> bool:
        """A live wait lost the extension: its browser
        watch went with the connection, but the job keeps "needs link" (it
        is not failed) with the reason; the window asks again when the
        extension is back. True when the job was waiting."""
        if not self._clear_wait(job_id):
            return False
        job = self.engine.job(job_id)
        if job is None or job.state != states.NEEDS_LINK:
            return False
        job.waiting_until = None
        self.note_needs_link(job_id, message)
        return True

    def stop_redetect(self, job_id: int, push, message: str,
                      state: str = "failed") -> None:
        """Stop waiting, cancel the browser watch, and keep kept parts."""
        nonce = self._clear_wait(job_id)
        if nonce:
            push({"v": 2, "type": "redetect.cancel", "job_id": job_id,
                  "nonce": nonce})
        self.engine.stop_waiting(job_id, state=state, error=message)

    def handle_redetect_stream(self, payload: dict, push=None) -> bool:
        """First playlist for a waiting job: compare, then offer Resume.

        A message without `for_job`, or for a job that is not waiting, is
        ignored at this boundary. A playlist seen in an ordinary tab must
        never replace a waiting job's kept download.
        """
        try:
            job_id = int(payload.get("for_job") or 0)
        except (TypeError, ValueError):
            return False
        job = self.engine.job(job_id)
        if not job or job.state != states.NEEDS_LINK:
            return False
        nonce = self._waiting.get(job_id)
        if not nonce:
            return False
        stream = pick_fresh_stream(payload, job.stream.playlist_url or "")
        stream_url = stream.get("playlistUrl") or payload.get("playlistUrl") or ""
        cap_data = stream.get("capture") or payload.get("capture") or {}
        if not stream_url or not cap_data:
            return False
        page = payload.get("page") or {}
        page_url = (stream.get("pageUrl") or page.get("url")
                    or job.stream.page_url or "")
        old_page = job.stream.page_url or ""
        if old_page and _page_key(old_page) != _page_key(page_url):
            return False
        capture = self._capture_from(cap_data, stream_url)
        self._clear_wait(job_id)
        job.waiting_until = None
        # the fresh link is read on a worker thread, never on the socket
        # thread (pings stay answered); the result goes through the bridge
        worker = threading.Thread(
            target=self._inspect_fresh_link, name=f"inspect-{job_id}", daemon=True,
            args=(job, capture, stream_url, page_url, push or (lambda _m: None)))
        # finished workers are dropped, so the list never only grows
        self._inspections = [t for t in self._inspections if t.is_alive()] + [worker]
        worker.start()
        return True

    def _inspect_fresh_link(self, job, capture, stream_url, page_url, push) -> None:
        try:
            inspection = self.engine.inspect_resume(job, capture, stream_url)
        except Exception as exc:
            log_msg = _readable_redetect_error(exc)
            self.signals.redetect_problem.emit(job.title, log_msg)
            self.stop_redetect(job.id, push, log_msg)
            return
        key_changed = stable_url_key(stream_url) != stable_url_key(
            job.stream.playlist_url)
        self.signals.resume_ready.emit(RedetectOffer(
            job=job, capture=capture, stream_url=stream_url,
            page_url=page_url, inspection=inspection,
            key_changed=key_changed,
        ))

    def join_inspections(self, timeout: float = 5.0) -> None:
        """Test/UI hook: wait for the fresh-link inspections started so far."""
        deadline = time.monotonic() + timeout
        for worker in list(self._inspections):
            worker.join(max(0.0, deadline - time.monotonic()))

    @staticmethod
    def _capture_from(cap_data: dict, stream_url: str) -> Capture:
        headers = dict(cap_data.get("headers") or {})
        if cap_data.get("cookie") is not None:
            headers["Cookie"] = cap_data["cookie"]
        return Capture(
            headers=headers, user_agent=cap_data.get("userAgent") or "",
            captured_at=float(cap_data.get("capturedAt") or 0),
            origin_host=host_of(stream_url or ""),
        )

    def apply_resume(self, offer: RedetectOffer, title: str,
                     start_over: bool) -> None:
        job = offer.job
        if self.engine.job(job.id) is not job or job.state != states.NEEDS_LINK:
            return
        self._clear_wait(job.id)
        job.waiting_until = None
        # the confirmed name is the file name; the page title stays.
        # rebind cleans it like a typed dialog name: path parts go, colons stay
        self.engine.rebind(job.id, offer.capture, playlist_url=offer.stream_url,
                           page_url=offer.page_url or None,
                           name=title or job.filename_base or job.title,
                           start_over=start_over)

    def handle_redetect_timeout(self, payload: dict, push) -> bool:
        try:
            job_id = int(payload.get("job_id") or payload.get("for_job") or 0)
        except (TypeError, ValueError):
            return False
        if job_id not in self._waiting:
            return False
        self.stop_redetect(
            job_id, push,
            "The browser stopped looking for a fresh link. Open the page and "
            "press play, then click Continue again.")
        return True

    def note_redetect_ack(self, payload: dict) -> bool:
        nonce = payload.get("re") or payload.get("nonce") or ""
        if nonce not in self._redetect_jobs:
            job_id = payload.get("job_id")
            # a copy (atomic under the GIL), as _clear_wait does: the GUI and the
            # inspection worker change this dict meanwhile
            for key, value in list(self._redetect_jobs.items()):
                if value == job_id:
                    nonce = key
                    break
        if nonce not in self._redetect_jobs:
            return False
        self._redetect_acks[nonce] = bool(payload.get("found"))
        return True

    def redetect_ack_state(self, nonce: str) -> bool | None:
        return self._redetect_acks.get(nonce)

    # ---- test/UI hooks ------------------------------------

    def set_clock(self, fn) -> None:
        """Test hook: replace the monotonic clock the re-detect wait reads
        (`waiting_until`). The engine has its own `set_clock`."""
        self._clock = fn

    def clock_now(self) -> float:
        """The monotonic clock the re-detect wait reads (`waiting_until`)."""
        return self._clock()

    def is_waiting(self, job_id: int) -> bool:
        """True while this job waits for a fresh link from the browser."""
        return job_id in self._waiting

    def waiting_job_ids(self) -> set[int]:
        """Test/UI hook: ids of the jobs waiting for a fresh link."""
        return set(self._waiting)

    def waiting_nonce(self, job_id: int) -> str | None:
        """Test/UI hook: the active re-detect nonce of a waiting job."""
        return self._waiting.get(job_id)

    def redetect_nonces(self) -> dict[str, int]:
        """Test/UI hook: a copy of the open re-detect nonces (nonce -> job id)."""
        return dict(self._redetect_jobs)

    def expect_redetect(self, nonce: str, job_id: int) -> None:
        """Test hook: track a re-detect nonce for a job without pushing a
        request (what `ask_redetect` records before it pushes)."""
        self._redetect_jobs[nonce] = job_id

    # ---- settings -------------------------------------------------------

    @staticmethod
    def group_streams(items):
        """One entry per video (hls/streams.group_streams):
        `items` = (url, parsed playlist or None) in detection order."""
        from .hls.streams import group_streams

        return group_streams(items)


    # ---- for the UI, which imports no hls/media/store/requests:
    # the facade hands these on

    @staticmethod
    def probe_stream(url, capture, timeout: float = 15.0, tab_playlists=()):
        """What a playlist offers (hls/probe.probe), for the download dialog."""
        from .hls.probe import probe

        return probe(url, capture, timeout=timeout, tab_playlists=tab_playlists)

    @staticmethod
    def no_probe_result():
        """The dialog's placeholder until a playlist is probed."""
        from .hls.probe import ProbeResult

        return ProbeResult(ok=False)

    @staticmethod
    def concurrency_choices() -> list:
        return list(cfg.CONCURRENCY_CHOICES)

    @staticmethod
    def page_capture(page_url: str) -> Capture:
        """The headers the app itself sends for a page it read (hls/page)."""
        from .hls import page

        return page.page_capture(page_url)

    @staticmethod
    def find_page_streams(url: str) -> dict:
        """The window's "Find video" (hls/page.find_streams); network: call it
        on a worker thread, never on the GUI thread."""
        from .hls import page

        return page.find_streams(url)

    def ffmpeg_available(self) -> bool:
        from .media import tools

        return tools.ffmpeg_available()

    def encoder_text(self) -> str:
        from .media import encoders, tools      # what the chip check found
        return encoders.describe(encoders.known(tools.find_tool("ffmpeg")))

    def set_concurrency(self, n: int, save: bool = True) -> None:
        """Change the worker count; `save=False` when the caller saves the
        settings once itself (the Settings dialog)."""
        self.settings.concurrency = n
        self.engine.set_concurrency(n)
        if save:
            self.settings.save()

    def set_exact_cut(self, on: bool, save: bool = True) -> None:
        self.settings.exact_cut = on
        if save:
            self.settings.save()
