"""FileSite: a local file server for the file-job tests. Invented content and names only; localhost only.

Two origins on one server, as in SignedHlsSite: "a" = http://127.0.0.1:<port>
and "b" = http://localhost:<port>. Files are deterministic pseudo-random
bytes (`add_file(name, size)`; "data.bin" is 1 MiB). The first path part
picks a behaviour:

  /f/<name>                 normal: HEAD, Range -> 206 + Content-Range, 416
                            past the end, strong ETag + Last-Modified,
                            If-Range (strong ETag or the exact date)
  /norange/<name>           Range ignored: 200 with everything
  /nohead/<name>            HEAD refused (405)
  /badhead/<name>           HEAD says a wrong Content-Length
  /etagchange/<name>        a new version (content, ETag, date) after the
                            first GET: the ETag changes mid-download
  /weak/<name>              only a weak ETag, no Last-Modified
  /chunked/<name>           no length (chunked), Range ignored
  /gzip/<name>              gzip-coded unless the client asks for identity;
                            a range counts coded bytes
  /cd/<variant>             data.bin with a Content-Disposition variant
                            (ext, quoted, unicode, traversal, long, reserved,
                            both)
  /redirect/<name>          302 to origin "b" /f/<name>
  /media/<name>             as /f/, always served as video/mp4 (an address
                            that ends in a token)
  /redirect-scheme/<name>   302 to a non-http scheme
  /once/<name>              a one-time URL: the first GET works, then 410
  /slow/<name>              the body in 64 KiB chunks, `slow_delay` apart
  /drop/<name>              the connection is closed half-way through the
                            body (`drops` times, then normal)
  /busy/<code>/<form>/<name> `busy` GETs get 429/503 with Retry-After in
                            seconds or as a date, then normal
  /fake/video.mp4, /fake/movie.mp4  an HLS / DASH manifest served as video/mp4
  /refused/<name>           always 403 (a link that needs the browser's login)
  /badrange/<name>          400 to any request with a Range, else as /f/

Every request is logged in `requests` (origin, method, path, status, Range,
If-Range, Accept-Encoding, whether a Cookie or a Referer was sent).
"""

from __future__ import annotations

import email.utils
import gzip
import hashlib
import http.server
import random
import re
import threading
import time
from dataclasses import dataclass
from urllib.parse import unquote, urlsplit

from .loopback import serve

MIB = 1024 * 1024
CHUNK = 64 * 1024
DATES = {1: "Wed, 21 Oct 2026 07:28:00 GMT", 2: "Thu, 22 Oct 2026 09:00:00 GMT"}
TYPES = {".bin": "application/octet-stream", ".mp4": "video/mp4", ".html": "text/html",
         ".pdf": "application/pdf", ".zip": "application/zip"}
DISPOSITIONS = {
    "ext": "attachment; filename*=UTF-8''%E2%82%AC%20rates.bin",
    "quoted": 'attachment; filename="my report.pdf"',
    "unicode": 'attachment; filename="vidéo.mp4"',      # raw UTF-8 bytes
    "traversal": 'attachment; filename="../x"',
    "long": 'attachment; filename="' + "a" * 300 + '.bin"',
    "reserved": 'attachment; filename="a:b*c?d<e>f|g.bin"',
    "both": "attachment; filename=\"fallback.bin\"; filename*=UTF-8''%C3%A9t%C3%A9.bin",
}
FAKE = {
    "video.mp4": (b"#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:4\n"
                  b"#EXTINF:4,\npart0.ts\n#EXT-X-ENDLIST\n"),
    "movie.mp4": (b'<?xml version="1.0"?>\n<MPD xmlns="urn:mpeg:dash:schema:mpd:2011" '
                  b'type="static" mediaPresentationDuration="PT4S"></MPD>\n'),
}
_RANGE = re.compile(r"^bytes=(\d*)-(\d*)$")


@dataclass
class LoggedRequest:
    origin: str           # "a" (127.0.0.1) or "b" (localhost)
    method: str
    path: str
    status: int
    byte_range: str = ""
    if_range: str = ""
    accept_encoding: str = ""
    has_cookie: bool = False
    has_referer: bool = False


def _bytes(name: str, size: int, version: int) -> bytes:
    return random.Random(f"{name}/{size}/{version}").randbytes(size)


class FileSite:
    def __init__(self, files: dict | None = None):
        self._sizes = {"data.bin": MIB}
        self._sizes.update(files or {})
        self._cache: dict = {}
        self._lock = threading.Lock()
        self._versions: dict = {}     # etagchange: name -> version
        self._used: set = set()       # once: names already fetched
        self.requests: list[LoggedRequest] = []
        self.slow_delay = 0.02
        self.drops = 1
        self.busy = 1
        self._httpd = None
        self.port = 0

    # ---- content ---------------------------------------------------------

    def add_file(self, name: str, size: int) -> None:
        with self._lock:
            self._sizes[name] = int(size)

    def put(self, name: str, data: bytes) -> None:
        """Serve these exact bytes as `name` (a real video)."""
        with self._lock:
            self._sizes[name] = len(data)
            self._cache[(name, 1)] = bytes(data)

    def content(self, name: str, version: int = 1) -> bytes:
        key = (name, version)
        with self._lock:
            if key not in self._cache:
                self._cache[key] = _bytes(name, self._sizes[name], version)
            return self._cache[key]

    def has(self, name: str) -> bool:
        with self._lock:
            return name in self._sizes

    def etag(self, name: str, version: int = 1) -> str:
        return '"' + hashlib.sha256(self.content(name, version)).hexdigest()[:20] + '"'

    def version(self, name: str) -> int:
        with self._lock:
            return self._versions.get(name, 1)

    def reset_once(self) -> None:
        with self._lock:
            self._used.clear()

    def take(self, attr: str) -> bool:
        """Use one of the `drops` / `busy` misbehaviours (thread-safe)."""
        with self._lock:
            left = getattr(self, attr)
            if left > 0:
                setattr(self, attr, left - 1)
                return True
            return False

    # ---- lifecycle -------------------------------------------------------

    def start(self) -> "FileSite":
        site = self

        class Handler(_Handler):
            pass

        Handler.site = site
        self._httpd = serve(Handler, poll_interval=0.05)   # 127.0.0.1 and ::1 (origin "b")
        self.port = self._httpd.port
        return self

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.stop()
            self._httpd = None

    def url(self, path: str, origin: str = "a") -> str:
        host = "127.0.0.1" if origin == "a" else "localhost"
        return f"http://{host}:{self.port}{path}"


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    site: FileSite = None

    def log_message(self, *args):
        pass

    def do_HEAD(self):
        self._route("HEAD")

    def do_GET(self):
        self._route("GET")

    # ---- helpers ---------------------------------------------------------

    def _log(self, method, status):
        host = (self.headers.get("Host") or "").split(":")[0]
        self.site.requests.append(LoggedRequest(
            origin="b" if host == "localhost" else "a", method=method,
            path=urlsplit(self.path).path, status=status,
            byte_range=self.headers.get("Range") or "",
            if_range=self.headers.get("If-Range") or "",
            accept_encoding=self.headers.get("Accept-Encoding") or "",
            has_cookie="Cookie" in self.headers,
            has_referer="Referer" in self.headers))

    def _plain(self, method, status, body=b"", extra=None):
        self._log(method, status)
        self.send_response(status)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if method != "HEAD":
            self.wfile.write(body)

    def _range(self, size):
        """(start, end) inclusive, None for no/ignored range (also an invalid
        one such as 20-10, RFC 9110 14.2), "bad" for 416 (starts past the end)."""
        m = _RANGE.match((self.headers.get("Range") or "").strip())
        if not m or (not m.group(1) and not m.group(2)):
            return None
        if m.group(1):
            start = int(m.group(1))
            if m.group(2) and int(m.group(2)) < start:
                return None
            end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
        else:
            start, end = max(0, size - int(m.group(2))), size - 1
        if start >= size or end < start:
            return "bad"
        return start, end

    @staticmethod
    def _if_range_ok(value, etag, date) -> bool:
        if value.startswith("W/"):
            return False
        if value.startswith('"'):
            return bool(etag) and not etag.startswith("W/") and value == etag
        return bool(date) and value == date

    def _serve(self, method, data, *, ctype="application/octet-stream", etag=None,
               date=None, ranges=True, length=True, head_length=None, extra=None,
               delay=0.0, cut=False):
        size = len(data)
        span = self._range(size) if ranges and method == "GET" else None
        value = self.headers.get("If-Range")
        if span is not None and value is not None and not self._if_range_ok(value, etag, date):
            span = None          # a changed (or unprovable) file: all of it
        if span == "bad":
            self._log(method, 416)
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        status = 206 if span else 200
        body = data[span[0]:span[1] + 1] if span else data
        self._log(method, status)
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        if ranges:
            self.send_header("Accept-Ranges", "bytes")
        if etag:
            self.send_header("ETag", etag)
        if date:
            self.send_header("Last-Modified", date)
        if span:
            self.send_header("Content-Range", f"bytes {span[0]}-{span[1]}/{size}")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        if not length:
            if method == "HEAD":
                self.end_headers()
                return
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for at in range(0, len(body), CHUNK):
                piece = body[at:at + CHUNK]
                self.wfile.write(f"{len(piece):x}\r\n".encode() + piece + b"\r\n")
            self.wfile.write(b"0\r\n\r\n")
            return
        shown = head_length if (method == "HEAD" and head_length is not None) else len(body)
        self.send_header("Content-Length", str(shown))
        self.end_headers()
        if method == "HEAD":
            return
        if cut:
            self.wfile.write(body[:len(body) // 2])
            self.wfile.flush()
            self.close_connection = True
            return
        if delay:
            for at in range(0, len(body), CHUNK):
                self.wfile.write(body[at:at + CHUNK])
                self.wfile.flush()
                time.sleep(delay)
            return
        self.wfile.write(body)

    def _file(self, method, name, **kw):
        site = self.site
        if not site.has(name):
            self._plain(method, 404, b"not found")
            return
        version = kw.pop("version", 1)
        ctype = TYPES.get(name[name.rfind("."):].lower(), "application/octet-stream")
        kw.setdefault("etag", site.etag(name, version))
        kw.setdefault("date", DATES[version])
        self._serve(method, site.content(name, version), ctype=ctype, **kw)

    # ---- routes ----------------------------------------------------------

    def _route(self, method):
        site = self.site
        parts = unquote(urlsplit(self.path).path).strip("/").split("/")
        kind, rest = parts[0], parts[1:]
        name = rest[-1] if rest else ""
        if kind == "f":
            self._file(method, name)
        elif kind == "media":
            if not site.has(name):
                self._plain(method, 404, b"not found")
                return
            self._serve(method, site.content(name), ctype="video/mp4",
                        etag=site.etag(name), date=DATES[1])
        elif kind == "norange":
            self._file(method, name, ranges=False)
        elif kind == "refused":
            self._plain(method, 403, b"forbidden")
        elif kind == "badrange":
            if self.headers.get("Range"):
                self._plain(method, 400, b"bad request")
            else:
                self._file(method, name, ranges=False)
        elif kind == "nohead":
            if method == "HEAD":
                self._plain(method, 405, extra={"Allow": "GET"})
            else:
                self._file(method, name)
        elif kind == "badhead":
            size = len(site.content(name)) if site.has(name) else 0
            self._file(method, name, head_length=size + 1000)
        elif kind == "etagchange":
            version = site.version(name)
            self._file(method, name, version=version)
            if method == "GET":
                with site._lock:
                    site._versions[name] = 2
        elif kind == "weak":
            if not site.has(name):
                self._plain(method, 404, b"not found")
                return
            self._file(method, name, etag="W/" + site.etag(name), date=None)
        elif kind == "chunked":
            self._file(method, name, ranges=False, length=False, etag=None, date=None)
        elif kind == "gzip":
            self._gzip(method, name)
        elif kind == "cd":
            value = DISPOSITIONS.get(name)
            if value is None:
                self._plain(method, 404, b"not found")
                return
            # header bytes go out as latin-1: UTF-8 bytes pass through as-is
            raw = value.encode("utf-8").decode("latin-1")
            self._file(method, "data.bin", extra={"Content-Disposition": raw})
        elif kind == "redirect":
            self._plain(method, 302, extra={"Location": site.url(f"/f/{name}", "b")})
        elif kind == "redirect-scheme":
            self._plain(method, 302, extra={"Location": f"ftp://files.invalid/{name}"})
        elif kind == "once":
            if method == "GET":
                with site._lock:
                    used = name in site._used
                    site._used.add(name)
                if used:
                    self._plain(method, 410, b"this link was used already")
                    return
            self._file(method, name)
        elif kind == "slow":
            self._file(method, name, delay=site.slow_delay)
        elif kind == "drop":
            self._file(method, name, cut=method == "GET" and site.take("drops"))
        elif kind == "busy" and len(rest) == 3 and rest[0].isdigit():
            code, form = int(rest[0]), rest[1]
            if method == "GET" and site.take("busy"):
                after = ("1" if form == "seconds" else
                         email.utils.formatdate(time.time() + 1, usegmt=True))
                self._plain(method, code, b"busy", extra={"Retry-After": after})
            else:
                self._file(method, name)
        elif kind == "fake" and name in FAKE:
            self._serve(method, FAKE[name], ctype="video/mp4",
                        etag='"fake-' + name + '"', date=DATES[1])
        else:
            self._plain(method, 404, b"not found")

    def _gzip(self, method, name):
        site = self.site
        if not site.has(name):
            self._plain(method, 404, b"not found")
            return
        accepted = set()
        for token in (self.headers.get("Accept-Encoding") or "").split(","):
            coding, _, params = token.partition(";")
            q = params.strip().lower()
            if q.startswith("q=") and q[2:].strip() in ("0", "0.0", "0.00", "0.000"):
                continue          # q=0: "not acceptable"
            accepted.add(coding.strip().lower())
        if "gzip" in accepted:
            coded = gzip.compress(site.content(name), mtime=0)
            self._serve(method, coded, etag=site.etag(name)[:-1] + '-gz"',
                        date=DATES[1], extra={"Content-Encoding": "gzip",
                                              "Vary": "Accept-Encoding"})
        else:
            self._file(method, name, extra={"Vary": "Accept-Encoding"})
