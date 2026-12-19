"""Small shared helpers: time formats, sizes.

Nothing here logs or persists request headers, cookies or tokens (FR-009).
"""

from __future__ import annotations

import re


class TimeParseError(ValueError):
    pass


_DUR_RE = re.compile(r"^(?:(\d+(?:\.\d+)?)\s*h)?(?:(\d+(?:\.\d+)?)\s*m)?(?:(\d+(?:\.\d+)?)\s*s)?$", re.I)


def parse_time(text: str | None) -> float | None:
    """Accept HH:MM:SS, MM:SS, plain seconds and '95m'-style sums (FR-013).

    Empty/blank input returns None. Raises TimeParseError with a plain
    language message on anything else.
    """
    if text is None:
        return None
    text = text.strip()
    if not text:
        return None
    if ":" in text:
        parts = text.split(":")
        if len(parts) > 3:
            raise TimeParseError("Too many ':' parts - use HH:MM:SS at most.")
        total = 0.0
        for part in parts:
            part = part.strip()
            if not re.fullmatch(r"\d+(\.\d+)?", part):
                raise TimeParseError(f"'{text}' is not a valid time - use HH:MM:SS, MM:SS, seconds or like '95m'.")
            total = total * 60 + float(part)
        return total
    if re.fullmatch(r"\d+(\.\d+)?", text):
        return float(text)
    m = _DUR_RE.match(text)
    if m and any(m.groups()):
        h, mi, s = (float(g) if g else 0.0 for g in m.groups())
        return h * 3600 + mi * 60 + s
    raise TimeParseError(f"'{text}' is not a valid time - use HH:MM:SS, MM:SS, seconds or like '95m'.")


def format_time(seconds: float | None) -> str:
    """'H:MM:SS' (hour omitted when zero), always two digit minutes/seconds."""
    if seconds is None:
        return ""
    seconds = max(0, int(round(seconds)))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def format_hms(seconds: float | None) -> str:
    """Fixed 'HH:MM:SS', used for filename brackets."""
    if seconds is None:
        return ""
    seconds = max(0, int(round(seconds)))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


# ---------------------------------------------------------------------------
# ISO 639 - the file's language tag is the ISO 639-2/B code MP4 expects, while
# a master playlist usually names the language with the two-letter code.
# ---------------------------------------------------------------------------

ISO_639_2 = {
    "en": "eng", "es": "spa", "fr": "fra", "de": "deu", "it": "ita",
    "pt": "por", "ja": "jpn", "ko": "kor", "zh": "zho", "ru": "rus",
    "ar": "ara", "hi": "hin", "nl": "nld", "sv": "swe", "no": "nor",
    "nb": "nob", "nn": "nno", "da": "dan", "fi": "fin", "pl": "pol",
    "cs": "ces", "sk": "slk", "sl": "slv", "hr": "hrv", "sr": "srp",
    "el": "ell", "he": "heb", "tr": "tur", "hu": "hun", "ro": "ron",
    "uk": "ukr", "vi": "vie", "th": "tha", "id": "ind", "ms": "msa",
    "tl": "fil", "ta": "tam", "te": "tel", "fa": "fas", "ur": "urd",
    "bn": "ben", "pa": "pan", "mr": "mar", "gu": "guj", "kn": "kan",
    "ml": "mal", "si": "sin", "km": "khm", "lo": "lao", "my": "mya",
    "ne": "nep", "ca": "cat", "gl": "glg", "eu": "eus", "is": "isl",
    "ga": "gle", "cy": "cym", "sq": "sqi", "mk": "mkd", "bg": "bul",
    "be": "bel", "kk": "kaz", "uz": "uzb", "hy": "hye", "ka": "kat",
    "az": "aze", "af": "afr", "sw": "swa", "am": "amh", "mt": "mlt",
    "et": "est", "lv": "lav", "lt": "lit", "bs": "bos", "lb": "ltz",
}


def iso_639_2(code: str | None) -> str:
    """'en' -> 'eng'; a three-letter code survives; anything else is 'und'."""
    code = (code or "").strip().lower()
    if not code:
        return "und"
    if code in ISO_639_2:
        return ISO_639_2[code]
    if len(code) == 3 and code.isalpha():
        return code
    return "und"


def human_size(n: float | int) -> str:
    n = float(n or 0)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if n < 1024 or unit == "TiB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return f"{n:.1f} TiB"


def human_speed(bytes_per_s: float) -> str:
    return human_size(bytes_per_s) + "/s"


def format_eta(seconds: float | None) -> str:
    if seconds is None:
        return ""
    seconds = max(0, int(seconds))
    m, s = divmod(seconds, 60)
    if m >= 60:
        h, m = divmod(m, 60)
        return f"{h}h {m:02d}m"
    return f"{m:02d}:{s:02d}"


# Windows device names, with or without an extension (CON, con.mp4, LPT9);
# here so that app/core/naming.py and app/files/names.py share one rule
_RESERVED = re.compile(r"^(CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])$", re.IGNORECASE)


def windows_safe(name: str) -> str:
    """No trailing dot or space; a device name gets an underscore
    (con.mp4 -> con_.mp4), so the file works on Windows too."""
    name = name.rstrip(". ")
    stem, dot, rest = name.partition(".")
    bare = stem.rstrip()        # Windows ignores spaces before the extension
    if _RESERVED.match(bare):
        name = f"{bare}_{stem[len(bare):]}{dot}{rest}"
    return name
