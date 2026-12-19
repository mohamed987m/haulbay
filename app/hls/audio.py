"""Choosing the audio track the browser plays from a master's renditions."""

from __future__ import annotations

import logging

from .keys import stable_url_key
from .playlist import Rendition

log = logging.getLogger("haulbay")


# ---------------------------------------------------------------------------
# Choosing the audio track the BROWSER plays.
#
# A master lists the original plus dubbed tracks in several languages; the
# browser plays the one picked in its audio menu, so the app must follow the
# playlist the tab actually loaded. DEFAULT=YES is a hint the SITE sends for
# its preferred locale - it is regularly the dub - so it is the third-best
# rule, never the first.
# ---------------------------------------------------------------------------


def _rendition_desc(r: Rendition) -> str:
    return (f"({r.group_id}, {r.name}, {r.language or '-'}, "
            f"default={'YES' if r.default else 'NO'}, "
            f"autoselect={'YES' if r.autoselect else 'NO'})")


def choose_audio(renditions: list[Rendition], *, group: str | None = None,
                 tab_playlists=(), want_key: tuple | None = None,
                 log_choice: bool = True) -> tuple[Rendition | None, str, str]:
    """Pick the audio rendition the browser is playing.

    Returns (rendition, rule, warning). The rule that decided is one of
    `browser` (a playlist the tab loaded matches the rendition), `original`
    (NAME/CHARACTERISTICS say so), `default`, `first`, `user` (the dialog's
    choice, carried in as a stable key) or `none` (no renditions at all).

    `warning` is set when nothing could verify the choice (rule `default` or
    `first`) while the group holds several languages - never let a silent dub
    through without telling the user.
    """
    cands = [r for r in renditions
             if r.type.upper() == "AUDIO" and r.uri
             and (not group or r.group_id == group)]
    if not cands:
        return None, "none", ""

    chosen: Rendition | None = None
    rule = "first"

    if want_key is not None:
        for r in cands:
            if stable_url_key(r.uri) == want_key:
                chosen, rule = r, "user"
                break

    if chosen is None and tab_playlists:
        # entries may carry their load time as (url, at): most recent first,
        # so a track the user switched to mid-play beats the stale one
        # a saved link file brings (url, at) back from JSON as a list
        ordered = []
        for item in tab_playlists:
            if isinstance(item, (list, tuple)):
                if len(item) != 2:
                    continue
                url, at = item
            else:
                url, at = item, 0
            if not isinstance(url, str) or not url:
                continue
            if not isinstance(at, (int, float)) or isinstance(at, bool):
                at = 0
            ordered.append((url, at))
        ordered.sort(key=lambda p: p[1], reverse=True)
        for url, _at in ordered:
            try:
                key = stable_url_key(url)
            except (ValueError, TypeError, AttributeError):
                continue
            for r in cands:
                if stable_url_key(r.uri) == key:
                    chosen, rule = r, "browser"
                    break
            if chosen is not None:
                break

    if chosen is None:
        for r in cands:
            original = ("original" in (r.name or "").lower()
                        or "original" in (r.characteristics or "").lower())
            if original:
                chosen, rule = r, "original"
                break

    if chosen is None:
        for r in cands:
            if r.default:
                chosen, rule = r, "default"
                break

    if chosen is None:
        chosen, rule = cands[0], "first"

    languages = {(r.language or "").lower() for r in cands}
    languages.discard("")
    warning = ""
    if rule in ("default", "first") and len(languages) >= 2:
        warning = ("Could not tell which audio your browser plays "
                   f"(picked '{chosen.name}'). Check the Audio choice in the "
                   "download dialog.")

    if log_choice:
        log.info("audio renditions %s | variant audio group %r | chose %r by rule %s",
                 " ".join(_rendition_desc(r) for r in cands),
                 group or "", chosen.name, rule)
    return chosen, rule, warning


def choose_variant_audio(renditions: list[Rendition], variant, **kw):
    """The audio track for a chosen variant. Renditions belong
    only to the variants that name their group; a variant without an AUDIO
    group carries its own (muxed) audio and gets no separate track."""
    group = getattr(variant, "audio_group", None)
    if not group:
        return None, "none", ""
    return choose_audio(renditions, group=group, **kw)
