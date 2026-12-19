"""Settings (the filesystem locations live in app/platform/paths.py).

Contract:
- `load()` never raises: a missing, empty, truncated or non-object file, or a
  value of the wrong type, gives the default for that value and one log line;
- `save()` writes atomically (temp file in the same folder, fsync, rename)
  and returns False with a logged warning when it cannot, so the caller can
  tell the user;
- unknown keys are PRESERVED: they are kept from the file and written back
  on save, so a newer or older Haulbay sharing the file loses nothing.
  Dropped on purpose: `keep_failed` (removed in an older version) and
  `keep_partial_hours` (an older name), whose value moves to
  `partials_keep_hours`.
"""

from __future__ import annotations

import json
import math
import os
import logging
from dataclasses import asdict, dataclass, field, fields

from ..core.categories import CATEGORIES
from ..core.speed import clean_limit
from ..platform import paths
from .atomic import write_atomic

log = logging.getLogger("haulbay")

CONCURRENCY_CHOICES = [2, 4, 8, 16]
DEFAULT_CONCURRENCY = 2
# downloads a queue runs at once (default 2)
# and tries of a failed download (default 3; 0 = never)
MAX_RUNNING_CHOICES = list(range(1, 11))
DEFAULT_MAX_RUNNING = 2
RETRIES_CHOICES = list(range(0, 11))
DEFAULT_RETRIES = 3
DEFAULT_PARTIALS_KEEP_HOURS = 24
MAX_PARTIALS_KEEP_HOURS = 8760
THEME_SYSTEM = "system"
THEME_CHOICES = (THEME_SYSTEM, "light", "dark")   # app/ui/theme.py applies them
# old keys that are read once and then replaced by a new one
RENAMED_KEYS = {"keep_partial_hours": "partials_keep_hours"}
# keys of settings this app removed on purpose; dropped on load
# the old single base folder is dropped (the user: "forget"
# the existing installs); `output_dir` stays a field for programmatic use only
OBSOLETE_KEYS = frozenset({"keep_failed", "output_dir"})
# Convert to MP4 is on by default again. Every save of
# 0.6.5 up to now wrote the old default "off", so a file without this mark
# has its "off" dropped once; a file with it keeps the user's own choice.
MP4_DEFAULT_ON = "convert_mp4_default_on"


def clean_dirs(dirs) -> dict:
    """The category folders worth keeping: a known
    category (an unknown key is dropped, not preserved: it names no folder
    this version could use), an absolute path after `~` is expanded, no NUL;
    stripped. A relative path would land wherever the app was started."""
    out = {}
    for category, folder in (dirs.items() if isinstance(dirs, dict) else ()):
        if category not in CATEGORIES or not isinstance(folder, str):
            continue
        folder = os.path.expanduser(folder.strip())
        if folder and os.path.isabs(folder) and "\x00" not in folder:
            out[category] = folder
    return out


@dataclass
class Settings:
    # never read from the file; when set (tests, scripts) it is
    # the folder of every category. Users choose per category: category_dirs.
    output_dir: str = ""
    # category ("Video", ... "Other") -> the folder the user
    # chose; a missing category uses Downloads/<category> (paths.system_dir)
    category_dirs: dict = field(default_factory=dict)
    concurrency: int = DEFAULT_CONCURRENCY
    max_running: int = DEFAULT_MAX_RUNNING
    retries: int = DEFAULT_RETRIES
    # all downloads together and each download (KiB/s, 0 = Off)
    limit_all_kib: int = 0
    limit_each_kib: int = 0
    exact_cut: bool = False
    # copy streams into MP4 (off: a .ts copy)
    convert_mp4: bool = True
    keep_success: int = 100
    # cancelled/failed downloads keep their parts so Retry/Re-detect can
    # resume. Nothing automatic deletes them unless the user
    # turns auto_clean_partials on; then parts and unfinished rows older than
    # partials_keep_hours go (0 = delete them when the job stops)
    auto_clean_partials: bool = False
    partials_keep_hours: int = DEFAULT_PARTIALS_KEEP_HOURS
    # opt-in persistence of Cookie/Authorization in the private
    # per-job link file used by Retry (default OFF)
    remember_cookies: bool = False
    # detailed logs and size records for troubleshooting. On for
    # a new install since version 0.8.0; an install
    # from before keeps "off" (load() below), with no migration
    diagnostic_logging: bool = True
    close_to_tray: bool = True
    # the once-only note that this desktop shows no tray
    tray_missing_noted: bool = False
    # desktop login autostart and launch-on-demand
    autostart_login: bool = False
    autostart_on_demand: bool = True
    # table layouts, keyed by table ("jobs"/"history")
    column_widths: dict = field(default_factory=dict)
    column_order: dict = field(default_factory=dict)
    # the Name column's percent of the extra width (Status
    # gets the rest), keyed like column_widths
    column_share: dict = field(default_factory=dict)
    # one sort choice, remembered across windows
    sort_key: str = "last_attempt"
    sort_desc: bool = True
    # when a stream says it has audio but the file comes out
    # without any, the job FAILS - unless this is switched on
    allow_no_audio: bool = False
    # "system" (follow the desktop), "light" or "dark"
    theme: str = THEME_SYSTEM
    # the automatic update check, off by default;
    # "week" (the default) or "start"; the time of the last
    # automatic check (seconds); the version whose automatic pop-up was
    # cancelled (the button still shows it)
    update_auto: bool = False
    update_when: str = "week"
    update_last: float = 0.0
    update_cancelled: str = ""
    # keys of the file this version does not know (written back on save)
    extra: dict = field(default_factory=dict, repr=False, compare=False)

    def __post_init__(self):
        self.category_dirs = clean_dirs(self.category_dirs)
        if self.concurrency not in CONCURRENCY_CHOICES:
            self.concurrency = DEFAULT_CONCURRENCY
        if self.max_running not in MAX_RUNNING_CHOICES:
            self.max_running = DEFAULT_MAX_RUNNING
        if self.retries not in RETRIES_CHOICES:
            self.retries = DEFAULT_RETRIES
        if self.update_when not in ("week", "start"):
            self.update_when = "week"
        if not math.isfinite(self.update_last):
            self.update_last = 0.0
        if self.theme not in THEME_CHOICES:
            self.theme = THEME_SYSTEM
        self.diagnostic_logging = self.diagnostic_logging is True
        self.limit_all_kib = clean_limit(self.limit_all_kib)
        self.limit_each_kib = clean_limit(self.limit_each_kib)
        try:
            self.partials_keep_hours = max(
                0, min(MAX_PARTIALS_KEEP_HOURS, int(self.partials_keep_hours)))
        except (TypeError, ValueError):
            self.partials_keep_hours = DEFAULT_PARTIALS_KEEP_HOURS

    def set_category_dirs(self, dirs: dict) -> None:
        """The Settings window's six rows, cleaned like the file's (review 16J)."""
        self.category_dirs = clean_dirs(dirs)

    def folder_for(self, category: str) -> str:
        """The folder a download of this category is saved
        in, as is (never a subfolder): the user's choice, else the system's
        own folder for it."""
        return self.category_dirs.get(category) or self.output_dir or paths.system_dir(category)

    def cleanup_hours(self) -> int | None:
        """Age in hours after which unfinished downloads are cleaned
        automatically, or None when nothing may be deleted automatically."""
        return self.partials_keep_hours if self.auto_clean_partials else None

    # set by load() when the file exists but could not be read: a save made
    # without the user's asking must not replace it with the defaults
    unreadable = False

    @classmethod
    def load(cls) -> "Settings":
        s = cls()
        path = paths.settings_path()
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return s
        except (OSError, ValueError) as exc:
            log.warning("could not read the settings file (%s); using defaults",
                        exc.__class__.__name__)
            s.unreadable = True
            s.diagnostic_logging = False    # an existing install: keeps the old default
            return s
        try:
            data = json.loads(text)
        except ValueError:
            log.warning("the settings file is not valid JSON; using defaults")
            s.unreadable = True
            s.diagnostic_logging = False    # an existing install: keeps the old default
            return s
        if not isinstance(data, dict):
            log.warning("the settings file does not hold settings; using defaults")
            s.unreadable = True
            s.diagnostic_logging = False    # an existing install: keeps the old default
            return s
        data = dict(data)
        # a file from an older version that never named the switch: the old
        # default "off" stays (on only for new installs)
        # (a value that is not a real true/false counts as not named)
        if not isinstance(data.get("diagnostic_logging"), bool):
            data["diagnostic_logging"] = False
        if MP4_DEFAULT_ON not in data:
            data.pop("convert_mp4", None)
        for old, new in RENAMED_KEYS.items():
            if old in data:
                value = data.pop(old)
                data.setdefault(new, value)
        known = {f.name: f for f in fields(s) if f.name != "extra"}
        bad = []
        for key, value in data.items():
            if key in OBSOLETE_KEYS:
                continue
            if key not in known:
                s.extra[key] = value
                continue
            default = getattr(s, key)
            if _same_kind(default, value):
                setattr(s, key, value)
            else:
                bad.append(key)
        if bad:
            log.warning("settings with the wrong type were reset: %s",
                        ", ".join(sorted(bad)))
        s.__post_init__()
        return s

    def to_dict(self) -> dict:
        """What `save()` writes: unknown keys first, then every setting."""
        out = dict(self.extra)
        out[MP4_DEFAULT_ON] = True
        data = asdict(self)
        data.pop("extra", None)
        out.update(data)
        out.pop("output_dir", None)     # never written again
        return out

    def save(self, automatic: bool = False) -> bool:
        """Write the settings; False (and a logged warning) when that fails,
        so a caller that talks to the user can say so.
        `automatic`: a save nobody asked for (a column width, a note); it
        never replaces a file that could not be read."""
        if automatic and self.unreadable:
            log.info("the settings file could not be read; it was left as it is")
            return False
        target = paths.settings_path()
        try:
            paths.ensure_private_dir(target.parent)
            write_atomic(target, json.dumps(self.to_dict(), indent=2).encode("utf-8"))
        except OSError as exc:
            log.warning("could not save the settings file (%s)",
                        exc.__class__.__name__)
            return False
        self.unreadable = False         # the file is the user's own again
        return True


def _same_kind(default, value) -> bool:
    """A loaded value is used only when it has the type of the default
    (bool is not an int here; an int is accepted for a float)."""
    if isinstance(default, bool):
        return isinstance(value, bool)
    if isinstance(default, int):
        return isinstance(value, int) and not isinstance(value, bool)
    if isinstance(default, float):
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return isinstance(value, type(default))
