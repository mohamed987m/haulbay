"""The versioned resume record of a file job: total, validator, the URL key without its query, the name and
the byte ranges on disk. Pure (de)serialise; the work folder stores it.
Never a full URL, a cookie or a token."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field

VERSION = 1
KIND = "file"
VALIDATORS = ("etag", "date", "")


@dataclass
class FileRecord:
    total: int
    validator_kind: str = ""     # "etag" (strong only), "date", "" (none: no resume)
    validator: str = ""
    url_key: str = ""            # host + path, no query
    name: str = ""
    done: list = field(default_factory=list)


def dumps(rec: FileRecord) -> str:
    return json.dumps({"version": VERSION, "kind": KIND, **asdict(rec)}, indent=1)


def loads(text: str) -> FileRecord | None:
    """A record, or None for anything odd (never raises)."""
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("version") != VERSION or data.get("kind", "") != KIND:
        return None
    total = data.get("total")
    if not isinstance(total, int) or isinstance(total, bool) or total <= 0:
        return None
    done = data.get("done") or []
    if not isinstance(done, list) or not all(
            isinstance(r, list) and len(r) == 2 and all(isinstance(x, int) for x in r)
            and 0 <= r[0] <= r[1] < total for r in done):
        return None
    kind = data.get("validator_kind") or ""
    strings = [data.get(k) or "" for k in ("validator", "url_key", "name")]
    if kind not in VALIDATORS or not all(isinstance(s, str) for s in strings):
        return None
    return FileRecord(total, kind, strings[0], strings[1], strings[2], done)
