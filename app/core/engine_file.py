"""The runner of a file job: a
mixin of `JobEngine`, like `engine_run`. Every state change goes through
`JobEngine.transition`; the stages are the HLS ones:

- preparing: probe (one ranged GET, E32), the name (`files.names`), the
  category folder (`core.categories`, E25), a manifest refused, the
  resume record checked (same total and validator, else start over, E17),
  free space checked, `<name>.<id>.part` next to the target (0600, sized);
- downloading: `files.fetcher` (segments, halving, Retry-After, the shared
  per-host cap); the record saved as ranges finish;
- merging: the size check, then the name is claimed and the part renamed
  over it (same folder: atomic).

The record lives in the job's work folder: total, validator, the URL's host
and path (no query), the name, the ranges on disk; never a cookie."""

from __future__ import annotations

import dataclasses
import logging
import os
import shutil
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from ..files import fetcher, names, piece_address, pieces, probe as fprobe, record as frecord
from ..files.probe import LinkExpired, ProbeError
from ..hls.fetch import ExpiredError
from ..media import assemble, contents, tools
from ..store.atomic import write_atomic
from . import categories, convert_later, diag, states
from .engine_shared import DiskSpaceError, JobCancelled, SectionError, space_short
from .host_limit import SHARED as HOST_LIMIT
from .job import Job, settle_handover
from .naming import ensure_unique_path

log = logging.getLogger("haulbay")
NOT_CONVERTED_DISK = (f"{assemble.NOT_CONVERTED}: there was not enough disk space for the "
                      "MP4. Free some disk space, then use Convert to MP4.")

RECORD = "file.json"
SAVE_EVERY = 2.0




def _url_key(url: str) -> str:
    parts = urlsplit(url)
    return f"{(parts.hostname or '').lower()}{parts.path}"


class EngineFile:
    """JobEngine methods for `kind == "file"`."""

    def _drop_file_part(self, job: Job) -> None:
        """The part file of an unfinished file job goes with its work folder
        (Remove, zero retention: principle 6). Only a `.part` named for
        this job is ever deleted."""
        if job.kind != "file":
            return
        mine = f"{job.filename_base}.{job.id}.part"
        # after a restart the folder is not known yet: try each category
        candidates = [job.file_part] if job.file_part else [str(Path(job.out_dir) / mine)] + [
            str(Path(job.out_dir) / c / mine) for c in categories.CATEGORIES]
        for part in candidates:
            if not part.endswith(f".{job.id}.part"):
                continue
            try:
                os.unlink(part)
            except FileNotFoundError:
                pass
            except OSError:
                log.warning("job %s: the part file could not be removed", job.id)

    def _record_path(self, job: Job) -> Path:
        return Path(job.tmp_dir) / RECORD

    def _load_file_record(self, job: Job):
        try:
            return frecord.loads(self._record_path(job).read_text(encoding="utf-8"))
        except OSError:
            return None

    def _save_file_record(self, job: Job, done: list) -> None:
        info = job.file_info
        rec = frecord.FileRecord(
            total=info.total, validator_kind="etag" if info.strong else (
                "date" if info.last_modified else ""),
            validator=fetcher.validator_of(info), url_key=_url_key(info.url),
            name=job.filename_base, done=sorted(done))
        try:
            write_atomic(self._record_path(job), frecord.dumps(rec).encode("utf-8"))
        except OSError:
            log.warning("job %s: the resume record could not be saved", job.id)

    def _plan_file(self, job: Job) -> None:
        """A taken-over download is answered here: taken once
        the probe worked AND the part file exists (never before
        Haulbay can write the file), released on any error."""
        try:
            self._plan_file_steps(job)
        except BaseException:
            settle_handover(job, False)
            raise
        settle_handover(job, True)       # Haulbay holds the file

    def _plan_file_steps(self, job: Job) -> None:
        size = job.stream.piece_size
        url = job.stream.playlist_url
        try:
            info = fprobe.probe(piece_address.piece_url(url, 0, size - 1) if size else url,
                                job.capture.replay)
            if size:      # the answer's length is one piece's; the end comes later
                info = dataclasses.replace(info, total=None, ranges=False)
        except LinkExpired as e:
            if job.on_handover is not None:
                # a one-time link; Firefox resumes its own copy
                raise ExpiredError(
                    "The site refused Haulbay's own request for this link (it may work only "
                    "once). Firefox keeps its own download.") from None
            raise ExpiredError(str(e)) from None
        except ProbeError as e:
            raise SectionError(str(e)) from None
        if size and not info.kind:      # a hand test: no container where a video starts
            log.warning("job %s: the first bytes of a file in pieces show no known video "
                        "kind (%s); refused", job.id,
                        "random, most likely encrypted" if info.random_start else "not random")
            raise SectionError(pieces.ENCRYPTED if info.random_start else pieces.NOT_VIDEO)
        if info.manifest:
            raise ValueError(f"This link is a video playlist ({info.manifest}), not a file. "
                             "Play the video and use the Download button on the player.")
        if not job.filename_base:
            if size:        # a piece's address names nothing; the page does
                job.filename_base = names.clean(
                    names.from_disposition(info.disposition)
                    or names.title_name(job.stream.name_title) or "video")
            else:
                job.filename_base = names.pick_name(info.disposition, info.url, info.mime,
                                                    title=job.stream.name_title)
            diag.write(lambda: f"diag job {job.id}: file " + names.name_facts(
                info.disposition, info.url, info.mime, job.stream.name_title,
                pieced=bool(size)))
            # a restart must find the same part file: keep the chosen name
            try:
                self._history.update(job.id, name=job.filename_base)
            except Exception:
                log.exception("could not record the file name")
            self.links.save(job, remember=bool(self._settings.remember_cookies))
        # straight into the job's folder, never a category subfolder
        folder = Path(job.file_folder or job.out_dir)
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise DiskSpaceError(f"The folder '{folder}' can't be created: {e.strerror or e}.")
        job.file_folder = str(folder)
        job.file_info = info
        part = folder / f"{job.filename_base}.{job.id}.part"
        if len(part.name.encode("utf-8")) > 255:
            raise SectionError("The file name is too long for this folder. Choose a shorter one.")
        old = self._load_file_record(job)
        resume = (old is not None and info.ranges and part.exists()
                  and old.total == info.total and old.validator
                  and old.validator == fetcher.validator_of(info)
                  and old.url_key == _url_key(info.url))
        job.file_done = list(old.done) if resume else []
        need = (info.total or 0) - sum(b - a + 1 for a, b in job.file_done)
        try:
            free = shutil.disk_usage(folder).free
        except OSError:
            free = None
        short = space_short(need, free) if free is not None else None
        if short:
            raise DiskSpaceError(f"Not enough disk space for this file. {short} in "
                                 f"'{folder}' or choose another folder.")
        try:   # never through a link someone put in its place
            fd = os.open(part, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        except OSError as e:
            raise DiskSpaceError(f"The file can't be created in '{folder}': {e.strerror or e}.")
        try:
            if not resume:
                os.ftruncate(fd, 0)
            if info.total:
                os.ftruncate(fd, info.total)
        finally:
            os.close(fd)
        job.file_part = str(part)
        job.size_estimate = info.total
        job.size_quality = 0 if info.total else job.size_quality
        job.segments_total = 1
        diag.write(lambda: (
            f"diag job {job.id}: size file announced={info.total or 'none'} "
            f"kind={'exact' if info.total else 'at-least' if size else 'unknown'} "
            f"ranges={'yes' if info.ranges else 'no'} pieces={'yes' if size else 'no'}"))
        with self._counters_lock:
            job.bytes_done = sum(b - a + 1 for a, b in job.file_done)
        job.meter.reset()       # a new run's speed counts from its own start
        if info.total:
            self._save_file_record(job, job.file_done)

    def _download_file(self, job: Job) -> None:
        info = job.file_info
        last_save = [time.monotonic()]
        lock = threading.Lock()

        def cancel():
            job.pause_flag.wait()
            if job.cancel_flag.is_set():
                raise JobCancelled()

        def on_bytes(n):
            with self._counters_lock:
                job.bytes_done += n
            self.on_wire(job, n)
            with lock:
                if time.monotonic() - last_save[0] < SAVE_EVERY:
                    return
                last_save[0] = time.monotonic()
            self._emit(job)

        def on_reset():
            with self._counters_lock:
                job.bytes_done = 0

        on_disk = list(job.file_done)
        ok = False
        try:
            if job.stream.piece_size:
                job.file_done = pieces.download(
                    job.stream.playlist_url, job.stream.piece_size, job.capture.replay,
                    job.file_part, cancel=cancel, on_bytes=on_bytes)
            else:
                job.file_done = fetcher.download(
                    info, job.capture.replay, job.file_part,
                    concurrency=self._pool_size(job), done=job.file_done,
                    cancel=cancel, on_bytes=on_bytes, on_reset=on_reset, limit=HOST_LIMIT,
                    on_disk=on_disk, paused=lambda: not job.pause_flag.is_set())
            ok = True
        except LinkExpired as e:
            raise ExpiredError(str(e)) from None
        except ProbeError as e:
            raise SectionError(str(e)) from None
        finally:
            if not ok:
                job.file_done = on_disk     # what is really on disk now
            if info.total and info.ranges:
                self._save_file_record(job, job.file_done or [])
        job.segments_done = 1

    def _assemble_file(self, job: Job) -> str:
        info = job.file_info
        part = job.file_part
        size = os.path.getsize(part)
        if not info.total:
            end = max((b for _a, b in job.file_done), default=-1) + 1
            os.truncate(part, end)
            size = end
        elif size != info.total or sum(b - a + 1 for a, b in job.file_done) != info.total:
            raise SectionError("The file did not arrive whole. Try again.")
        if job.stream.piece_size:       # a hand test: a player must be able to read it
            kinds = contents.stream_kinds(part)     # None: no ffprobe, not judged
            if kinds is not None and not kinds & {"video", "audio"}:
                log.warning("job %s: the joined file in pieces holds no video or audio "
                            "track; refused", job.id)
                raise SectionError(pieces.NO_TRACK)
        if job.mode != "range-full":
            return part
        # Part of a video file = the whole file, then the existing trim
        out_base = str(Path(job.tmp_dir) / "output")
        # exact only on a graphics chip, else the copy cut (into
        # MP4 first, as a stream's save)
        _convert, encoder = self.save_options(job)
        exact, _trim, chip_note = assemble.cut_plan("range-full", job.exact, encoder)
        try:
            with self.one_save(job):
                final, note = assemble.assemble([part], [], out_base, job.start or 0.0,
                                                job.end, exact, None,
                                                cancel=self._token(job),
                                                encoder=encoder or None)
        except tools.MediaCancelled:
            assemble.cleanup_sidecars(out_base)
            raise JobCancelled()
        self._save_notes(job, chip_note, note)
        self._drop_file_part(job)       # the whole copy is not kept
        return final

    def _to_mp4(self, job: Job, path: str) -> tuple[str, str]:
        """With Convert to MP4
        on, a plain video becomes an MP4 too, under the same check as the
        button. (The new path, "") or, when it cannot be done, (the file as
        it came, its "Not converted" mark): never a failed download."""
        convert, _encoder = self.save_options(job)
        if not convert or not convert_later.is_convertible(path):
            return path, ""
        try:
            with self.one_save(job):
                return convert_later.convert_saved(path, cancel=self._token(job)), ""
        except (JobCancelled, tools.MediaCancelled):
            return path, ""         # the cancel is settled by the transition below
        except tools.MediaToolsError as e:
            if str(e).startswith(convert_later.FULL_DISK):
                return path, NOT_CONVERTED_DISK
            return path, f"{assemble.NOT_CONVERTED}: {e}"
        except Exception as e:  # noqa: BLE001 - review: never a failed download
            log.warning("convert to MP4: unexpected %s; the file kept as it came",
                        e.__class__.__name__)
            return path, f"{assemble.NOT_CONVERTED}: {convert_later.FAILED}"

    def _finalize_file(self, job: Job, part: str) -> None:
        size = os.path.getsize(part)
        target, moved = "", False
        name = job.filename_base
        if job.mode == "range-full":        # the cut part, in its own container
            name = names.add_extension(name, Path(part).suffix)
            name = f"{Path(name).stem}{Path(part).suffix}"
        else:                               # the bytes name a missing extension
            try:
                with open(part, "rb") as f:
                    name = names.add_extension(name, names.ext_of_bytes(f.read(names.HEAD)))
            except OSError:
                pass                        # the move below says what is wrong
        if job.cancel_flag.is_set():
            raise JobCancelled()            # Cancel landed during the last step
        try:
            target = ensure_unique_path(str(Path(job.file_folder) / name))
            if part == job.file_part:
                os.replace(part, target)    # same folder: atomic
            else:
                shutil.move(part, target)   # the cut part comes from the work folder
            moved = True
        except OSError as e:
            self._fail(job, DiskSpaceError(
                f"Could not save to '{job.file_folder}': {e.strerror or e}"))
            return
        finally:
            if target and not moved:
                try:
                    os.unlink(target)
                except OSError:
                    pass
        kept_name = target
        target, mark = self._to_mp4(job, target)
        converted = target != kept_name
        size = job.size = os.path.getsize(target)
        self._save_notes(job, mark)
        diag.write(lambda: (
            f"diag job {job.id}: size file end file={size} "
            f"announced={getattr(job.file_info, 'total', None) or 'none'} "
            f"converted={'yes' if converted else 'no'}"))

        def settle() -> None:
            self.links.delete(job.id)
            self._remove_tmp(job)

        if not self.transition(job, states.DONE, "finished", path=target, size=size,
                               size_bytes=size, size_estimated=0, error=None,
                               name=Path(target).name, not_converted=mark, tmp_dir="",
                               after_store=settle):
            if job.state in (states.CANCELLING, states.CANCELLED):
                # the cancel won the race after the move; the whole
                # download goes back to its .part for Continue. A cut part
                # (range-full) has no whole .part left: it goes, and the
                # next try starts from zero;
                # so does one converted to MP4 whose original is gone. A
                # quit writes "cancelled" before it stops the convert (review)
                try:
                    if converted:
                        os.unlink(target)               # the MP4
                        target = kept_name if os.path.exists(kept_name) else ""
                    if job.mode == "range-full" or not target:
                        if target:
                            os.unlink(target)
                        job.file_done = []
                    else:
                        shutil.move(target, part)
                except OSError:
                    pass
                raise JobCancelled()
            return
        self._history.prune_success(self._settings.keep_success)
        if not job.pending_restart:
            self._scrub_capture(job)
        self._emit(job)
