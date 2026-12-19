"""The browser request a stream was detected with (headers, user agent), and
how it is replayed (FR-002). Credentials are scoped to the playlist's host."""

from __future__ import annotations

from dataclasses import dataclass, field
from urllib.parse import urlsplit

from ..privacy.scrub import is_secret_header, mask_ips

HOP_HEADERS = {
    "host", "content-length", "connection", "keep-alive", "proxy-authenticate",
    "proxy-authorization", "te", "trailer", "transfer-encoding", "upgrade",
    "accept-encoding", ":authority", ":method", ":path", ":scheme", "cookie2",
}
# Only meaningful for the site that issued them: replayed to the playlist's
# host alone, never to CDNs or third-party key servers.
SENSITIVE_HEADERS = {"cookie", "authorization"}


def host_of(url: str) -> str:
    return (urlsplit(url).hostname or "").lower()


@dataclass
class Capture:
    headers: dict[str, str] = field(default_factory=dict)
    user_agent: str = ""
    captured_at: float = 0.0
    origin_host: str = ""  # host of the playlist the browser captured

    def replay(self, target_url: str | None = None) -> dict[str, str]:
        """Headers to replay for a request to target_url.

        Cookie and Authorization are only sent back to the playlist's own
        host; Referer, Origin, User-Agent and the rest go to every host
        (playlists, variants, CDNs, key servers) because they carry no
        credentials and many sites check them anyway.
        """
        target = host_of(target_url) if target_url else ""
        same_host = not (target and self.origin_host and target != self.origin_host)
        out: dict[str, str] = {}
        for k, v in self.headers.items():
            lk = k.lower()
            if lk in HOP_HEADERS or not v:
                continue
            if is_secret_header(lk) and not same_host:
                continue
            out[k] = v
        if self.user_agent and "user-agent" not in {k.lower() for k in out}:
            out["User-Agent"] = self.user_agent
        return out

    def scrub(self) -> None:
        self.headers.clear()
        self.user_agent = ""

    def __repr__(self) -> str:
        """Header NAMES only: values (cookies, tokens, the user agent) never
        reach a log line, a traceback or a test failure message."""
        names = ", ".join(sorted(self.headers, key=str.lower))
        return (f"Capture(headers=[{names}], user_agent="
                f"{'<set>' if self.user_agent else '<none>'}, "
                f"captured_at={self.captured_at!r}, "
                f"origin_host={mask_ips(self.origin_host)!r})")

    __str__ = __repr__
