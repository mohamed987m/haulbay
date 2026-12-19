"""SignedHlsSite: a local HLS site that behaves like a real one.

- Every playlist fetch mints a FRESH signature for every child URI. Query
  style (`?sig=…&expire=…`) for video playlists and segments, path style
  (`/sig/…/expire/…/`) for the audio playlists.
- A signature is valid until its `expire` on a FakeClock; afterwards the URL
  answers 403 (or, by `expiry`, an HTML 200 "expired" page or a JSON 401).
- The master (cookie-gated) lists two audio renditions - a DEFAULT dub and an
  "original" - and two variants with the same height; URIs are mixed relative
  and absolute.
- Two origins on one server: playlists on http://127.0.0.1:<port> (needs the
  session Cookie), segments on http://localhost:<port> (needs a Referer, never
  a cookie) - so Cookie-to-playlist-host scoping is really exercised.
- The English audio playlist is reached through one 302 hop.
- #EXT-X-MEDIA-SEQUENCE is 7 by default; optional AES-128 with the implicit IV
  (sequence number) or an explicit IV; the key is signed and cookie-gated.
- Byte ranges answer 206; realistic content types; every request is logged.
- Size options: `bandwidth_factor` advertises BANDWIDTH (and
  `average_factor` AVERAGE-BANDWIDTH) as a multiple of the REAL average bit
  rate of what a download fetches (video + audio parts + init parts);
  `variable_sizes` pads the media parts with an ISO-BMFF `free` box (players
  skip it) of a size that varies along the playlist, the first part the
  largest; `head` = "ok" answers HEAD with the length, "refuse" with 405.

Content comes from tests/fixture_stream.build_hls_tracks (ffmpeg, fMP4).
"""

from __future__ import annotations

import hashlib
import hmac
import http.server
import itertools
import json
import os
import re
import threading
import time
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

from .loopback import serve

KEY = bytes(range(16))
EXPLICIT_IV = bytes.fromhex("0f0e0d0c0b0a09080706050403020100")
COOKIE = "session=fixture-session"


class FakeClock:
    """Seconds since the epoch; only moves when a test calls advance()."""

    def __init__(self, start: float = 1_800_000_000.0):
        self.now = float(start)
        self._lock = threading.Lock()

    def __call__(self) -> float:
        with self._lock:
            return self.now

    def advance(self, seconds: float) -> None:
        with self._lock:
            self.now += seconds


@dataclass
class LoggedRequest:
    origin: str          # "playlist" (127.0.0.1) or "cdn" (localhost)
    path: str
    status: int
    has_cookie: bool
    has_referer: bool
    sig: str = ""
    age: float | None = None   # seconds since that signature was minted
    byte_range: str = ""


def build_content(work: str, seconds: int = 10, seg: int = 5) -> str:
    """Build the fMP4 tracks once; return the content directory."""
    from fixture_stream import build_hls_tracks

    return build_hls_tracks(work, seconds=seconds, seg=seg)


def _segments(playlist_path: str) -> list[tuple[float, str]]:
    out, dur = [], None
    with open(playlist_path) as f:
        for line in f:
            line = line.strip()
            if line.startswith("#EXTINF:"):
                dur = float(line.split(":", 1)[1].split(",")[0])
            elif line and not line.startswith("#") and dur is not None:
                out.append((dur, line))
                dur = None
    return out


def _encrypt(data: bytes, iv: bytes) -> bytes:
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    padder = padding.PKCS7(128).padder()
    padded = padder.update(data) + padder.finalize()
    enc = Cipher(algorithms.AES(KEY), modes.CBC(iv)).encryptor()
    return enc.update(padded) + enc.finalize()


class SignedHlsSite:
    VARIANTS = (("hi", 900_000), ("lo", 500_000))   # same height, two rates
    AUDIO = (("de", "Deutsch", True), ("en", "English original", False))

    def __init__(self, content_dir: str, *, ttl: float = 60.0,
                 media_sequence: int = 7, aes: str | None = None,
                 expiry: str = "403", clock: FakeClock | None = None,
                 secret: bytes = b"fixture-secret", rotating_token: bool = False,
                 segment_delay: float = 0.0, bandwidth_factor: float | None = None,
                 average_factor: float | None = None, variable_sizes: bool = False,
                 head: str = "ok"):
        # "init" = the key comes before EXT-X-MAP, so the init
        # section is encrypted too (with the explicit IV, as E22 requires)
        assert aes in (None, "implicit", "explicit", "init")
        assert expiry in ("403", "html", "json401")
        self.content = content_dir
        self.ttl = float(ttl)
        self.media_sequence = int(media_sequence)
        self.aes = aes
        self.expiry = expiry
        # every master fetch puts a NEW value of a parameter
        # the app does not know as volatile ("tok") into the variant URLs,
        # so URL keys differ between two fetches
        self.rotating_token = rotating_token
        self.segment_delay = float(segment_delay)    # seconds per segment
        self._master_fetches = 0
        self.clock = clock or FakeClock()
        self._secret = secret
        self._counter = itertools.count(1)
        self._issued: dict[str, tuple[str, float, float]] = {}  # sig -> (path, expire, minted)
        self._lock = threading.Lock()
        self.requests: list[LoggedRequest] = []
        self.tracks = {"v": _segments(os.path.join(content_dir, "v.m3u8")),
                       "a": _segments(os.path.join(content_dir, "a.m3u8"))}
        assert head in ("ok", "refuse")
        self.variable_sizes = bool(variable_sizes)
        self.head = head
        self._httpd = None
        self.bandwidth_factor = bandwidth_factor
        self.average_factor = average_factor

    # ---- sizes ----------------------------------------------

    def padding(self, track: str, name: str) -> int:
        """Bytes of the `free` box added to a media part (0 without
        variable_sizes): the first part gets the most, then a 4-step wave."""
        if not self.variable_sizes or name.startswith("init-"):
            return 0
        index = [n for _d, n in self.tracks[track]].index(name)
        return 60_000 if index == 0 else (index % 4) * 15_000

    def raw_bytes(self, tracks=("v", "a")) -> int:
        """What a download of these tracks fetches: every part and init part
        as served (padding and encryption included)."""
        total = 0
        for track in tracks:
            total += len(self.segment_bytes(track, f"init-{track}.mp4") or b"")
            for _d, name in self.tracks[track]:
                total += len(self.segment_bytes(track, name) or b"")
        return total

    def real_bitrate(self) -> int:
        """Bits per second of everything a download fetches."""
        seconds = sum(d for d, _n in self.tracks["v"])
        return int(self.raw_bytes() * 8 / seconds)

    # ---- lifecycle -------------------------------------------------------

    def start(self) -> "SignedHlsSite":
        site = self

        class Handler(_Handler):
            pass

        Handler.site = site
        self._httpd = serve(Handler)      # 127.0.0.1 and ::1: "localhost" is the CDN
        port = self._httpd.port
        self.playlist_origin = f"http://127.0.0.1:{port}"
        self.cdn_origin = f"http://localhost:{port}"
        self.master_url = self.playlist_origin + "/watch/master.m3u8"
        self.page_url = "https://video.example.invalid/watch?v=fixture"
        return self

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.stop()
            self._httpd = None

    def capture_headers(self) -> dict:
        """What the browser would have sent for the master playlist."""
        return {"Cookie": COOKIE, "Referer": self.page_url,
                "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) Firefox/140.0"}

    # ---- signing ---------------------------------------------------------

    def _mint(self, path: str) -> tuple[str, int]:
        expire = int(self.clock() + self.ttl)
        n = next(self._counter)
        sig = hmac.new(self._secret, f"{path}|{expire}|{n}".encode(),
                       hashlib.sha256).hexdigest()[:24]
        with self._lock:
            self._issued[sig] = (path, float(expire), self.clock())
        return sig, expire

    def sign_query(self, path: str) -> str:
        sig, expire = self._mint(path)
        return f"{path}?sig={sig}&expire={expire}"

    def sign_path(self, base: str, leaf: str) -> str:
        """/a/en + index.m3u8 -> /a/en/sig/<s>/expire/<e>/index.m3u8"""
        sig, expire = self._mint(f"{base}/{leaf}")
        return f"{base}/sig/{sig}/expire/{expire}/{leaf}"

    def check(self, signed_path: str, sig: str) -> tuple[bool, float | None]:
        with self._lock:
            entry = self._issued.get(sig)
        if not entry:
            return False, None
        path, expire, minted = entry
        age = self.clock() - minted
        return path == signed_path and self.clock() <= expire, age

    # ---- documents -------------------------------------------------------

    def master_text(self) -> str:
        with self._lock:
            self._master_fetches += 1
            fetch_no = self._master_fetches
        lines = ["#EXTM3U", "#EXT-X-VERSION:7", "#EXT-X-INDEPENDENT-SEGMENTS"]
        for lang, name, default in self.AUDIO:
            if lang == "en":   # reached through one 302 hop
                uri = "/hop/a/en"
            else:
                uri = self.cdn_origin + self.sign_path(f"/a/{lang}", "index.m3u8")
            lines.append(
                f'#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="{name}",'
                f'LANGUAGE="{lang}",DEFAULT={"YES" if default else "NO"},'
                f'AUTOSELECT=YES,URI="{uri}"')
        for name, bandwidth in self.VARIANTS:
            average = ""
            if self.bandwidth_factor:
                bandwidth = int(self.real_bitrate() * self.bandwidth_factor)
            if self.average_factor:
                average = f"AVERAGE-BANDWIDTH={int(self.real_bitrate() * self.average_factor)},"
            lines.append(f'#EXT-X-STREAM-INF:BANDWIDTH={bandwidth},{average}'
                         f'RESOLUTION=640x480,CODECS="avc1.64001e,mp4a.40.2",'
                         f'AUDIO="aud"')
            signed = self.sign_query(f"/v/{name}/index.m3u8")
            if self.rotating_token:
                signed += f"&tok=t{fetch_no}x{fetch_no * 7919 % 1000}"
            # mixed: the first variant relative, the second absolute on the CDN
            lines.append(signed.lstrip("/").replace("v/", "../v/", 1)
                         if name == "hi" else self.cdn_origin + signed)
        return "\n".join(lines) + "\n"

    def media_text(self, track: str) -> str:
        segs = self.tracks[track]
        target = max(int(d + 0.999) for d, _ in segs)
        lines = ["#EXTM3U", "#EXT-X-VERSION:7", f"#EXT-X-TARGETDURATION:{target}",
                 f"#EXT-X-MEDIA-SEQUENCE:{self.media_sequence}",
                 "#EXT-X-PLAYLIST-TYPE:VOD"]
        if self.aes == "init":
            key_uri = self.playlist_origin + self.sign_query("/key.bin")
            lines.append(f'#EXT-X-KEY:METHOD=AES-128,URI="{key_uri}",IV=0x{EXPLICIT_IV.hex()}')
        lines.append(f'#EXT-X-MAP:URI="{self.cdn_origin}'
                     f'{self.sign_query(f"/seg/{track}/init-{track}.mp4")}"')
        if self.aes in ("implicit", "explicit"):
            key_uri = self.playlist_origin + self.sign_query("/key.bin")
            iv = f",IV=0x{EXPLICIT_IV.hex()}" if self.aes == "explicit" else ""
            lines.append(f'#EXT-X-KEY:METHOD=AES-128,URI="{key_uri}"{iv}')
        for dur, name in segs:
            lines.append(f"#EXTINF:{dur:.6f},")
            lines.append(self.cdn_origin + self.sign_query(f"/seg/{track}/{name}"))
        lines.append("#EXT-X-ENDLIST")
        return "\n".join(lines) + "\n"

    def segment_bytes(self, track: str, name: str) -> bytes | None:
        path = os.path.join(self.content, os.path.basename(name))
        if not os.path.isfile(path):
            return None
        with open(path, "rb") as f:
            data = f.read()
        pad = self.padding(track, name)
        if pad:   # an ISO-BMFF "free" box: size (4 bytes) + type + zeros
            data += pad.to_bytes(4, "big") + b"free" + bytes(pad - 8)
        if self.aes == "init":
            data = _encrypt(data, EXPLICIT_IV)
        elif self.aes and not name.startswith("init-"):
            index = [n for _d, n in self.tracks[track]].index(name)
            iv = (EXPLICIT_IV if self.aes == "explicit"
                  else (self.media_sequence + index).to_bytes(16, "big"))
            data = _encrypt(data, iv)
        return data

    def statuses(self, origin: str | None = None) -> list[int]:
        return [r.status for r in self.requests
                if origin is None or r.origin == origin]


_PATH_SIGNED = re.compile(r"^(?P<base>/a/[a-z]+)/sig/(?P<sig>[0-9a-f]+)/"
                          r"expire/(?P<exp>\d+)/(?P<leaf>[\w.]+)$")


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    site: SignedHlsSite = None  # set per server

    def log_message(self, *args):
        pass

    def _origin(self) -> str:
        host = (self.headers.get("Host") or "").split(":")[0]
        return "cdn" if host == "localhost" else "playlist"

    def _log(self, status, sig="", age=None):
        self.site.requests.append(LoggedRequest(
            origin=self._origin(), path=urlsplit(self.path).path, status=status,
            has_cookie="Cookie" in self.headers,
            has_referer="Referer" in self.headers, sig=sig, age=age,
            byte_range=self.headers.get("Range") or ""))

    def _send(self, status, body: bytes, ctype: str, extra=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _expired(self, sig="", age=None):
        mode = self.site.expiry
        if mode == "html":
            self._log(200, sig, age)
            self._send(200, b"<html><body>This link has expired.</body></html>",
                       "text/html; charset=utf-8")
        elif mode == "json401":
            self._log(401, sig, age)
            self._send(401, json.dumps({"error": "expired"}).encode(),
                       "application/json")
        else:
            self._log(403, sig, age)
            self._send(403, b"forbidden", "text/plain")

    def _deny(self, status=403):
        self._log(status)
        self._send(status, b"forbidden", "text/plain")

    def _cookie_ok(self) -> bool:
        return COOKIE in (self.headers.get("Cookie") or "")

    def do_HEAD(self):
        """A part's length without its body (or 405)."""
        site = self.site
        parts = urlsplit(self.path)
        path, query = parts.path, parse_qs(parts.query)
        sig = (query.get("sig") or [""])[0]
        if not path.startswith("/seg/") or site.head == "refuse":
            self._log(405)
            self.send_response(405)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        ok, age = site.check(path, sig)
        _seg, track, name = path.split("/", 3)[1:]
        data = site.segment_bytes(track, name) if ok else None
        status = 200 if data is not None else 403
        self._log(status, sig, age)
        self.send_response(status)
        self.send_header("Content-Length", str(len(data) if data is not None else 0))
        self.end_headers()

    def do_GET(self):  # noqa: C901 - one small router
        site = self.site
        parts = urlsplit(self.path)
        path, query = parts.path, parse_qs(parts.query)
        playlist = "application/vnd.apple.mpegurl"

        if path == "/watch/master.m3u8":
            if self._origin() != "playlist" or not self._cookie_ok():
                return self._deny()
            body = site.master_text().encode()
            self._log(200)
            return self._send(200, body, playlist)

        if path == "/hop/a/en":
            target = site.cdn_origin + site.sign_path("/a/en", "index.m3u8")
            self._log(302)
            return self._send(302, b"", "text/plain", {"Location": target})

        m = _PATH_SIGNED.match(path)
        if m:   # audio media playlist, path-style signature
            ok, age = site.check(f"{m['base']}/{m['leaf']}", m["sig"])
            if not ok:
                return self._expired(m["sig"], age)
            if not self.headers.get("Referer"):
                return self._deny()
            self._log(200, m["sig"], age)
            return self._send(200, site.media_text("a").encode(), playlist)

        sig = (query.get("sig") or [""])[0]
        if path.startswith("/v/") and path.endswith("/index.m3u8"):
            ok, age = site.check(path, sig)
            if not ok:
                return self._expired(sig, age)
            if self._origin() == "playlist" and not self._cookie_ok():
                return self._deny()
            self._log(200, sig, age)
            return self._send(200, site.media_text("v").encode(), playlist)

        if path == "/key.bin":
            ok, age = site.check(path, sig)
            if not ok:
                return self._expired(sig, age)
            if not self._cookie_ok():
                return self._deny()
            self._log(200, sig, age)
            return self._send(200, KEY, "application/octet-stream")

        if path.startswith("/seg/"):
            if site.segment_delay and "init-" not in path:
                time.sleep(site.segment_delay)
            ok, age = site.check(path, sig)
            if not ok:
                return self._expired(sig, age)
            if self._origin() != "cdn" or not self.headers.get("Referer"):
                return self._deny()
            _seg, track, name = path.split("/", 3)[1:]
            data = site.segment_bytes(track, name)
            if data is None:
                return self._deny(404)
            ctype = "video/mp4" if name.endswith(".mp4") else "application/octet-stream"
            rng = self.headers.get("Range") or ""
            m2 = re.match(r"bytes=(\d+)-(\d*)$", rng)
            if m2:
                start = int(m2.group(1))
                end = int(m2.group(2)) if m2.group(2) else len(data) - 1
                chunk = data[start:end + 1]
                self._log(206, sig, age)
                return self._send(206, chunk, ctype, {
                    "Content-Range": f"bytes {start}-{end}/{len(data)}",
                    "Accept-Ranges": "bytes"})
            self._log(200, sig, age)
            return self._send(200, data, ctype, {"Accept-Ranges": "bytes"})

        return self._deny(404)
