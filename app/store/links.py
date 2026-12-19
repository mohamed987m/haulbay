"""Private per-job link files for Retry/Re-detect.

The full stream URL and non-secret headers live in a 0600 file under a 0700
directory in the state dir. Cookie and Authorization are written only when the
user turns on "Remember login cookies for resuming" (default off). Nothing here
is ever written to history.db or a log.

Contract: writes are atomic (store.atomic); a missing,
corrupt or foreign file loads as None (one log line for a damaged one,
never an exception); the format stays `version: 1` with additive fields
(`name`, falling back to `filename_base` for files written before it); the
sweep removes temp files a crashed write left behind. The store never imports
the engine: `apply` builds the capture with `capture_factory` (set by the
engine) or the type of the job's current capture.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path

from urllib.parse import urlsplit

from ..privacy.scrub import is_secret_header
from ..platform import paths, private
from ..files.piece_address import MAX_PIECE, MIN_PIECE
from .atomic import stale_temp_files, write_atomic

log = logging.getLogger("haulbay")

VERSION = 1


def _secret(name: str) -> bool:
    return is_secret_header(name)       # the replay's own rule


def _as_tuple(value):
    """JSON turns nested tuples (a stable_url_key) into lists; undo that."""
    if isinstance(value, (list, tuple)):
        return tuple(_as_tuple(v) for v in value)
    return value


def _tab_entries(raw) -> list:
    """tab_playlists back as str or (str, number) - JSON stored [url, at]."""
    out: list = []
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, str) and item:
            out.append(item)
        elif (isinstance(item, (list, tuple)) and len(item) == 2
              and isinstance(item[0], str) and item[0]):
            at = item[1]
            ok = isinstance(at, (int, float)) and not isinstance(at, bool)
            out.append((item[0], at if ok else 0))
    return out


class LinkStore:
    def __init__(self, root: str | Path | None = None, capture_factory=None):
        self.root = Path(root) if root is not None else paths.state_dir() / "links"
        self.capture_factory = capture_factory

    def path(self, job_id) -> Path:
        return self.root / f"{int(job_id)}.json"

    def exists(self, job_id) -> bool:
        try:
            return self.path(job_id).is_file()
        except (TypeError, ValueError, OSError):
            return False

    def can_continue(self, job_id, state: str) -> bool:
        """A failed or cancelled job with a saved link file can be continued
        after a restart; without one it is a
        "legacy" row that must be downloaded again."""
        return state in ("failed", "cancelled") and self.exists(job_id)

    def save(self, job, remember: bool = False) -> None:
        if job.id is None:
            return
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            private.chmod(self.root, 0o700)
        except OSError:
            return
        headers = {}
        for name, value in (job.capture.headers or {}).items():
            if remember or not _secret(name):
                headers[name] = value
        record = {
            "version": VERSION,
            "saved_at": time.time(),
            "job_id": int(job.id),
            "stream_url": job.stream.playlist_url,
            "page_url": job.stream.page_url,
            "page_title": job.stream.page_title,
            "title": job.title,
            "filename_base": job.filename_base,
            "name": job.filename_base,
            "name_is_default": getattr(job, "name_is_default", None),
            "out_dir": job.out_dir,
            "quality": job.quality,
            "mode": job.mode,
            "start": job.start,
            "end": job.end,
            "exact": bool(job.exact),
            "is_master": bool(job.stream.is_master),
            "variant_uri": job.variant_uri,
            "variant_attrs": job.variant_attrs,
            "variant_index": job.variant_index,
            "audio_key": list(job.audio_key) if job.audio_key else None,
            "audio_name": job.audio_name,
            "subtitle_uri": job.subtitle_uri,
            "subtitle_lang": job.subtitle_lang,
            "tab_playlists": list(job.tab_playlists),
            "headers": headers,
            "user_agent": job.capture.user_agent,
            "captured_at": job.capture.captured_at,
            "origin_host": job.capture.origin_host,
            "piece_size": int(getattr(job.stream, "piece_size", 0) or 0),
        }
        payload = json.dumps(record, sort_keys=True).encode("utf-8")
        try:
            write_atomic(self.path(job.id), payload, mode=0o600)
        except OSError as exc:
            log.warning("job %s: could not save the link file (%s)", job.id,
                        exc.__class__.__name__)

    def forget_secrets(self) -> None:
        """"Remember login cookies" was switched off; every
        saved link file loses its secret headers now, not at its next save."""
        try:
            files = list(self.root.glob("*.json"))
        except OSError:
            return
        for path in files:
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
                headers = record.get("headers") or {}
                kept = {k: v for k, v in headers.items() if not _secret(k)}
                if kept == headers:
                    continue
                record["headers"] = kept
                write_atomic(path, json.dumps(record, sort_keys=True).encode("utf-8"),
                             mode=0o600)
            except (OSError, ValueError, AttributeError) as exc:
                log.warning("could not clear the cookies of a link file (%s)",
                            exc.__class__.__name__)

    def load(self, job_id) -> dict | None:
        try:
            text = self.path(job_id).read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except (OSError, ValueError, TypeError) as exc:
            log.warning("job %s: the link file cannot be read (%s)", job_id,
                        exc.__class__.__name__)
            return None
        try:
            data = json.loads(text)
        except ValueError:
            log.warning("job %s: the link file is damaged and was ignored", job_id)
            return None
        if not isinstance(data, dict) or data.get("version") != VERSION:
            log.warning("job %s: the link file has an unknown format and was "
                        "ignored", job_id)
            return None
        data.setdefault("name", data.get("filename_base") or "")
        return data

    def apply(self, job, record: dict | None = None) -> bool:
        record = record if record is not None else self.load(job.id)
        if not record:
            return False
        make_capture = self.capture_factory or type(job.capture)
        job.stream.playlist_url = record.get("stream_url") or job.stream.playlist_url
        job.stream.page_url = record.get("page_url") or job.stream.page_url
        job.stream.page_title = record.get("page_title") or job.stream.page_title
        job.stream.is_master = bool(record.get("is_master", job.stream.is_master))
        piece = record.get("piece_size")
        if isinstance(piece, int) and not isinstance(piece, bool) and \
                MIN_PIECE <= piece <= MAX_PIECE:          # a file in pieces
            job.stream.piece_size = piece
        headers = dict(record.get("headers") or {})
        job.capture = make_capture(
            headers=headers,
            user_agent=record.get("user_agent") or "",
            captured_at=float(record.get("captured_at") or 0),
            origin_host=(record.get("origin_host")
                         or (urlsplit(job.stream.playlist_url).hostname or "").lower()),
        )
        job.title = record.get("title") or job.title
        job.filename_base = (record.get("name") or record.get("filename_base")
                             or job.filename_base)
        if record.get("name_is_default") is not None:
            job.name_is_default = bool(record.get("name_is_default"))
        job.out_dir = record.get("out_dir") or job.out_dir
        job.quality = record.get("quality") or job.quality
        job.mode = record.get("mode") or job.mode
        job.start = record.get("start")
        job.end = record.get("end")
        job.exact = bool(record.get("exact"))
        job.variant_uri = record.get("variant_uri") or ""
        job.variant_attrs = record.get("variant_attrs")
        job.variant_index = record.get("variant_index")
        key = record.get("audio_key")
        job.audio_key = _as_tuple(key) if key else None
        job.audio_name = record.get("audio_name") or ""
        job.subtitle_uri = record.get("subtitle_uri") or ""
        job.subtitle_lang = record.get("subtitle_lang") or ""
        job.tab_playlists = _tab_entries(record.get("tab_playlists"))
        return True

    def delete(self, job_id) -> None:
        try:
            self.path(job_id).unlink()
        except (OSError, TypeError, ValueError):
            pass

    def sweep(self, rows: list[dict], cleanup_hours: int | None,
              now: float | None = None) -> int:
        """Delete orphaned and done link files, temp files of crashed writes,
        and - only when automatic cleanup is on (`cleanup_hours` not None) -
        links of unfinished jobs older than that (paused ones never).
        Returns how many files went."""
        now = time.time() if now is None else now
        by_id = {int(row.get("id")): row for row in rows if row.get("id") is not None}
        try:
            files = list(self.root.glob("*.json"))
        except OSError:
            return 0
        removed = 0
        for tmp in stale_temp_files(self.root) + list(self.root.glob(".[0-9]*-*")):
            try:
                tmp.unlink()
                removed += 1
            except OSError:
                pass
        for path in files:
            try:
                job_id = int(path.stem)
            except ValueError:
                continue
            row = by_id.get(job_id)
            state = (row or {}).get("state") or ""
            try:
                age = now - path.stat().st_mtime
            except OSError:
                continue
            aged = (cleanup_hours is not None and state != "paused"
                    and (cleanup_hours <= 0 or age > cleanup_hours * 3600))
            if row is None or state == "done" or aged:
                try:
                    path.unlink()
                    removed += 1
                except OSError:
                    pass
        return removed
