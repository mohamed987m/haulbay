"""File jobs for the app: what the address field and
the extension's `file.request` use. `context.py` is at its size limit, so
this lives beside it. Network only on worker threads."""

from __future__ import annotations

from urllib.parse import urlsplit

from .core import states
from .core.categories import category
from .core.job import Job, StreamInfo
from .files import names, piece_address, probe as fprobe
from .hls.capture import Capture, host_of


def capture_for(url: str, headers: dict | None = None, user_agent: str = "") -> Capture:
    """The capture of a file link: credentials (if any) only to its host."""
    return Capture(headers=dict(headers or {}), user_agent=user_agent,
                   origin_host=host_of(url))


REFUSED = ("The site refused this link: it may need your browser's login, or it has "
           "expired. Start it from Firefox instead: right-click the link (or the video) "
           "and choose Download with Haulbay.")


def looks_like_file(url: str) -> bool:
    """The address ends in a file name of a known kind (not a web page)."""
    name = urlsplit(url).path.rsplit("/", 1)[-1]
    return category(name) != "Other"


def look_at(url: str, capture: Capture | None = None) -> dict | None:
    """"Add link": {name, total, mime, category} when `url` is a
    downloadable file; {"manifest": kind} when it is a playlist (the
    stream itself is offered); {"problem": text} when the site
    refused it, or a file address could not be read (no
    page search then); None for a web page (the page search runs)."""
    capture = capture or capture_for(url)
    try:
        info = fprobe.probe(url, capture.replay, timeout=10.0)
    except fprobe.LinkExpired:
        return {"problem": REFUSED}
    except fprobe.ProbeError as e:
        return {"problem": str(e)} if looks_like_file(url) else None
    if info.manifest:      # a playlist address is a stream
        return {"manifest": info.manifest}
    if info.mime in ("text/html", "application/xhtml+xml"):
        return None
    name = names.pick_name(info.disposition, info.url, info.mime)
    return {"name": name, "total": info.total, "mime": info.mime,
            "category": category(name, info.mime)}


def offer_info(url: str, name: str = "", total: int = 0, mime: str = "",
               title: str = "", pieced: bool = False) -> dict:
    """What the window's confirm shows for a file the browser sent;
    The page's title for a token name; a file in pieces is
    named after the page (its address ends in a byte range)."""
    if pieced:
        clean = names.clean((names.title_name(title) or "video") + names.ext_of(mime))
    elif name:
        clean = names.clean(names.with_title(name, mime, title))
    else:
        clean = names.pick_name("", url, mime, title)
    return {"name": clean, "total": total or None, "mime": mime,
            "category": category(clean, mime)}


def browser_capture(url: str, headers: dict, user_agent: str, referrer: str = "") -> Capture:
    """The browser's own request headers for the file (credentials only
    to the file's host, memory only); the page as Referer when none came."""
    headers = {str(k): str(v) for k, v in (headers or {}).items()}
    if referrer and not any(k.lower() == "referer" for k in headers):
        headers["Referer"] = referrer
    return capture_for(url, headers, user_agent)


def _resource(url: str) -> str:
    if piece_address.is_pieced(url):    # any piece's address names the same file
        return piece_address.resource_key(url)
    parts = urlsplit(url)
    return f"{parts.scheme}://{(parts.hostname or '').lower()}:{parts.port or ''}{parts.path}"


def waiting_job(jobs, url: str, total: int = 0):
    """The file job waiting for a fresh link that this link refreshes:
    same resource (origin + path) and, when both are known, the same total.
    The validator is checked again when the job resumes."""
    for job in jobs:
        if job.kind != "file" or job.state != states.NEEDS_LINK:
            continue
        if _resource(job.stream.playlist_url) != _resource(url):
            continue
        known = getattr(job.file_info, "total", None) or job.size_estimate
        if total and known and int(known) != int(total):
            continue
        return job
    return None


def take_fresh_link(engine, job, url: str, capture: Capture) -> bool:
    """The waiting file job continues with the link the user's own click
    sent (the app layer does it, never the window: the one action gate)."""
    return engine.rebind(job.id, capture, playlist_url=url, reason="fresh_link")


def new_file_job(url: str, *, capture: Capture, out_dir: str, page_url: str = "",
                 title: str = "", name: str = "", mode: str = "full",
                 start: float | None = None, end: float | None = None,
                 exact: bool = False, name_title: str = "", piece_size: int = 0) -> Job:
    """A queued file job; the name (if not given) and folder are decided at
    preparing from the site's answer. `mode="range-full"` with a start
    and end = Part of a video file (the whole file, then the ffmpeg trim)."""
    if mode not in ("full", "range-full"):
        raise ValueError("A file is downloaded whole or as a part of a video.")
    if not fprobe.http_url(url):
        raise ValueError("Only http and https links can be downloaded.")
    if piece_size and not piece_address.is_pieced(url):
        raise ValueError("This link holds no byte range, so it cannot be fetched in pieces.")
    stream = StreamInfo(playlist_url=url, is_master=False, page_url=page_url,
                        page_title=title or name or "file", name_title=name_title,
                        piece_size=int(piece_size or 0))
    return Job(stream=stream, capture=capture, mode=mode, start=start, end=end, exact=exact,
               title=title or name or "file",
               filename_base=names.clean(name) if name else "", out_dir=out_dir, kind="file")
