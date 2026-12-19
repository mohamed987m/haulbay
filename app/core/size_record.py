"""The per-job size record: what the
size estimate saw and showed for one download, so the estimator can be
tuned on real streams.

`<state>/logs/sizes/<job id>.json` (folder 0700, file 0600, written atomically;
only with the Settings switch "Keep detailed logs" on)
holds the kind, the container, the tracks (part count, summed durations,
byte ranges, EXT-X-BITRATE), the declared rates, the sampled part
positions and sizes, every shown total as [run, seconds since that run
started, total, quality code], the parts total and the final file size.
It NEVER holds a URL, host, path, file name or title: only numbers and
fixed words. The newest KEEP records are kept. A Continue (also after a
restart) appends a run to the same record.

Nothing here raises into the engine: a record that cannot be read is
started again, one that cannot be written is only a lost measurement, and
the engine glue catches everything else. A plan with other tracks than the
kept record (the stream changed) starts the record again (`restarts`). Shown totals are saved at most every SAVE_EVERY seconds (a
kill loses at most that much); plan and finish save at once."""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path

from ..platform import paths
from . import diag
from ..store.atomic import write_atomic

log = logging.getLogger(__name__)

VERSION = 1
KEEP = 200
SAVE_EVERY = 5.0          # seconds between saves of shown totals
MAX_SHOWN = 2000          # shown totals kept per record (a bound, not a goal)
QUALITY_WORDS = {0: "real", 1: "rough", 2: "sampled", 3: "measured"}
TRACK_WORDS = {"v": "video", "a": "audio"}


# diagnostics (Settings, on for a new install; app/logging_setup.apply_diagnostics):
# only then is a record written to disk
ENABLED = False


def folder() -> Path:
    return paths.state_dir() / "logs" / "sizes"


def _path(job_id) -> Path:
    return folder() / f"{int(job_id)}.json"


def _new(kind: str) -> dict:
    return {"version": VERSION, "kind": kind, "container": None, "mode": None,
            "tracks": [], "declared": {"bandwidth": None, "average_bandwidth": None},
            "samples": {}, "runs": 0, "restarts": 0, "shown": [],
            "parts_total": None, "file_size": None, "sample_why": None,
            "check": None, "parts": {}, "reused": 0}


def _number(value):
    """An int or float (never a bool), else None."""
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _clean(data, kind: str = "hls") -> dict | None:
    """A record as read from disk, every field type-checked: a field of the
    wrong type gets its default, a malformed row is dropped. None when it is
    not a record of this version at all."""
    if not isinstance(data, dict) or data.get("version") != VERSION:
        return None
    out = _new(kind)
    for key in ("kind", "container", "mode"):
        if isinstance(data.get(key), str):
            out[key] = data[key]
    for key in ("runs", "restarts", "reused"):
        if isinstance(data.get(key), int) and not isinstance(data.get(key), bool):
            out[key] = max(0, data[key])
    for key in ("parts_total", "file_size"):
        out[key] = _number(data.get(key))
    if isinstance(data.get("tracks"), list):
        out["tracks"] = [t for t in data["tracks"] if isinstance(t, dict)]
    if isinstance(data.get("declared"), dict):
        out["declared"] = {k: _number(data["declared"].get(k))
                           for k in ("bandwidth", "average_bandwidth")}
    if isinstance(data.get("samples"), dict):
        out["samples"] = {
            str(k): [r for r in v if isinstance(r, list) and len(r) == 2
                     and all(_number(x) is not None for x in r)]
            for k, v in data["samples"].items() if isinstance(v, list)}
    if isinstance(data.get("sample_why"), str) and len(data["sample_why"]) <= 40:
        out["sample_why"] = data["sample_why"]
    out["check"] = _clean_check(data.get("check"))
    if isinstance(data.get("parts"), dict):
        out["parts"] = {str(k)[:2]: [int(x) for x in v if _number(x) is not None][:MAX_PARTS]
                        for k, v in data["parts"].items() if isinstance(v, list)}
    if isinstance(data.get("shown"), list):
        out["shown"] = [r for r in data["shown"] if isinstance(r, list) and len(r) == 4
                        and all(_number(x) is not None for x in r)]
    return out


CHECK_NUMBERS = ("head", "head_length", "get", "range_total", "get_length", "bytes")
CHECK_WORDS = ("encoding", "verdict")
MAX_PARTS = 20000          # part sizes kept per track (a bound, not a goal)


def _clean_check(check) -> dict | None:
    """The diagnosis of the old HEAD-first checks, numbers and
    short fixed words only (never a URL, host or header text)."""
    if not isinstance(check, dict):
        return None
    out = {k: _number(check.get(k)) for k in CHECK_NUMBERS}
    out["content_range"] = bool(check.get("content_range"))
    for k in CHECK_WORDS:
        value = check.get(k)
        out[k] = value[:20] if isinstance(value, str) and \
            value.replace(" ", "").replace("-", "").isalnum() else None
    return out


def _load(job_id) -> dict | None:
    try:
        data = json.loads(_path(job_id).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return _clean(data)


class SizeRecord:
    """One job's record; thread-safe (the part workers report shown totals)."""

    def __init__(self, job_id, data: dict, clock=time.monotonic, fresh=False):
        self.job_id = int(job_id)
        self._folder = folder()    # fixed at open: a later path change never moves it
        self._data = data
        self._clock = clock
        self._lock = threading.Lock()
        self._fresh = fresh
        self._data["runs"] += 1
        self._run = self._data["runs"]
        self._t0 = clock()
        self._saved_at: float | None = None
        self._shown_saved = False

    @property
    def data(self) -> dict:
        with self._lock:
            return json.loads(json.dumps(self._data))

    def plan(self, tracks: list, *, bandwidth, average_bandwidth, mode: str) -> None:
        """The planned tracks (see `track_rows`) and the declared rates."""
        tracks = [dict(t) for t in tracks]
        with self._lock:
            if self._data["tracks"] and self._data["tracks"] != tracks:
                # another stream under the same job (it changed, or another
                # quality): the earlier numbers describe something else
                self._data.update(samples={}, shown=[], parts_total=None,
                                  file_size=None, restarts=self._data["restarts"] + 1)
            self._data["tracks"] = tracks
            kinds = {t.get("container") for t in tracks}
            self._data["container"] = kinds.pop() if len(kinds) == 1 else "mixed"
            self._data["declared"] = {"bandwidth": _number(bandwidth) or None,
                                      "average_bandwidth": _number(average_bandwidth) or None}
            self._data["mode"] = mode
        self.save()

    def samples(self, sizes: dict | None, why: str | None = None) -> None:
        """The sampled parts: track -> [[part index, bytes], ...], and why
        the sampling stopped (budget, refused, ...)."""
        with self._lock:
            if why:
                self._data["sample_why"] = str(why)[:40]
            if not sizes:
                return
            self._data["samples"] = {
                name: [[int(p), int(s)] for p, s in zip(t.positions, t.samples)]
                for name, t in sizes.items()}

    def reused(self, count: int) -> None:
        """How many measured parts this run reused in their place."""
        with self._lock:
            self._data["reused"] = max(0, int(count or 0))

    def check(self, facts) -> None:
        with self._lock:
            self._data["check"] = _clean_check(facts)

    def parts(self, progress: dict) -> None:
        """The bytes of every part on disk, per track, in part
        order (numbers only), from `job.size_progress`."""
        with self._lock:
            self._data["parts"] = {
                str(name)[:2]: [int(row[4][p]) for p in sorted(row[4])][:MAX_PARTS]
                for name, row in (progress or {}).items()
                if len(row) > 4 and isinstance(row[4], dict)}

    def shown(self, total, quality) -> None:
        """A total the user was shown, with the seconds since this run began."""
        if not total:
            return
        now = self._clock()
        with self._lock:
            rows = self._data["shown"]
            if rows and rows[-1][0] == self._run and rows[-1][2:] == [int(total), int(quality)]:
                return                    # the same total again: nothing new shown
            if len(rows) >= MAX_SHOWN:
                rows[:] = rows[::2]       # a long download: thin out, keep the span
            rows.append([self._run, round(now - self._t0, 2), int(total), int(quality)])
            # the run's first total at once, then at most every SAVE_EVERY;
            # claimed here, under the lock, so parallel workers save once
            due = (not self._shown_saved or self._saved_at is None
                   or now - self._saved_at >= SAVE_EVERY)
            self._shown_saved = True
            if due:
                self._saved_at = now
        if due:
            self.save()

    def finish(self, *, parts_total, file_size) -> None:
        with self._lock:
            self._data["parts_total"] = int(parts_total) if parts_total else None
            self._data["file_size"] = int(file_size) if file_size else None
            data = dict(self._data)
        if self.save():         # detailed logs on: one plain line for users' logs too
            logging.getLogger("haulbay").info("%s", summary_line(self.job_id, data))

    def save(self) -> bool:
        if not ENABLED:
            return False
        try:
            with self._lock:
                body = json.dumps(self._data, separators=(",", ":")).encode()
                self._saved_at = self._clock()
            paths.ensure_private_dir(self._folder)
            write_atomic(self._folder / f"{self.job_id}.json", body, 0o600)
        except (OSError, TypeError, ValueError) as e:
            log.info("size record not saved: %s",
                     getattr(e, "strerror", None) or type(e).__name__)
            return False
        if self._fresh:
            self._fresh = False
            prune(where=self._folder)
        return True


def open_for(job_id, kind: str = "hls", clock=time.monotonic) -> SizeRecord:
    """The job's record: the kept one with a new run, else a new one."""
    data = _load(job_id)
    if data is None:
        return SizeRecord(job_id, _new(kind), clock, fresh=True)
    return SizeRecord(job_id, data, clock)


def prune(keep: int = KEEP, where: Path | None = None) -> None:
    """Keep only the newest `keep` records (by modification time)."""
    where = where if where is not None else folder()
    try:
        files = [(p.stat().st_mtime, p) for p in where.glob("*.json")]
    except OSError:
        return
    files.sort(key=lambda item: item[0], reverse=True)
    for _mtime, p in files[keep:]:
        try:
            p.unlink()
        except OSError:
            pass


def track_rows(streams, durations: dict, part_counts: dict) -> list[dict]:
    """The record's track list from the planned (name, MediaPlaylist) pairs,
    the planned part durations and the planned part counts per track."""
    rows = []
    for name, pl in streams:
        rows.append({
            "name": name,
            "container": "fmp4" if pl.init_map else "ts",
            "parts": int(part_counts.get(name, 0)),
            "seconds": round(sum(durations.get(name) or []), 3),
            "byte_ranges": bool(any(s.byte_range for s in pl.segments)
                                or (pl.init_map and pl.init_map[1])),
            "bitrate_tag": bool(getattr(pl, "has_bitrate", False)),
        })
    return rows


def parts_total(progress: dict) -> int:
    """Raw bytes on disk from `job.size_progress` (parts + init parts)."""
    return sum(int(row[1]) + int(row[3] or 0) for row in (progress or {}).values())


# ---- the engine's glue: a no-op without a record, and it never raises -----

def _quietly(what: str, call, *args, **kwargs) -> None:
    """A measurement must never fail or stop a download."""
    try:
        call(*args, **kwargs)
    except Exception as e:      # noqa: BLE001 - only a lost measurement
        log.info("size record: %s skipped (%s)", what, type(e).__name__)


def _begin(job, streams, durations, v_tasks, a_tasks, variant) -> None:
    job.size_record = None
    if job.id is None:
        return
    counts: dict = {}
    for task in (*v_tasks, *a_tasks):
        if task.track != "i":
            counts[task.track] = counts.get(task.track, 0) + 1
    rows = track_rows(streams, durations, counts)
    record = open_for(job.id, kind="hls")
    record.plan(rows, bandwidth=getattr(variant, "bandwidth", 0),
                average_bandwidth=getattr(variant, "average_bandwidth", 0),
                mode=job.mode)
    job.size_record = record
    record.shown(job.size_estimate, job.size_quality)
    record.reused(getattr(job, "size_reused", 0))
    note_samples(job)


def begin(job, streams, durations: dict, v_tasks, a_tasks, variant) -> None:
    """At planning: open the job's record (a new run) with the plan, and the
    total the row shows already (the dialog's or the kept one)."""
    _quietly("plan", _begin, job, streams, durations, v_tasks, a_tasks, variant)


def note_samples(job) -> None:
    """The parts the Download window measured, why it got no total, and
    the diagnosis of the old checks."""
    if job.size_record is not None:
        _quietly("samples", lambda: job.size_record.samples(
            getattr(job, "size_measured", None), getattr(job, "size_why", "") or None))
        if getattr(job, "size_check", None):
            _quietly("check", lambda: job.size_record.check(job.size_check))


def note_shown(job, total, quality) -> None:
    _quietly("diag shown", _diag_shown, job, total)
    if job.size_record is not None:
        _quietly("shown", lambda: job.size_record.shown(total, quality))


def note_end(job) -> None:
    """The run ended (done, stopped, failed): save what is not saved yet."""
    diag.write(lambda: _end_line(job, "stopped", None))
    if job.size_record is not None:
        _quietly("parts", lambda: job.size_record.parts(job.size_progress))
        _quietly("save", lambda: job.size_record.save())


def note_finish(job, file_size) -> None:
    diag.write(lambda: _end_line(job, "done", file_size))
    if job.size_record is not None:
        _quietly("parts", lambda: job.size_record.parts(job.size_progress))
        _quietly("finish", lambda: job.size_record.finish(
            parts_total=parts_total(job.size_progress), file_size=file_size))


# ---- diagnostic lines, always written, with or without a record --

_DIAG_LOCK = threading.Lock()       # parallel part workers show totals


def note_plan_start(job, start_total) -> None:
    """Before the plan's estimate: a new run's bookkeeping, so a total shown
    at the plan (the window's, or the kept parts') is its first."""
    with _DIAG_LOCK:
        again = job.size_diag is not None
        job.size_diag = {"start": start_total, "again": again, "first": None, "at": None,
                         "last": None, "moves": 0, "ended": False}


def note_plan(job, v_tasks, a_tasks, start_quality) -> None:
    """What this run's size starts from (after the plan's estimate).
    `start` is the total the row had before the plan: the Download window's
    on a first run, else the last run's or the one kept over a restart."""
    def line():
        d = job.size_diag or {}
        start_total = d.get("start")
        tasks = [t for t in (*v_tasks, *a_tasks) if t.track != "i"]
        known = sum(1 for t in tasks if t.skip)
        reused = int(job.size_reused or 0)
        crypt = any(t.key is not None and (t.key.method or "NONE").upper() != "NONE"
                    for t in tasks)
        first = job.size_estimate
        why = "none" if first else ("no-parts" if not known else "track-without-part")
        quality = QUALITY_WORDS.get(start_quality, "none") if start_total else "none"
        return (f"diag job {job.id}: size plan parts v={sum(t.track == 'v' for t in tasks)} "
                f"a={sum(t.track == 'a' for t in tasks)} known={known} "
                f"(window={reused} kept={known - reused}) encrypted={'yes' if crypt else 'no'} "
                f"start_total={diag.mib(start_total)} start_quality={quality} "
                f"run={'again' if d.get('again') else 'first'} "
                f"first_total={diag.mib(first)} why={why}")
    diag.write(line)


def _diag_shown(job, total) -> None:
    with _DIAG_LOCK:
        d = job.size_diag
        if d is None or not total or d["ended"]:
            return
        if d["first"] is None:
            from .size_estimate import media_share
            share = media_share(job)
            d["first"], d["at"] = total, (None if share is None else round(share * 100))
        elif total != d["last"]:
            d["moves"] += 1
        d["last"] = total


def _end_line(job, how: str, file_size) -> str:
    """Once per run: the shown totals against the parts and the file."""
    with _DIAG_LOCK:
        d = job.size_diag
        if d is None or d["ended"]:
            return ""
        d["ended"] = True
    parts = parts_total(job.size_progress)
    ratio = f"{file_size / parts:.3f}" if file_size and parts else "none"
    at = "none" if d["at"] is None else f"{d['at']}%"
    return (f"diag job {job.id}: size end {how} shown first={diag.mib(d['first'])} at={at} "
            f"last={diag.mib(d['last'])} moves={d['moves']} parts={diag.mib(parts)} "
            f"file={diag.mib(file_size)} file/parts={ratio} "
            f"start_said={diag.mib(d['start'])}")


# ---- the report (python3 -m app.main --size-report) ------------------------

def load_recent(n: int = 20) -> list[dict]:
    """The newest `n` readable records, newest first."""
    try:
        files = sorted(folder().glob("*.json"), key=lambda p: p.stat().st_mtime,
                       reverse=True)
    except OSError:
        return []
    out = []
    for p in files:
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        data = _clean(data)
        if data is not None:
            out.append(data)
        if len(out) >= n:
            break
    return out


def _mib(n) -> str:
    return f"{n / (1024 * 1024):.1f} MiB"


def _rate(bps) -> str:
    return f"{bps / 1e6:.2f} Mbit/s" if bps else "none"


def _one(n: int, data: dict) -> str:
    tracks = ", ".join(
        f"{TRACK_WORDS.get(t.get('name'), 'track')} {t.get('parts', 0)} parts "
        f"{t.get('seconds', 0):.0f} s" for t in data.get("tracks") or []) or "no tracks"
    declared = data.get("declared") or {}
    flags = data.get("tracks") or []
    byte_ranges = "yes" if any(t.get("byte_ranges") for t in flags) else "no"
    bitrate = "yes" if any(t.get("bitrate_tag") for t in flags) else "no"
    samples = ", ".join(f"{TRACK_WORDS.get(k, k)} {len(v)}"
                        for k, v in (data.get("samples") or {}).items()) or "none"
    if data.get("sample_why"):
        samples += f" (stopped: {data['sample_why']})"
    shown = data.get("shown") or []
    lines = [
        f"{n}. {data.get('kind')} {data.get('container')} {data.get('mode')}, "
        f"{tracks}; declared {_rate(declared.get('bandwidth'))} peak, "
        f"{_rate(declared.get('average_bandwidth'))} average; byte ranges "
        f"{byte_ranges}, EXT-X-BITRATE {bitrate}; runs {data.get('runs', 0)}"]
    drops = sum(1 for (_r, _t, a, _q), (_r2, _t2, b, _q2) in zip(shown, shown[1:])
                if b < a * 0.95)
    if shown:
        _run, secs, first, quality = shown[0]
        lines.append(
            f"   samples: {samples}; shown {len(shown)} times (first {_mib(first)} "
            f"{QUALITY_WORDS.get(quality, quality)} at {secs:.1f} s), "
            f"drops over 5 %: {drops}")
    else:
        lines.append(f"   samples: {samples}; no total was shown")
    lines += _check_line(data.get("check")) + _parts_line(data.get("parts"))
    parts, size = data.get("parts_total"), data.get("file_size")
    if parts:
        end = f"   parts total {_mib(parts)}, file {_mib(size) if size else 'not written'}"
        if shown:
            end += f", first shown off by {(shown[0][2] - parts) / parts * 100:+.1f} %"
        lines.append(end)
    else:
        lines.append("   not finished")
    return "\n".join(lines)


def summary_line(job_id, data: dict) -> str:
    """ONE plain line for the detailed log: the stream, the
    samples, the first and last shown totals and how far off they were, and
    when the shown total stayed within 5 % of the real one. Numbers only."""
    tracks = ", ".join(
        f"{TRACK_WORDS.get(t.get('name'), 'track')} {t.get('parts', 0)} parts "
        f"{t.get('seconds', 0):.0f} s" for t in data.get("tracks") or []) or "no tracks"
    samples = ", ".join(f"{TRACK_WORDS.get(k, k)} {len(v)}"
                        for k, v in (data.get("samples") or {}).items()) or "none"
    if data.get("sample_why"):
        samples += f" (stopped: {data['sample_why']})"
    declared = (data.get("declared") or {}).get("bandwidth")
    out = [f"size job {job_id}: {data.get('kind')} {data.get('container')} "
           f"{data.get('mode')}; {tracks}; declared {_rate(declared)}; "
           f"samples {samples}; reused {data.get('reused', 0)}; runs {data.get('runs', 0)}"]
    shown, real = data.get("shown") or [], data.get("parts_total")
    if shown:
        first, last = shown[0], shown[-1]
        out.append(f"shown {len(shown)} times, first {_mib(first[2])} "
                   f"{QUALITY_WORDS.get(first[3], first[3])}, last {_mib(last[2])}")
        if real:
            off = lambda row: (row[2] - real) / real * 100      # noqa: E731
            out.append(f"first off {off(first):+.1f} %, last off {off(last):+.1f} %")
            close = len(shown)
            while close and abs(off(shown[close - 1])) <= 5:
                close -= 1
            out.append(f"within 5 % after {shown[close][1]:.0f} s (run {shown[close][0]})"
                       if close < len(shown) else "never within 5 %")
    check = (data.get("check") or {}).get("verdict")
    if check:
        out.append(f"range check {check}")
    out.append(f"parts {_mib(real) if real else '-'}, file "
               f"{_mib(data['file_size']) if data.get('file_size') else '-'}")
    return "; ".join(out)


def _check_line(check) -> list[str]:
    """One line: the old HEAD-first checks on one part."""
    if not check:
        return []
    def n(v):
        return "-" if v is None else str(v)
    return [f"   check: HEAD {n(check.get('head'))} length {n(check.get('head_length'))}, "
            f"ranged GET {n(check.get('get'))} "
            f"({'Content-Range ' + n(check.get('range_total')) if check.get('content_range') else 'no Content-Range'}), "
            f"part {n(check.get('bytes'))} bytes, encoding {check.get('encoding') or 'none'}: "
            f"{check.get('verdict') or '?'}"]


def _parts_line(parts) -> list[str]:
    """One line: how alike the downloaded parts are: count,
    smallest, median, largest, and how alike neighbours are (the lag-1
    correlation; near 1 means the nearest-parts estimate works well)."""
    out = []
    for name, sizes in (parts or {}).items():
        if len(sizes) < 2:
            continue
        s = sorted(sizes)
        mean = sum(sizes) / len(sizes)
        var = sum((x - mean) ** 2 for x in sizes)
        cov = sum((a - mean) * (b - mean) for a, b in zip(sizes, sizes[1:]))
        alike = f"{cov / var:.2f}" if var else "1.00"
        out.append(f"{TRACK_WORDS.get(name, 'track')} {len(sizes)} (smallest "
                   f"{s[0] / 1024:.0f} KiB, median {s[len(s) // 2] / 1024:.0f} KiB, "
                   f"largest {s[-1] / 1024:.0f} KiB, neighbours alike {alike})")
    return ["   parts: " + "; ".join(out)] if out else []


def count() -> int:
    try:
        return sum(1 for _p in folder().glob("*.json"))
    except OSError:
        return 0


def report(records: list[dict], total: int | None = None) -> str:
    if not records:
        return "No size records yet: download a video first."
    total = max(total or 0, len(records))
    head = (f"Size records, newest first ({len(records)} of {total}; "
            "no names or addresses):")
    lines = [head]
    for n, data in enumerate(records, 1):
        try:
            lines.append(_one(n, data))
        except (TypeError, ValueError, KeyError, AttributeError):
            lines.append(f"{n}. (a record that could not be read)")
    return "\n".join(lines)
