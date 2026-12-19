"""Download history (SQLite).

Persisted data is deliberately minimal: names and titles, URLs reduced to
scheme + host plus the last stable path segments (signatures, expiries and
the client's own address are dropped by scrub_url - a ?query is not the only
place a token lives), range, output path, state. Headers, cookies and tokens
are NEVER stored here (FR-009).

Contract:
- the schema version lives in `PRAGMA user_version`; `MIGRATIONS` is an
  ordered list of additive steps (never a destructive one). A database from
  before versioning counts as version 0;
- before a database is migrated from version N, it is copied once to
  `history.db.bak-N` next to it (an existing backup is never overwritten);
- an unreadable or corrupt database is moved aside to
  `history.db.corrupt-<n>` and a fresh one is started (one log line, no URL
  or title in it); `recovered_from` names the moved file;
- journal_mode=WAL; progress writes (`segments_done`, `size`) are batched to
  at most one write per second per job, everything else (a state change,
  an error, a path) is written at once together with the pending progress;
  `flush()` / `close()` write what is pending;
- the database and backup files the store creates are 0600, a state folder
  it creates is 0700;
- only `done` rows are ever pruned (`prune_success`); the `keep` column of
  old databases stays in the table but is no longer read or written;
- schema version 2: the state `waiting` is stored as
  `needs_link`, and `reason` keeps the fixed word of the last state change;
- schema version 3: `identity_quality`, `identity_audio`,
  `size_bytes`, `size_estimated` (backup `history.db.bak-2`);
- schema version 4: `kind` ("hls" default, "file"; backup
  `history.db.bak-3`);
- schema version 8: `identity_content`, the measured parts'
  bytes of a full download (backup `history.db.bak-7`).
"""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time as _time
from pathlib import Path

from ..core import states
from ..platform import private
from ..privacy.scrub import scrub_message, scrub_url

log = logging.getLogger("haulbay")

URL_FIELDS = ("page_url", "stream_url")
IDENTITY_COLUMNS = (("identity_page", "TEXT"), ("identity_stream", "TEXT"),
                    ("identity_duration", "REAL"))
TEXT_FIELDS = ("title", "error", "name")
# progress fields: batched to one write per second per job
PROGRESS_FIELDS = frozenset({"segments_done", "size"})
PROGRESS_INTERVAL = 1.0
# every state that is not finished; never pruned by any automatic cleanup
UNFINISHED_STATES = states.UNFINISHED

_BASE_SCHEMA = """
    CREATE TABLE IF NOT EXISTS jobs(
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        title TEXT, page_url TEXT, stream_url TEXT, quality TEXT,
        mode TEXT, start REAL, end REAL, exact INTEGER,
        state TEXT, path TEXT, size INTEGER, tmp_dir TEXT,
        segments_total INTEGER DEFAULT 0, segments_done INTEGER DEFAULT 0,
        error TEXT, keep INTEGER DEFAULT 0,
        created REAL, updated REAL, last_attempt REAL)
"""


def _normalise_v0(db: sqlite3.Connection) -> None:
    """Version 0 = every database written before versioning: make sure the
    columns added by older versions exist (last_attempt, identity)."""
    db.execute(_BASE_SCHEMA)
    cols = {row[1] for row in db.execute("PRAGMA table_info(jobs)")}
    if "last_attempt" not in cols:
        db.execute("ALTER TABLE jobs ADD COLUMN last_attempt REAL")
    for col, kind in IDENTITY_COLUMNS:
        if col not in cols:
            db.execute(f"ALTER TABLE jobs ADD COLUMN {col} {kind}")
    db.execute("UPDATE jobs SET last_attempt=COALESCE(updated, created) "
               "WHERE last_attempt IS NULL")


def _v1_name(db: sqlite3.Connection) -> None:
    """Version 1: the typed file name (`name`) and whether it is the default
    one (`name_is_default`); `title` stays the page title. Old rows: the
    name is the stem of the finished file, else the title (then it is the
    default name; for a finished file it is unknown, NULL)."""
    cols = {row[1] for row in db.execute("PRAGMA table_info(jobs)")}
    if "name" not in cols:
        db.execute("ALTER TABLE jobs ADD COLUMN name TEXT")
    if "name_is_default" not in cols:
        db.execute("ALTER TABLE jobs ADD COLUMN name_is_default INTEGER")
    rows = db.execute("SELECT id, title, path FROM jobs WHERE name IS NULL").fetchall()
    for jid, title, path in rows:
        if path:
            db.execute("UPDATE jobs SET name=? WHERE id=?", (Path(path).stem, jid))
        else:
            db.execute("UPDATE jobs SET name=?, name_is_default=1 WHERE id=?",
                       (title, jid))


def _v2_needs_link(db: sqlite3.Connection) -> None:
    """Version 2: the state `waiting` is now `needs_link`,
    and `reason` keeps the fixed word of the last state change."""
    cols = {row[1] for row in db.execute("PRAGMA table_info(jobs)")}
    if "reason" not in cols:
        db.execute("ALTER TABLE jobs ADD COLUMN reason TEXT")
    for old, new in states.RENAMED.items():
        db.execute("UPDATE jobs SET state=? WHERE state=?", (new, old))


def _v3_quality_and_size(db: sqlite3.Connection) -> None:
    """Version 3: the quality and audio identity of a row
    (an older row keeps NULL and never matches a new
    download) and its size: `size_bytes` (the real size of a done row, the
    estimate of the others) with `size_estimated` (0/1)."""
    cols = {row[1] for row in db.execute("PRAGMA table_info(jobs)")}
    for col, kind in (("identity_quality", "TEXT"), ("identity_audio", "TEXT"),
                      ("size_bytes", "INTEGER"), ("size_estimated", "INTEGER")):
        if col not in cols:
            db.execute(f"ALTER TABLE jobs ADD COLUMN {col} {kind}")
    db.execute("UPDATE jobs SET size_bytes=size, size_estimated=0 "
               "WHERE size_bytes IS NULL AND size > 0")


def _v4_kind(db: sqlite3.Connection) -> None:
    """Version 4: the job kind ("hls" for every older row,
    "file"). The states, recovery and actions are the same for all kinds."""
    cols = {row[1] for row in db.execute("PRAGMA table_info(jobs)")}
    if "kind" not in cols:
        db.execute("ALTER TABLE jobs ADD COLUMN kind TEXT DEFAULT 'hls'")
    db.execute("UPDATE jobs SET kind='hls' WHERE kind IS NULL")


def _v5_queues(db: sqlite3.Connection) -> None:
    """Version 5: the queues
    (the main queue is id 1) and each row's queue and place. Every row that
    is not finished joins the main queue in id order; no row is deleted."""
    db.execute("""CREATE TABLE IF NOT EXISTS queues(
        id INTEGER PRIMARY KEY, name TEXT NOT NULL,
        max_running INTEGER, connections INTEGER,
        start_at TEXT, stop_at TEXT, enabled INTEGER DEFAULT 0,
        repeat INTEGER DEFAULT 0, remember INTEGER DEFAULT 0,
        after TEXT DEFAULT 'notify', created REAL)""")
    db.execute("INSERT OR IGNORE INTO queues(id, name, created) VALUES(1, 'Main queue', ?)",
               (_time.time(),))
    cols = {row[1] for row in db.execute("PRAGMA table_info(jobs)")}
    if "queue_id" not in cols:
        db.execute("ALTER TABLE jobs ADD COLUMN queue_id INTEGER")
    if "queue_pos" not in cols:
        db.execute("ALTER TABLE jobs ADD COLUMN queue_pos REAL")
    db.execute("UPDATE jobs SET queue_id=1, queue_pos=id "
               "WHERE state != 'done' AND queue_id IS NULL")


def _v6_queue_options(db: sqlite3.Connection) -> None:
    """Version 6 (0.6.5): a queue's own retries, speed limits in KiB/s
     and Convert to MP4; NULL follows the main setting."""
    cols = {row[1] for row in db.execute("PRAGMA table_info(queues)")}
    for col in ("retries", "limit_all", "limit_each", "convert_mp4"):
        if col not in cols:
            db.execute(f"ALTER TABLE queues ADD COLUMN {col} INTEGER")


def _v7_not_converted(db: sqlite3.Connection) -> None:
    """Version 7: `not_converted`, the mark of a
    saved file whose MP4 or .ts copy could not be done ("" or NULL: none)."""
    cols = {row[1] for row in db.execute("PRAGMA table_info(jobs)")}
    if "not_converted" not in cols:
        db.execute("ALTER TABLE jobs ADD COLUMN not_converted TEXT")


def _v8_identity_content(db: sqlite3.Connection) -> None:
    """Version 8: `identity_content`, the bytes of the
    parts the Download window measured ("count:pos=bytes,...", numbers
    only); NULL for older rows (today's rule)."""
    cols = {row[1] for row in db.execute("PRAGMA table_info(jobs)")}
    if "identity_content" not in cols:
        db.execute("ALTER TABLE jobs ADD COLUMN identity_content TEXT")


# ordered, additive only: (version reached, step)
MIGRATIONS = ((1, _v1_name), (2, _v2_needs_link), (3, _v3_quality_and_size),
              (4, _v4_kind), (5, _v5_queues), (6, _v6_queue_options),
              (7, _v7_not_converted), (8, _v8_identity_content))
QUEUE_FIELDS = ("name", "max_running", "connections", "start_at", "stop_at",
                "enabled", "repeat", "remember", "after",
                "retries", "limit_all", "limit_each", "convert_mp4")
SCHEMA_VERSION = MIGRATIONS[-1][0]


def _private_file(path: Path) -> None:
    try:
        private.chmod(path, 0o600)
    except OSError:
        pass


def _free_name(path: Path, suffix: str) -> Path:
    n = 1
    while True:
        candidate = path.with_name(f"{path.name}.{suffix}-{n}")
        if not candidate.exists():
            return candidate
        n += 1


class History:
    def __init__(self, path, clock=None):
        self.path = Path(path)
        self._clock = clock or _time.monotonic
        self._lock = threading.Lock()
        self._pending: dict = {}         # job id -> progress fields not written yet
        self._last_write: dict = {}      # job id -> clock() of the last write
        self._writes = 0
        self.recovered_from: Path | None = None
        if not self.path.parent.exists():
            self.path.parent.mkdir(parents=True, mode=0o700)
            private.chmod(self.path.parent, 0o700)
        try:
            self._db = self._open()
        except sqlite3.DatabaseError:
            moved = _free_name(self.path, "corrupt")
            os.replace(self.path, moved)
            for side in ("-wal", "-shm"):
                extra = self.path.with_name(self.path.name + side)
                if extra.exists():
                    os.replace(extra, moved.with_name(moved.name + side))
            self.recovered_from = moved
            log.warning("history database unreadable; moved aside to %s and "
                        "started a new one", moved.name)
            self._db = self._open()

    # ---- open / migrate ---------------------------------------------------

    def _open(self) -> sqlite3.Connection:
        existed = self.path.exists() and self.path.stat().st_size > 0
        db = sqlite3.connect(str(self.path), check_same_thread=False)
        try:
            db.execute("PRAGMA busy_timeout=10000")
            version = db.execute("PRAGMA user_version").fetchone()[0]
            had_jobs = db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='jobs'"
            ).fetchone() is not None
            migrate = existed and had_jobs and version < SCHEMA_VERSION
            if migrate:          # a copy of the untouched file comes first
                self._backup(db, version)
            db.execute("PRAGMA journal_mode=WAL")
            _normalise_v0(db)
            db.commit()
            for target, step in MIGRATIONS:
                if version >= target:
                    continue
                if migrate:
                    self._backup(db, version)    # no-op if it exists
                step(db)
                db.execute(f"PRAGMA user_version={int(target)}")
                db.commit()
                version = target
        except sqlite3.DatabaseError:
            db.close()
            raise
        for name in (self.path.name, self.path.name + "-wal", self.path.name + "-shm"):
            if self.path.with_name(name).exists():
                _private_file(self.path.with_name(name))
        return db

    def _backup(self, db: sqlite3.Connection, version: int) -> None:
        """Copy the database once before migrating it from `version`."""
        target = self.path.with_name(f"{self.path.name}.bak-{version}")
        if target.exists():
            return
        db.commit()
        tmp = target.with_name(target.name + ".tmp")
        dest = sqlite3.connect(str(tmp))
        try:
            db.backup(dest)      # consistent copy, includes the WAL content
        finally:
            dest.close()
        _private_file(tmp)
        if target.exists():      # never overwrite a backup
            tmp.unlink()
            return
        os.replace(tmp, target)

    @property
    def schema_version(self) -> int:
        """Test/UI hook: the `PRAGMA user_version` of the open database."""
        with self._lock:
            return int(self._db.execute("PRAGMA user_version").fetchone()[0])

    @property
    def writes(self) -> int:
        """Test hook: how many INSERT/UPDATE/DELETE statements were run."""
        return self._writes

    # ---- writes -----------------------------------------------------------

    def _safe(self, data: dict) -> dict:
        """Scrub every text field that is about to be persisted (FR-009)."""
        out = dict(data)
        for k in URL_FIELDS:
            v = out.get(k)
            if v:
                out[k] = scrub_url(v)
        for k in TEXT_FIELDS:
            v = out.get(k)
            if v:
                out[k] = scrub_message(v)
        return out

    def _execute(self, sql: str, values=()) -> None:
        self._db.execute(sql, values)
        self._writes += 1

    def insert(self, job_id, data: dict) -> None:
        now = _time.time()
        data = self._safe(data)
        name_default = data.get("name_is_default")
        with self._lock:
            self._execute(
                """INSERT INTO jobs(id,title,page_url,stream_url,quality,mode,start,end,
                                      exact,state,path,size,tmp_dir,segments_total,segments_done,
                                      error,created,updated,last_attempt,
                                      identity_page,identity_stream,identity_duration,
                                      name,name_is_default,identity_quality,
                                      identity_audio,size_bytes,size_estimated,kind,
                                      queue_id,queue_pos,identity_content)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    job_id,
                    data.get("title"), data.get("page_url"), data.get("stream_url"),
                    data.get("quality"), data.get("mode"), data.get("start"), data.get("end"),
                    int(bool(data.get("exact"))), data.get("state", "queued"),
                    data.get("path"), data.get("size"), data.get("tmp_dir"),
                    data.get("segments_total", 0), data.get("segments_done", 0),
                    data.get("error"), now, now, now,
                    data.get("identity_page"), data.get("identity_stream"),
                    data.get("identity_duration"), data.get("name"),
                    None if name_default is None else int(bool(name_default)),
                    data.get("identity_quality"), data.get("identity_audio"),
                    data.get("size_bytes"), data.get("size_estimated"),
                    "file" if data.get("kind", "hls") == "file" else "hls",
                    data.get("queue_id"), data.get("queue_pos"),
                    data.get("identity_content"),
                ),
            )
            self._last_write[job_id] = self._clock()
            self._db.commit()

    def update(self, job_id, state=None, **fields) -> None:
        """Write a row change. A progress-only change (`segments_done`,
        `size`) waits until a second has passed since this job's last write;
        anything else is written at once, with the pending progress."""
        fields = {k: v for k, v in fields.items() if k != "keep"}
        with self._lock:
            if state is None and fields and set(fields) <= PROGRESS_FIELDS:
                pending = self._pending.setdefault(job_id, {})
                pending.update(fields)
                last = self._last_write.get(job_id)
                if last is not None and self._clock() - last < PROGRESS_INTERVAL:
                    return
            merged = dict(self._pending.pop(job_id, {}))
            merged.update(fields)
            self._write(job_id, state, merged)

    def _write(self, job_id, state, fields: dict) -> None:
        sets, values = [], []
        if state is not None:
            sets.append("state=?")
            values.append(state)
            sets.append("last_attempt=?")
            values.append(_time.time())
        for k, v in self._safe(fields).items():
            sets.append(f"{k}=?")
            values.append(v)
        sets.append("updated=?")
        values.append(_time.time())
        values.append(job_id)
        self._execute(f"UPDATE jobs SET {', '.join(sets)} WHERE id=?", values)
        self._last_write[job_id] = self._clock()
        self._db.commit()

    def flush(self) -> None:
        """Write every pending progress change now."""
        with self._lock:
            pending, self._pending = self._pending, {}
            for job_id, fields in pending.items():
                if fields:
                    self._write(job_id, None, fields)

    def close(self) -> None:
        """Flush and close the database (the app is exiting)."""
        self.flush()
        with self._lock:
            self._db.close()

    # ---- reads ------------------------------------------------------------

    def _rows(self, sql: str, values=()) -> list[dict]:
        self.flush()
        with self._lock:
            cur = self._db.execute(sql, values)
            cols = [c[0] for c in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]

    def recent(self, limit: int = 100) -> list[dict]:
        return self._rows(
            "SELECT * FROM jobs ORDER BY COALESCE(last_attempt, updated, created) "
            "DESC, id DESC LIMIT ?", (limit,))

    def unfinished(self) -> list[dict]:
        marks = ",".join("?" for _ in UNFINISHED_STATES)
        return self._rows(
            f"SELECT * FROM jobs WHERE state IN ({marks}) ORDER BY created",
            UNFINISHED_STATES)

    def max_id(self) -> int:
        """Highest id ever used (0 for a fresh database)."""
        with self._lock:
            cur = self._db.execute("SELECT MAX(id) FROM jobs")
            row = cur.fetchone()
        return int(row[0]) if row and row[0] is not None else 0

    # ---- queues --------------------------------------------

    def queue_rows(self) -> list[dict]:
        return self._rows("SELECT * FROM queues ORDER BY id")

    def queue_members(self, queue_id) -> list[dict]:
        """The unfinished rows of a queue, in place order."""
        return self._rows("SELECT * FROM jobs WHERE queue_id=? AND state != 'done' "
                          "ORDER BY queue_pos, id", (queue_id,))

    def max_queue_pos(self, queue_id) -> float:
        """The last place used in a queue (0 when empty)."""
        with self._lock:
            row = self._db.execute("SELECT MAX(queue_pos) FROM jobs WHERE queue_id=?",
                                   (queue_id,)).fetchone()
        return float(row[0]) if row and row[0] is not None else 0.0

    def save_queue(self, data: dict) -> int:
        """Insert (no id or id 0) or update a queue; returns its id."""
        values = [data.get(k) for k in QUEUE_FIELDS]
        values = [int(bool(v)) if k in ("enabled", "repeat", "remember")
                  or (k == "convert_mp4" and v is not None) else v
                  for k, v in zip(QUEUE_FIELDS, values)]
        with self._lock:
            if data.get("id"):
                sets = ", ".join(f"{k}=?" for k in QUEUE_FIELDS)
                self._execute(f"UPDATE queues SET {sets} WHERE id=?",
                              values + [data["id"]])
                qid = int(data["id"])
            else:
                cols = ",".join(QUEUE_FIELDS)
                marks = ",".join("?" for _ in QUEUE_FIELDS)
                cur = self._db.execute(
                    f"INSERT INTO queues({cols}, created) VALUES({marks}, ?)",
                    values + [_time.time()])
                self._writes += 1
                qid = int(cur.lastrowid)
            self._db.commit()
        return qid

    def delete_queue(self, queue_id) -> None:
        """A secondary queue only; its rows must have been moved first."""
        if int(queue_id) == 1:
            return
        with self._lock:
            self._execute("UPDATE jobs SET queue_id=1 WHERE queue_id=?", (queue_id,))
            self._execute("DELETE FROM queues WHERE id=?", (queue_id,))
            self._db.commit()

    def delete(self, job_id) -> None:
        with self._lock:
            self._pending.pop(job_id, None)
            self._execute("DELETE FROM jobs WHERE id=?", (job_id,))
            self._db.commit()

    def prune_success(self, keep: int = 100) -> None:
        """Keep the newest `keep` finished downloads; only `done` rows are
        ever deleted here (unfinished, cancelled and failed rows never)."""
        with self._lock:
            self._execute(
                """DELETE FROM jobs WHERE state='done' AND id NOT IN (
                       SELECT id FROM jobs WHERE state='done'
                       ORDER BY updated DESC LIMIT ?)""",
                (max(0, keep),),
            )
            self._db.commit()
