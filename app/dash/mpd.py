"""Static DASH as HLS.

A static MPD is turned into the playlist TEXT the HLS parser already reads,
so the engine's variant choice, audio choice, sizes, download and assembly
are reused unchanged:

- the MPD (no fragment) -> a master playlist: one variant per video
  Representation, one audio rendition per audio Representation;
- `<mpd url>#haulbay-rep=<id>` -> that Representation's media playlist:
  `EXT-X-MAP` for the init, one part per segment (with its byte range).

Supported: SegmentTemplate ($Number$ with a width, $Time$,
$RepresentationID$, $Bandwidth$, $$; a fixed duration or a SegmentTimeline
with r and r=-1), SegmentList (media ranges), SegmentBase or a bare BaseURL
as ONE ranged file (E19, no sidx parsing), BaseURL at every level. Refused
plainly: a dynamic (live) MPD, any ContentProtection, several Periods, a
DOCTYPE (no entities are ever expanded). Pure: no network."""

from __future__ import annotations

import math
import re
import xml.etree.ElementTree as ET
from urllib.parse import quote, unquote, urljoin

REP = "haulbay-rep="

# the same refusals the HLS parser gives (it raises HlsError for these)
LIVE = ("This looks like a live stream (no end). Recording live streams is not "
        "supported yet - this will be added in a later version.")
PROTECTED = "This video is copy-protected. Haulbay can't download it."
PERIODS = ("This video is made of several parts (periods). Haulbay can't join "
           "them into one file yet.")
UNREADABLE = "Haulbay can't read this video's manifest (DASH)."
# limits against a hostile manifest (a real one is far below)
MAX_SEGMENTS = 200_000
MAX_BYTES = 4 * 1024 * 1024
MAX_SECONDS = 7 * 86400


class DashError(ValueError):
    """A plain-language refusal (turned into HlsError by the caller)."""


def looks_like_mpd(data: bytes) -> bool:
    return b"<MPD" in data[:1024]


def _tag(e) -> str:
    return e.tag.rsplit("}", 1)[-1]


def _kids(e, name: str) -> list:
    return [c for c in e if _tag(c) == name] if e is not None else []


def _kid(e, name: str):
    found = _kids(e, name)
    return found[0] if found else None


_ISO = re.compile(r"^P(?:([\d.]+)D)?(?:T(?:([\d.]+)H)?(?:([\d.]+)M)?(?:([\d.]+)S)?)?$")


def seconds(text: str | None) -> float | None:
    """ISO 8601 durations as DASH writes them (PT1M30.5S, P1DT2H)."""
    m = _ISO.match((text or "").strip())
    if not m or not any(m.groups()):
        return None
    d, h, mi, s = (float(g) if g else 0.0 for g in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + s


def _parse(data: bytes):
    if len(data) > MAX_BYTES or b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise DashError(UNREADABLE)          # never expand entities
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        raise DashError(UNREADABLE) from None
    if _tag(root) != "MPD":
        raise DashError(UNREADABLE)
    if (root.get("type") or "static") != "static":
        raise DashError(LIVE)
    if any(_tag(e) == "ContentProtection" for e in root.iter()):
        raise DashError(PROTECTED)
    periods = _kids(root, "Period")
    if len(periods) > 1:
        raise DashError(PERIODS)
    if not periods:
        raise DashError(UNREADABLE)
    period = periods[0]
    total = seconds(period.get("duration")) or seconds(root.get("mediaPresentationDuration"))
    if not total or not math.isfinite(total) or total > MAX_SECONDS:
        raise DashError(UNREADABLE)
    return root, period, total


def _base(url: str, *levels) -> str:
    for e in levels:
        b = _kid(e, "BaseURL")
        if b is not None and (b.text or "").strip():
            url = urljoin(url, b.text.strip())
    return url


def _kind(aset, rep) -> str:
    for e in (rep, aset):
        ctype = (e.get("contentType") or (e.get("mimeType") or "").split("/")[0]).lower()
        if ctype:
            return ctype
    return ""


def _representations(period):
    for aset in _kids(period, "AdaptationSet"):
        for rep in _kids(aset, "Representation"):
            yield aset, rep


_FILL = re.compile(r"\$(RepresentationID|Number|Time|Bandwidth)(?:%0(\d+)d)?\$|\$\$")


def _clean(value) -> str:
    """An attribute written into generated playlist text: no line breaks,
    no control characters, no quotes."""
    return re.sub(r'[\x00-\x1f\x7f"]', "", str(value or ""))


def _scale(attrs) -> int:
    scale = int(attrs.get("timescale") or 1)
    if scale <= 0:
        raise DashError(UNREADABLE)
    return scale


def _fill(pattern: str, rep, number: int = 0, time: int = 0) -> str:
    def one(m):
        if m.group(0) == "$$":
            return "$"
        name, width = m.group(1), m.group(2)
        if name == "RepresentationID":
            return _clean(rep.get("id"))
        value = {"Number": number, "Time": time, "Bandwidth": int(rep.get("bandwidth") or 0)}[name]
        return str(value).zfill(int(width)) if width else str(value)
    return _FILL.sub(one, pattern)


def _range(text: str | None):
    m = re.match(r"^\s*(\d+)-(\d+)\s*$", text or "")
    if not m:
        return None
    a, b = int(m.group(1)), int(m.group(2))
    return (a, b - a + 1) if b >= a else None


def _merged(levels, name: str):
    """A Segment* element's attributes inherited down the levels (the
    Representation's own win) and the deepest SegmentTimeline."""
    attrs, timeline, found = {}, None, None
    for e in levels:
        el = _kid(e, name)
        if el is not None:
            found = el
            attrs.update(el.attrib)
            timeline = _kid(el, "SegmentTimeline") or timeline
    return (attrs, timeline, found) if found is not None else (None, None, None)


def _segments(period, aset, rep, base: str, total: float):
    """([(uri, seconds, byte_range)], init (uri, byte_range) or None)."""
    levels = (period, aset, rep)
    tmpl, timeline, _el = _merged(levels, "SegmentTemplate")
    if tmpl is not None and tmpl.get("media"):
        scale = _scale(tmpl)
        number = int(tmpl.get("startNumber") or 1)
        init = (urljoin(base, _fill(tmpl["initialization"], rep)), None) \
            if tmpl.get("initialization") else None
        out = []
        if timeline is not None:
            t, end = 0, total * scale
            entries = _kids(timeline, "S")
            for k, s in enumerate(entries):
                t = int(s.get("t", t))
                d = int(s.get("d") or 0)
                r = int(s.get("r") or 0)
                if d <= 0:
                    raise DashError(UNREADABLE)
                # r=-1 repeats up to the next entry's t, else to the period end
                nxt = entries[k + 1].get("t") if k + 1 < len(entries) else None
                stop = int(nxt) if nxt is not None else end
                count = math.ceil((stop - t) / d - 1e-9) if r < 0 else r + 1
                if len(out) + count > MAX_SEGMENTS:
                    raise DashError(UNREADABLE)
                for _ in range(max(0, count)):
                    out.append((urljoin(base, _fill(tmpl["media"], rep, number, t)), d / scale, None))
                    t += d
                    number += 1
        else:
            d = int(tmpl.get("duration") or 0)
            if d <= 0:
                raise DashError(UNREADABLE)
            count = math.ceil(total * scale / d - 1e-9)
            if count > MAX_SEGMENTS:
                raise DashError(UNREADABLE)
            for n in range(count):
                left = total - n * d / scale
                out.append((urljoin(base, _fill(tmpl["media"], rep, number + n, n * d)),
                            min(d / scale, left), None))
        return out, init
    lst, _t, el = _merged(levels, "SegmentList")
    if el is not None:
        scale = _scale(lst)
        d = int(lst.get("duration") or 0) / scale
        ini = _kid(el, "Initialization")
        init = (urljoin(base, ini.get("sourceURL") or ""), _range(ini.get("range"))) \
            if ini is not None else None
        urls = _kids(el, "SegmentURL")
        if len(urls) > MAX_SEGMENTS:
            raise DashError(UNREADABLE)
        out = [(urljoin(base, u.get("media") or ""), d or total / max(1, len(urls)),
                _range(u.get("mediaRange"))) for u in urls]
        return out, init
    # SegmentBase or a bare BaseURL: ONE ranged file
    return [(base, total, None)], None


def _rate(text: str | None) -> str:
    try:
        num, _sep, den = (text or "").partition("/")
        value = float(num) / float(den or 1)
    except (ValueError, ZeroDivisionError):
        return ""
    return f"{value:.3f}" if value > 0 else ""


def _split(url: str) -> tuple[str, str]:
    base, _sep, fragment = url.partition("#")
    return base, fragment


def _master(root, period, mpd_url: str) -> str:
    lines = ["#EXTM3U", "#EXT-X-INDEPENDENT-SEGMENTS"]
    videos, audios = [], []
    for aset, rep in _representations(period):
        kind = _kind(aset, rep)
        if kind == "video":
            videos.append((aset, rep))
        elif kind == "audio":
            audios.append((aset, rep))
    uri = lambda rep: f'{mpd_url}#{REP}{quote(rep.get("id") or "", safe="")}'   # noqa: E731
    # every attribute below goes into generated text: cleaned
    for n, (aset, rep) in enumerate(audios if videos else []):
        lang = _clean(rep.get("lang") or aset.get("lang"))
        name = _clean(lang or rep.get("id") or f"audio {n + 1}")
        lines.append(f'#EXT-X-MEDIA:TYPE=AUDIO,GROUP-ID="aud",NAME="{name}",'
                     + (f'LANGUAGE="{lang}",' if lang else "")
                     + f'DEFAULT={"YES" if n == 0 else "NO"},AUTOSELECT=YES,URI="{uri(rep)}"')
    for aset, rep in (videos or audios):
        attrs = [f'BANDWIDTH={int(rep.get("bandwidth") or 0)}']
        w, h = rep.get("width") or aset.get("width"), rep.get("height") or aset.get("height")
        if w and h:
            attrs.append(f"RESOLUTION={int(w)}x{int(h)}")
        codecs = _clean(rep.get("codecs") or aset.get("codecs"))
        if codecs:
            attrs.append(f'CODECS="{codecs}"')
        rate = _rate(rep.get("frameRate") or aset.get("frameRate"))
        if rate:
            attrs.append(f"FRAME-RATE={rate}")
        if videos and audios:
            attrs.append('AUDIO="aud"')
        lines += ["#EXT-X-STREAM-INF:" + ",".join(attrs), uri(rep)]
    if len(lines) == 2:
        raise DashError(UNREADABLE)
    return "\n".join(lines) + "\n"


def _media(root, period, total: float, mpd_url: str, rep_id: str) -> str:
    for aset, rep in _representations(period):
        if (rep.get("id") or "") != rep_id:
            continue
        base = _base(mpd_url, root, period, aset, rep)
        parts, init = _segments(period, aset, rep, base, total)
        if not parts:
            raise DashError(UNREADABLE)
        target = max(1, math.ceil(max(d for _u, d, _b in parts)))
        lines = ["#EXTM3U", "#EXT-X-VERSION:7", f"#EXT-X-TARGETDURATION:{target}",
                 "#EXT-X-PLAYLIST-TYPE:VOD"]
        if init is not None:
            br = f',BYTERANGE="{init[1][1]}@{init[1][0]}"' if init[1] else ""
            lines.append(f'#EXT-X-MAP:URI="{init[0]}"{br}')
        for url, d, br in parts:
            lines.append(f"#EXTINF:{d:.6f},")
            if br:
                lines.append(f"#EXT-X-BYTERANGE:{br[1]}@{br[0]}")
            lines.append(url)
        lines.append("#EXT-X-ENDLIST")
        return "\n".join(lines) + "\n"
    raise DashError(UNREADABLE)


def to_hls(data: bytes, url: str) -> str:
    """The HLS text for `url`: the master for the MPD itself, a media
    playlist for `<mpd>#haulbay-rep=<id>`. Raises DashError."""
    try:
        root, period, total = _parse(data)
        mpd_url, fragment = _split(url)
        if fragment.startswith(REP):
            return _media(root, period, total, mpd_url, unquote(fragment[len(REP):]))
        return _master(root, period, mpd_url)
    except (ValueError, ArithmeticError, TypeError) as e:   # odd numbers in the manifest
        if isinstance(e, DashError):
            raise
        raise DashError(UNREADABLE) from None
