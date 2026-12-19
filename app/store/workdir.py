"""Work folders: `<cache>/jobs/<id>-<hex>/` with the parts and resume.json.

Contract:
- only folders strictly INSIDE this app's own `jobs/` folder are ever
  deleted (never `jobs/` itself, never a path that only ended up in a row);
- a `WorkDir` belongs to one job runner: `delete()` and `clear()` refuse
  while that runner is alive (`runner_alive()` True), so a worker never
  writes into a half-deleted folder;
- resume.json is written atomically and read tolerantly (missing or damaged
  = None, never an exception);
- `sweep()` deletes orphaned folders and folders of done rows always, and
  folders of unfinished rows only when automatic cleanup is on
  (`cleanup_hours` not None) and they are older than that; paused rows and
  folders whose runner is alive are never touched.
"""

from __future__ import annotations

import json
import logging
import shutil
import time
import uuid
from pathlib import Path
from typing import Callable

from ..platform import paths
from .atomic import write_atomic

log = logging.getLogger("haulbay")

RESUME_FILE = "resume.json"


class WorkDirError(Exception):
    """The work folder cannot be created; the message is for the user."""


def jobs_root() -> Path:
    return Path(paths.cache_dir()) / "jobs"


def new_folder(job_id) -> Path:
    """A fresh folder name for a job (not created)."""
    return jobs_root() / f"{job_id}-{uuid.uuid4().hex[:8]}"


def is_own(path) -> bool:
    """True only for a path strictly inside this app's own jobs/ folder."""
    if not path:
        return False
    try:
        base = jobs_root().resolve()
        target = Path(path).resolve()
        return target != base and target.is_relative_to(base)
    except Exception:
        return False


class WorkDir:
    def __init__(self, path, runner_alive: Callable[[], bool] | None = None):
        self.path = Path(path) if path else None
        self._runner_alive = runner_alive or (lambda: False)

    def _busy(self, action: str) -> bool:
        if self._runner_alive():
            log.warning("work folder %s: %s refused while its download is "
                        "still running", self.path.name if self.path else "-", action)
            return True
        return False

    def ensure(self) -> None:
        """Create the folder; a stale FILE of that name is replaced."""
        if self.path is None:
            return
        path = self.path
        try:
            path.mkdir(parents=True, exist_ok=True)
            return
        except FileExistsError:
            # exist_ok only tolerates a directory: a stale file (or a leftover
            # half-removed directory) must be replaced, not crash the job.
            if path.is_dir():
                return
        try:
            if path.exists() or path.is_symlink():
                path.unlink()
            path.mkdir(parents=True, exist_ok=True)
        except FileExistsError:
            if not path.is_dir():
                raise WorkDirError(
                    f"Could not create the work folder '{path}'. "
                    f"Free up space or clear '{jobs_root()}'.")
        except OSError as e:
            raise WorkDirError(
                f"Could not create the work folder '{path}' "
                f"({e.strerror or e}). Check disk space and permissions.")

    def delete(self) -> bool:
        """Delete the folder (own folders only); False when refused."""
        if self.path is None or not is_own(self.path):
            return False
        if self._busy("delete"):
            return False
        shutil.rmtree(self.path, ignore_errors=True)
        return True

    def clear(self) -> bool:
        """Empty the folder (delete + create); False when refused."""
        if self.path is None:
            return False
        if is_own(self.path):
            if self._busy("clear"):
                return False
            shutil.rmtree(self.path, ignore_errors=True)
        self.path.mkdir(parents=True, exist_ok=True)
        return True

    def kept_bytes(self) -> int:
        """The bytes of the kept parts (the downloaded amount after
        a restart)."""
        if self.path is None:
            return 0
        try:
            return sum(p.stat().st_size for p in self.path.glob("*.seg"))
        except OSError:
            return 0

    def read_resume(self) -> dict | None:
        if self.path is None:
            return None
        try:
            data = json.loads((self.path / RESUME_FILE).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            log.warning("work folder %s: resume.json is damaged and was ignored",
                        self.path.name)
            return None
        return data if isinstance(data, dict) else None

    def write_resume(self, descriptor: dict) -> bool:
        if self.path is None:
            return False
        try:
            write_atomic(self.path / RESUME_FILE,
                         json.dumps(descriptor, sort_keys=True).encode("utf-8"),
                         mode=0o600)      # it can hold address tokens
        except OSError:
            log.warning("work folder %s: could not write the resume descriptor",
                        self.path.name)
            return False
        return True


def sweep(rows: list[dict], cleanup_hours: int | None, now: float | None = None,
          runner_alive: Callable[[int], bool] | None = None) -> list[int]:
    """Delete leftover jobs/<id>-* folders (see the module contract).
    Returns the ids of the rows whose folder was deleted."""
    now = time.time() if now is None else now
    alive = runner_alive or (lambda job_id: False)
    by_tmp = {}
    for row in rows:
        tmp = row.get("tmp_dir") or ""
        if tmp:
            try:
                by_tmp[str(Path(tmp).resolve())] = row
            except OSError:
                pass
    try:
        folders = [p for p in jobs_root().iterdir() if p.is_dir()]
    except OSError:
        return []
    cleared = []
    for folder in folders:
        try:
            resolved = str(folder.resolve())
        except OSError:
            continue
        row = by_tmp.get(resolved)
        state = (row.get("state") or "") if row else ""
        if row is not None and alive(row.get("id")):
            continue
        if row is None or state == "done":
            remove = True
        elif state == "paused" or cleanup_hours is None:
            remove = False
        else:
            try:
                old = folder.stat().st_mtime < now - cleanup_hours * 3600
            except OSError:
                old = True
            remove = cleanup_hours <= 0 or old
        if remove:
            shutil.rmtree(folder, ignore_errors=True)
            if row is not None:
                cleared.append(row["id"])
    return cleared
