"""The Download window's Subtitles row:
None, then the stream's subtitle tracks, then the subtitle
files the page loaded; the chosen one goes inside the video as a switchable
track."""

from __future__ import annotations

import re
from urllib.parse import unquote, urlsplit

from PySide6.QtWidgets import QComboBox

from ..util import ISO_639_2

_CODES = set(ISO_639_2) | set(ISO_639_2.values())
# a signed token as a file name: long, letters mixed with digits (as privacy/scrub)
_TOKEN = re.compile(r"(?=[\w-]*[A-Za-z])(?=[\w-]*\d)[\w-]{20,}")


def make(form) -> QComboBox:
    combo = QComboBox()
    combo.setAccessibleName("Subtitles")
    combo.addItem("None", None)
    form.addRow("Subtitles:", combo)
    return combo


def _folder(url: str) -> str:
    return (url or "").split("?", 1)[0].split("#", 1)[0].rsplit("/", 1)[0]


def page_choices(page, own=()) -> list[dict]:
    """The page's subtitle files ({url, at} from the add-on), newest first,
    as choices; a file in the folder of one of the stream's own tracks is a
    part of that track and is not listed. The language is the file name's
    last word when it is a language code ("ep-en.vtt" -> "en")."""
    folders = {_folder(t.get("uri", "")) for t in own}
    out, seen = [], set()

    def at(s):
        try:
            return float(s.get("at") or 0)
        except (TypeError, ValueError):
            return 0.0

    for s in sorted((s for s in page or [] if isinstance(s, dict)), key=at, reverse=True):
        url = s.get("url")
        if not isinstance(url, str) or urlsplit(url).scheme not in ("http", "https") \
                or url in seen or _folder(url) in folders:
            continue
        seen.add(url)
        # review: a token-like name is never shown, nor control or bidi marks
        name = "".join(c for c in unquote(urlsplit(url).path.rsplit("/", 1)[-1])
                       if c.isprintable())[:80]
        if not name or _TOKEN.fullmatch(name.rsplit(".", 1)[0]):
            name = "subtitles"
        words = re.split(r"[^a-z]+", name.rsplit(".", 1)[0].lower())
        language = words[-1] if words and words[-1] in _CODES else ""
        out.append({"label": f"From the page: {name}", "name": name, "language": language,
                    "uri": url, "default": False, "page": True})
    return out


def fill(combo: QComboBox, res, page=None) -> None:
    """The probe's tracks, then the page's files; the user's pick is kept,
    else the stream's own default track, else (no track of its own) the
    newest page file."""
    before = combo.currentData()
    combo.clear()
    combo.addItem("None", None)
    own = list(getattr(res, "subtitle_choices", None) or []) if res and res.ok else []
    tracks = own + page_choices(page, own)
    for t in tracks:
        combo.addItem(t["label"], t)
    uris = [t["uri"] for t in tracks]
    if isinstance(before, dict) and before.get("uri") in uris:
        combo.setCurrentIndex(uris.index(before["uri"]) + 1)
    else:
        default = [i for i, t in enumerate(tracks) if t["default"]]
        if not own and tracks:
            default = [0]                      # the newest page file, the stream has none
        combo.setCurrentIndex(default[0] + 1 if default else 0)
    combo.setEnabled(bool(tracks))


def chosen(combo: QComboBox) -> dict:
    """What the job needs: {"subtitle_uri", "subtitle_lang"} ("" for None)."""
    data = combo.currentData() or {}
    return {"subtitle_uri": data.get("uri", ""), "subtitle_lang": data.get("language", "")}
