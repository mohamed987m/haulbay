"""The resume decision. Pure: no I/O.

A kept download may be continued with a fresh link when the fresh stream is
the same one: the same video variant (by its attributes or its position in
the master, never by its URL), the same audio track (name and language),
the same number of parts and the same duration for every part, and the same
range and mode. URL keys are only a hint: a site re-signs and rotates
unlisted tokens in every URL, so a different URL alone never blocks a
resume.

`choose_variant` is the ONE variant choice for a fresh start, a resume check
and Continue: the variant the dialog chose (found again by
URI, attributes or index), else the typed quality label, else the highest.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..hls import variants as hls_variants

TOLERANCE = 0.05     # seconds a part's duration may differ


@dataclass
class ResumeInspection:
    """What the UI shows when a fresh link arrives for a kept download."""
    matches: bool
    reasons: list[str] = field(default_factory=list)
    quality: str = ""
    duration: float | None = None
    segment_count: int = 0
    old_segment_count: int = 0
    new_key: str = ""
    old_key: str = ""

    @property
    def verdict(self) -> str:
        if self.matches:
            return "The new link matches the kept download."
        return "The new link does not match the kept download."

    @property
    def detail(self) -> str:
        if not self.reasons:
            return self.verdict
        return self.verdict + " " + " ".join(self.reasons)


@dataclass
class Decision:
    matches: bool
    reasons: list[str] = field(default_factory=list)   # in words, for the UI
    hints: list[str] = field(default_factory=list)     # never block a resume


def label(variant) -> str:
    """"720p60" as a player names it (or "900k" when the frame is unknown)."""
    return hls_variants.quality_label(variant)


def choose_variant(master, *, quality: str = "", variant_uri: str = "",
                   attrs: dict | None = None, index: int | None = None,
                   quiet: bool = False):
    """(variant, rule). rule: the match_variant rule when the dialog chose a
    variant, "label" for a typed quality, "highest" otherwise. None when the
    master lists no variant with a URI."""
    if variant_uri or attrs or index is not None:
        return hls_variants.match_variant(master, variant_uri or "",
                                          attrs=attrs, index=index, quiet=quiet)
    variants = sorted((v for v in master.variants if v.uri),
                      key=lambda v: (v.height, v.bandwidth), reverse=True)
    if not variants:
        return None, "none"
    want = (quality or "").lower().strip()
    if want:
        for v in variants:
            # the raw height: a quality typed or kept by an older version
            if want in (label(v).lower(), f"{v.height}p"):
                return v, "label"
        for v in variants:
            if label(v).lower() in want or want in label(v).lower():
                return v, "label"
    return variants[0], "highest"


def variant_identity(*, resolution, height, bandwidth, codecs, index) -> dict:
    """ONE description of a chosen quality (resume.json and the same-video
    check alike): attributes and index, never a URL."""
    return {
        "resolution": resolution or "",
        "height": int(height or 0),
        "bandwidth": int(bandwidth or 0),
        "codecs": codecs or "",
        "index": index,
    }


def variant_identity_from_attrs(attrs: dict | None, index: int | None) -> dict:
    """The same description from the download dialog's quality attributes
    (`hls.probe.Quality.attrs`) and its index in the master."""
    attrs = attrs or {}
    return variant_identity(resolution=attrs.get("resolution"),
                            height=attrs.get("height"),
                            bandwidth=attrs.get("bandwidth"),
                            codecs=attrs.get("codecs"), index=index)


def audio_identity(name: str | None, language: str | None) -> dict:
    return {"name": name or "", "language": (language or "").lower()}


def identity(master, variant, audio_rend) -> dict:
    """The stream identity stored in resume.json (no URL in it)."""
    out: dict = {"variant": None, "audio": None}
    if master is not None and variant is not None:
        index = next((i for i, v in enumerate(master.variants) if v is variant), None)
        out["variant"] = variant_identity(
            resolution=variant.resolution, height=variant.height,
            bandwidth=variant.bandwidth, codecs=variant.codecs, index=index)
    if audio_rend is not None:
        out["audio"] = audio_identity(audio_rend.name, audio_rend.language)
    return out


def same_variant(old, new) -> bool | None:
    """True/False when both sides know the variant; None when one does not."""
    """True/False when both sides know the variant; None when one does not."""
    if old is None and new is None:
        return True              # a media playlist without a master, both times
    if old is None or new is None:
        return None
    if old.get("height") and new.get("height"):
        same = (old.get("height") == new.get("height")
                and old.get("bandwidth") == new.get("bandwidth"))
        if old.get("codecs") and new.get("codecs"):
            same = same and old.get("codecs") == new.get("codecs")
        return same
    if old.get("index") is not None and new.get("index") is not None:
        return old.get("index") == new.get("index")
    return old.get("bandwidth") == new.get("bandwidth")


def same_audio(old, new) -> bool | None:
    if old is None and new is None:
        return True
    if old is None or new is None:
        return None
    return (old.get("name") == new.get("name")
            and old.get("language") == new.get("language"))


def decide(saved: dict | None, fresh: dict) -> Decision:
    """Compare a kept download's resume.json with what a download of the
    fresh link would fetch. Both are `hls.planner.descriptor` dicts; a
    descriptor written by an older version has no `identity` (it still loads)."""
    if not saved:
        return Decision(False, ["The kept folder has no saved stream details."])
    reasons: list[str] = []
    hints: list[str] = []
    old_count = int(saved.get("segment_count") or 0)
    if old_count != fresh.get("segment_count"):
        reasons.append(f"The new stream has {fresh.get('segment_count')} parts; "
                       f"the kept download has {old_count}.")
    old_d = saved.get("durations") or {}
    new_d = fresh.get("durations") or {}
    for track in ("v", "a"):
        a, b = old_d.get(track) or [], new_d.get(track) or []
        try:
            changed = len(a) != len(b) or any(
                abs(float(x) - float(y)) > TOLERANCE for x, y in zip(a, b))
        except (TypeError, ValueError):
            changed = True
        if changed:
            reasons.append("At least one part's duration changed by more than "
                           "0.05 seconds, so the kept parts may not line up.")
            break
    if ((saved.get("range") or [None, None]) != (fresh.get("range") or [None, None])
            or saved.get("mode") != fresh.get("mode")):
        reasons.append("The saved range or download mode changed.")
    old_id = saved.get("identity")
    new_id = fresh.get("identity") or {}
    if old_id is None:
        # written by an older version: only the URL keys say which variant it was
        if saved.get("variant") != fresh.get("variant"):
            hints.append("The video link changed (the site may re-sign it).")
        if saved.get("audio") != fresh.get("audio"):
            hints.append("The audio link changed (the site may re-sign it).")
    else:
        same = same_variant(old_id.get("variant"), new_id.get("variant"))
        if same is False:
            reasons.append("The video variant changed.")
        same = same_audio(old_id.get("audio"), new_id.get("audio"))
        if same is False:
            reasons.append("The audio track changed.")
        if saved.get("variant") != fresh.get("variant"):
            hints.append("The video link changed (the site may re-sign it).")
    return Decision(not reasons, reasons, hints)
