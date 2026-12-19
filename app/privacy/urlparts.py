"""Stable URL pieces shared by scrubbing and matching (standard library only).

Nothing here logs or persists request headers, cookies or tokens (FR-009).
"""

from __future__ import annotations

from urllib.parse import unquote, urlparse


# ---------------------------------------------------------------------------
# Stable keys and log/history-safe URLs.
#
# A real site re-signs its URIs on every fetch - in the query string AND in the
# path (`/videoplayback/itag/137/sig/<rotating>/ip/<client address>/...`). A
# key built from the raw string therefore never matches itself, which used to
# cost the audio track (the app picked DEFAULT instead of the browser's
# rendition) and stale log/history urls leaked the signature and the client's
# own address. Both need one normalizer that ignores everything that rotates
# and keeps everything that identifies the rendition.
# ---------------------------------------------------------------------------

# query parameters that change between two fetches of the same playlist: they
# carry the session/signature and must never decide a match
VOLATILE_QUERY_PARAMS = {
    "sig", "signature", "expire", "expires", "session", "sessionid",
    "sess", "token", "key", "nonce", "hdnts", "hdntl", "akamai_token",
    "policy", "st", "e", "id", "lm", "range", "ip", "client", "version",
}

# path pairs whose VALUE rotates or identifies the client: dropped everywhere
PATH_VOLATILE_KEYS = {
    "sig", "lsig", "signature", "sig2", "expire", "expires", "ei", "ip",
    "ipbits", "mt", "met", "lmt", "noclen", "keepalive", "minver", "smsreg",
    "cap", "vph", "vb", "sbp", "alr", "fstar", "sparams", "pcm2", "pcm2cms",
    "sum", "gir", "dur", "clen", "mm", "mn", "ms", "mv", "pl", "c", "cver",
    "cbr", "cbrver", "rn", "rbuf", "htx", "srfvp", "requiressl", "lm",
    "range", "ranges", "source",
}

# path pairs that IDENTIFY the rendition and must survive every rotation
PATH_KEEP_KEYS = {"itag", "id", "xtags", "lang", "acont", "aitags", "mime"}

PATH_KEY_NAMES = PATH_VOLATILE_KEYS | PATH_KEEP_KEYS


def safe_path_segments(path: str) -> list[str]:
    """Path split into stable pieces; volatile `key/value` pairs dropped.

    Pairs render as "key:value", plain segments stay as they are, so a
    `/videoplayback/itag/137/sig/<rot>/ip/2001:db8::1/mime/video/mp4` path
    keeps `videoplayback`, `itag:137`, `mime:video`, `mp4`.
    """
    try:
        parts = urlparse(path)
        if parts.scheme or parts.netloc:
            path = parts.path
    except ValueError:
        pass
    out: list[str] = []
    segs = [s for s in (unquote(p) for p in path.split("/")) if s]
    i = 0
    while i < len(segs):
        name = segs[i].lower()
        if name in PATH_KEY_NAMES:
            value = segs[i + 1] if i + 1 < len(segs) else ""
            i += 2
            if name in PATH_VOLATILE_KEYS:
                continue  # rotating signature, expiry, client address
            out.append(f"{name}:{value}")
            continue
        out.append(segs[i])
        i += 1
    return out
