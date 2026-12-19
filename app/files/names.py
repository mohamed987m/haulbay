"""File names of file jobs: the name from
`Content-Disposition` (`filename*` RFC 8187 before `filename`, RFC 6266
4.3), else the URL path, else "download" + the MIME type's extension; then
made safe: the last path segment only, no control characters, no leading
dots, no `.`/`..`/`~`, no `<>:"|?*` (also invalid on Windows), no device
names, at most 255 UTF-8 bytes with the extension kept."""

from __future__ import annotations

import mimetypes
import re
from urllib.parse import unquote, unquote_to_bytes, urlsplit

from ..util import windows_safe

FALLBACK = "download"
MAX_BYTES = 240      # room for " (1)" and the part suffix in 255 bytes
_RESERVED = re.compile(r'[<>:"|?*]')
_PARAM = re.compile(r'\s*;\s*([A-Za-z0-9!#$&+.^_`|~-]+\*?)\s*=\s*("(?:[^"\\]|\\.)*"|[^;]*)')


def _params(header: str) -> dict:
    out: dict = {}
    for key, value in _PARAM.findall(";" + (header or "").split(";", 1)[-1]
                                     if ";" in (header or "") else ""):
        key = key.lower()
        if key in out:              # a duplicate makes the header invalid (RFC 6266 4.1)
            return {}
        value = value.strip()
        if value.startswith('"') and value.endswith('"') and len(value) >= 2:
            value = re.sub(r"\\(.)", r"\1", value[1:-1])
        out[key] = value
    return out


def _ext_value(value: str) -> str | None:
    """RFC 8187: charset'language'percent-encoded; UTF-8 and ISO-8859-1."""
    charset, sep, rest = value.partition("'")
    _lang, sep2, encoded = rest.partition("'")
    if not (sep and sep2) or charset.lower() not in ("utf-8", "iso-8859-1"):
        return None
    if re.search(r"%(?![0-9A-Fa-f]{2})", encoded):
        return None
    try:
        return unquote_to_bytes(encoded).decode(charset.lower())
    except UnicodeDecodeError:
        return None


def from_disposition(header: str) -> str | None:
    """The name a `Content-Disposition` header gives, or None."""
    params = _params(header)
    if "filename*" in params:
        name = _ext_value(params["filename*"])
        if name:
            return name
    name = params.get("filename")
    if not name:
        return None
    try:   # the HTTP library hands raw UTF-8 bytes as latin-1 text
        return name.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return name


def from_url(url: str) -> str | None:
    try:
        path = urlsplit(url).path
    except ValueError:
        return None
    last = unquote(path.rsplit("/", 1)[-1])
    return last or None


def clean(name: str | None, fallback: str = FALLBACK) -> str:
    """A name that cannot leave its folder (RFC 6266 4.3)."""
    name = re.split(r"[/\\]", name or "")[-1]
    name = "".join(ch for ch in name if ch.isprintable())
    name = _RESERVED.sub("_", name).strip().lstrip(".").strip()
    if name in ("", "~"):
        name = fallback
    _stem, dot, ext = name.rpartition(".")
    if len(name.encode("utf-8")) > MAX_BYTES:
        tail = ("." + ext) if dot and len(ext.encode("utf-8")) < 16 else ""
        head = name[:len(name) - len(tail)]
        while len((head + tail).encode("utf-8")) > MAX_BYTES:
            head = head[:-1]
        name = head.rstrip() + tail
    return windows_safe(name) or fallback      # the device name before the first dot, no trailing dot or space


_HEXISH = re.compile(r"[0-9A-Fa-f-]{16,}")


# fixed, because Windows reads `mimetypes` from its registry (differs per machine)
_MEDIA_EXT = {"video/mp4": ".mp4", "video/webm": ".webm", "video/x-matroska": ".mkv",
              "video/mp2t": ".ts", "video/quicktime": ".mov", "audio/mp4": ".m4a",
              "audio/mpeg": ".mp3", "audio/webm": ".webm", "audio/ogg": ".ogg"}
GENERIC = ("application/octet-stream", "binary/octet-stream")
_NUMBERS = re.compile(r"[0-9.]+")     # "4.1234567.1.0" names nothing


def ext_of(mime: str) -> str:
    """The extension a type names; none for a generic type (never ".bin")."""
    kind = (mime or "").split(";")[0].strip().lower()
    if kind in GENERIC:
        return ""
    return _MEDIA_EXT.get(kind) or mimetypes.guess_extension(kind) or ""


_REAL_EXT = re.compile(r"[A-Za-z0-9]{1,5}")     # "001" of a split archive counts
HEAD = 400       # bytes read to know a file's kind (a TS packet is 188)
_VIDEO_BRANDS = (b"iso", b"mp4", b"avc1", b"dash", b"M4V ", b"3gp", b"3g2", b"f4v", b"mmp4", b"MSNV")
_OWN_EXTS = {"mp4", "m4v", "m4a", "mkv", "webm", "mov", "ts", "avi", "flv", "wmv", "mp3", "7z"}


def _known_ext(tail: str) -> bool:
    """An extension the system knows, or the number of a split part ("001")."""
    return (tail.isdigit() or tail.lower() in _OWN_EXTS
            or any(mimetypes.guess_type("x." + tail.lower())))


def ext_of_bytes(head: bytes) -> str:
    """The media kind the first bytes show (MP4/M4A/MOV, WebM/MKV,
    MPEG-TS), else ""."""
    if head[4:8] == b"ftyp":
        brand = head[8:12]
        if brand in (b"M4A ", b"M4B "):
            return ".m4a"
        if brand == b"qt  ":
            return ".mov"
        # review: only video brands; an image (avif, heic, mif1) has an ftyp box too
        return ".mp4" if brand.startswith(_VIDEO_BRANDS) else ""
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return ".webm" if b"webm" in head[:64] else ".mkv"
    if len(head) > 376 and head[0] == head[188] == head[376] == 0x47:
        return ".ts"
    return ""


def add_extension(name: str, ext: str) -> str:
    """`name` + `ext` when the name has no real extension (none, a word such
    as "my.video.title", or numbers only such as "4.1234567.1"); a name with a
    known extension or a split part ("x.7z.001") is kept."""
    _stem, dot, tail = name.rpartition(".")
    if not ext or (dot and _REAL_EXT.fullmatch(tail) and _known_ext(tail)
                   and not _NUMBERS.fullmatch(name)):
        return name
    return name + ext


def meaningless(name: str, mime: str = "") -> bool:
    """A video or audio file whose name says
    nothing: no extension, a hex/UUID stem, or only digits and dots (also for
    a generic type). Names such as `episode12.mp4`
    or any non-media file are kept."""
    stem, dot, ext = (name or "").rpartition(".")
    if not dot:
        stem, ext = name or "", ""
    media = ("video/", "audio/")
    kind = (mime or "").split(";")[0].strip().lower()
    if _NUMBERS.fullmatch(name or "") and (kind.startswith(media) or kind in GENERIC):
        return True
    if not kind.startswith(media):     # a site may say octet-stream for a .mp4
        kind = (mimetypes.guess_type("x." + ext)[0] or "") if ext else ""
    if not kind.startswith(media):
        return False
    return not ext or bool(_HEXISH.fullmatch(stem))


SHAPES = ("empty", "address", "fallback", "digits", "hex", "token", "words")
_ADDRESS = re.compile(r"(?i)^(www\.|[a-z0-9-]+(\.[a-z0-9-]+)+/)")
_SHAPE_DIGITS = re.compile(r"[0-9._ -]+")
_LETTER_DIGIT = re.compile(r"[A-Za-z](?=[0-9])|[0-9](?=[A-Za-z])")
_LOWER_UPPER = re.compile(r"[a-z](?=[A-Z])")


def shape(text: str | None) -> str:
    """One word of SHAPES for what a title or
    a name looks like, never any of its text (log lines only). A known
    extension is left out first. shortcut: `token` is a guess (letters and
    digits mixed 4+ times, or 3+ lower-to-upper changes); all-lowercase
    random letters read as `words`."""
    t = (text or "").strip()
    if not t:
        return "empty"
    if "://" in t or _ADDRESS.match(t):
        return "address"
    stem, dot, tail = t.rpartition(".")
    if not (dot and stem and _REAL_EXT.fullmatch(tail) and _known_ext(tail)):
        stem = t
    if stem.lower() in (FALLBACK, "video", "file"):
        return "fallback"
    if _SHAPE_DIGITS.fullmatch(stem):
        return "digits"
    if _HEXISH.fullmatch(stem):
        return "hex"
    if re.fullmatch(r"[A-Za-z0-9_-]{6,}", stem) and (
            len(_LETTER_DIGIT.findall(stem)) >= 4 or len(_LOWER_UPPER.findall(stem)) >= 3):
        return "token"
    return "words"


def change_facts(before: str, after: str, limit: int = 120) -> str:
    """"cleaned=yes" when cleaning changed or dropped
    characters, "cut=yes" when the byte limit shortened the name; no text."""
    b = (before or "").strip()
    cut = len(b.encode("utf-8")) > limit
    cleaned = bool(b) and not (after and b.startswith(after))
    return f"cleaned={'yes' if cleaned else 'no'} cut={'yes' if cut else 'no'}"


def title_name(title: str) -> str:
    """The page title as a file name ("" when there is none): a slash is no
    folder ("Part 1/3"), an address is no title (review)."""
    if "://" in (title or ""):
        return ""
    return re.sub(r"[/\\]+", "-", title or "").strip(" -")


def with_title(name: str, mime: str, title: str) -> str:
    """The page's title + the extension (the name's, else the MIME type's)
    when `name` is meaningless and a title exists; else `name`."""
    title = title_name(title)
    if not title or not meaningless(name, mime):
        return name
    _stem, dot, ext = name.rpartition(".")
    real = dot and not _NUMBERS.fullmatch(name)
    return title + ("." + ext if real else ext_of(mime))


def name_facts(disposition: str, url: str, mime: str, title: str = "",
               pieced: bool = False) -> str:
    """Which rule named a file (as pick_name, or the
    pieced rule of engine_file) and what the address name looked like.
    Fixed words and numbers only."""
    address = "" if pieced else (from_url(url) or "")
    if from_disposition(disposition):
        rule = "disposition"
    elif pieced:
        rule = "title" if title_name(title) else "fallback"
    elif address:
        rule = "title" if with_title(address, mime, title) != address else "address"
    else:
        rule = "fallback"
    _stem, dot, tail = address.rpartition(".")
    ext = bool(dot and _REAL_EXT.fullmatch(tail) and _known_ext(tail))
    yes = {True: "yes", False: "no"}
    return (f"name from={rule} address_name shape={shape(address)} len={len(address)} "
            f"ext={yes[ext]} meaningless={yes[bool(address) and meaningless(address, mime)]} "
            f"title={'set' if title_name(title) else 'empty'}")


def pick_name(disposition: str, url: str, mime: str, title: str = "") -> str:
    """The first of: Content-Disposition, the URL path (the page's title
    instead when that path is meaningless), "download" + the
    extension of the MIME type; made safe."""
    name = from_disposition(disposition)
    if not name:
        name = from_url(url)
        if name:
            name = with_title(name, mime, title)
    if not name:
        name = FALLBACK + ext_of(mime)
    return clean(name)
