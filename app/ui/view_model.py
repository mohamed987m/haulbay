"""Every UI decision as pure Python.

No Qt, no I/O: the models and the window turn a job or a history row into a
`RowFacts` snapshot and ask this module what to show and what is allowed.

- `actions_for(facts)`: every action with enabled/disabled AND, when
  disabled, one plain sentence why (shown as hover text and under the
  context-menu item).
- `status_sentence(facts)`: the one plain sentence of a row (UI_REVIEW §4).
- `status_text(rows, notices, now)`: the status line, DERIVED from the job
  states plus notices that expire after NOTICE_SECONDS; nobody writes free
  text that stays.
- `connection_text` (in connection_text.py): the three indicators; a live connection
  always wins, the add-on file facts only explain a missing one.
  
- `size_text`, `size_tooltip`, `display_name` (right-to-left aware).
"""

from __future__ import annotations

import time
import unicodedata
from dataclasses import dataclass, field

from ..core import states
from ..core.convert_later import is_convertible
from ..core.queues import CONTINUED_REASONS
from ..util import format_eta, human_size, human_speed

NOTICE_SECONDS = 10.0

PAUSE, RESUME, CANCEL, CONTINUE, REDETECT, OPEN_FILE, OPEN_FOLDER, REMOVE = (
    "pause", "resume", "cancel", "continue", "redetect",
    "open_file", "open_folder", "remove")
# Start now on the bottom row; Move to
# queue / Remove from queue in the row's Queue menu and the "Queue" button
START_NOW, MOVE_TO_QUEUE, REMOVE_FROM_QUEUE = "start_now", "move_to_queue", "remove_from_queue"
# a saved .ts copied into MP4 later
CONVERT = "convert"
# the bottom action row, in its order (the older row's labels
# and order where they exist). "Start over" is not a window action: it is an
# explicit button inside the Continue dialog only.
ACTIONS = (PAUSE, RESUME, START_NOW, CANCEL, CONTINUE, REDETECT, OPEN_FILE,
           OPEN_FOLDER, CONVERT, MOVE_TO_QUEUE, REMOVE_FROM_QUEUE, REMOVE)
LABELS = {
    PAUSE: "Pause", RESUME: "Resume", CANCEL: "Cancel", CONTINUE: "Continue",
    REDETECT: "Re-detect in browser", OPEN_FILE: "Open file",
    OPEN_FOLDER: "Show in folder", REMOVE: "Remove",
    START_NOW: "Start now", MOVE_TO_QUEUE: "Move to queue...",
    REMOVE_FROM_QUEUE: "Remove from queue", CONVERT: "Convert to MP4",
}
# what each action does, as hover text when it is enabled
HINTS = {
    PAUSE: "Pause; the parts already downloaded are kept",
    RESUME: "Go on from where it was paused",
    CANCEL: "Stop; the parts already downloaded are kept",
    CONTINUE: "Go on with the saved link and the parts already downloaded",
    REDETECT: "Ask Firefox for a fresh link of this video",
    OPEN_FILE: "Open the saved file",
    OPEN_FOLDER: "Show the saved file in its folder",
    REMOVE: "Remove from the list",
    START_NOW: "Start it now, beside the queue's own downloads",
    MOVE_TO_QUEUE: "Put it at the end of another queue",
    REMOVE_FROM_QUEUE: "Take it out of its queue; it stays in the list",
    CONVERT: ("Copy the saved video into an MP4 (a re-encode only on a checked "
              "graphics chip); if it was moved, you are asked where it is now"),
}
LEGACY_NOTE = ("Made with an older version - open the video page and "
               "download it again.")
STILL_STOPPING = "Still stopping, try again in a moment."
CONVERTING = "Converting to MP4..."
CONVERT_BUSY = "It is being converted already."
# Pause/Resume/Cancel act on a runner of THIS session only
NO_RUNNER = "Nothing runs this download now."
OPEN_THE_PAGE = "Open the video page in Firefox"
NEEDS_LINK_TEXT = "Needs a fresh link: open the video page in Firefox and press play."

_RUNNING = states.RUNNING
_RESTING_CONTINUABLE = frozenset({states.FAILED, states.CANCELLED})


@dataclass
class RowFacts:
    """A snapshot of one job or history row (what the view needs)."""
    job_id: int
    state: str
    name: str = ""
    page_title: str = ""
    live: bool = False            # the engine holds this job (this session)
    runner_alive: bool = False    # a runner thread of this session works on it
    has_link: bool = False        # a saved link (file) or a capture in memory
    file_exists: bool = False     # done: the saved file is still there
    path: str = ""
    error: str = ""
    reason: str = ""              # the fixed word of the last transition
    note: str = ""
    segments_done: int = 0
    segments_total: int = 0
    media_share: float | None = None   # media time on disk, 0-1
    speed: float = 0.0            # bytes per second
    eta: float | None = None
    size: int = 0                 # real bytes (done) or 0
    size_estimate: int | None = None
    size_quality: int = 0         # of size_estimate: hls/size ROUGH 1, SAMPLED 2, MEASURED 3
    size_error: int = 0           # its error bar in bytes (0 unknown)
    bytes_done: int | None = None  # downloaded so far; None = not known
    waiting_left: float | None = None   # seconds left of a needs-link wait
    connected: bool = True        # the browser extension is connected now
    stopping: bool = False        # a Continue was refused: old runner stopping
    converting: bool = False      # Convert to MP4 runs on this saved file now
    range_text: str = "Full"
    quality: str = ""
    queue: str = ""               # the queue's name, "" in none
    queue_place: int = 0          # its place in that queue (#2), 0 unknown
    queue_id: int | None = None   # the queue it is in (the panel filters by it)
    queue_pos: float = 0.0        # its stored place value (smaller = earlier)
    connections: int = 0          # what a live download uses (0: not shown)
    added: float = 0.0
    kind: str = "hls"             # "file": one piece, counted in bytes (0.6.1)


@dataclass(frozen=True)
class Action:
    name: str
    label: str
    enabled: bool
    reason: str      # hover text: what it does, or why it is not possible


def is_legacy(f: RowFacts) -> bool:
    """A failed/cancelled row from an older run with nothing to continue
    from. Never a finished row."""
    return (f.state in _RESTING_CONTINUABLE and not f.live and not f.has_link)


def _act(name: str, enabled: bool, reason: str = "") -> Action:
    return Action(name, LABELS[name], enabled, HINTS[name] if enabled else reason)


def is_waiting_in_line(f: RowFacts) -> bool:
    """Queued and never started: its queue starts it."""
    return f.state == states.QUEUED and f.live and not f.runner_alive


def actions_for(f: RowFacts) -> list[Action]:
    s = f.state
    out = []
    waiting = is_waiting_in_line(f)
    # Pause / Resume / Cancel need a runner of this session: a
    # row without one never offers a usable Resume
    if waiting:
        out.append(_act(PAUSE, False, "It has not started yet."))
    elif s in states.PAUSABLE:
        out.append(_act(PAUSE, f.runner_alive, "" if f.runner_alive else NO_RUNNER))
    elif s == states.MERGING:
        out.append(_act(PAUSE, False, "Merging cannot be paused."))
    elif s == states.PAUSED:
        out.append(_act(PAUSE, False, "Already paused."))
    else:
        out.append(_act(PAUSE, False, "Only a running download can be paused."))
    # added paused by "Add to queue": no runner yet,
    # Resume starts one, Cancel takes it out of line
    usable = f.runner_alive or (f.live and f.reason == "added_paused")
    if s == states.PAUSED:
        out.append(_act(RESUME, usable, "" if usable else NO_RUNNER))
    else:
        out.append(_act(RESUME, False, "Only a paused download can be resumed."))
    out.append(_start_now(f, waiting))
    # Cancel (of a needs-link row: stop this session's wait for the browser)
    if waiting:
        out.append(_act(CANCEL, True))
    elif s == states.MERGING:   # a stopped save can destroy the file
        out.append(_act(CANCEL, False, "Saving the file; it cannot be stopped now."))
    elif s in _RUNNING or s == states.PAUSED:
        out.append(_act(CANCEL, usable, "" if usable else NO_RUNNER))
    elif s == states.NEEDS_LINK:
        out.append(_act(CANCEL, f.live, "" if f.live else NO_RUNNER))
    elif s == states.CANCELLING:
        out.append(_act(CANCEL, False, "Already stopping."))
    else:
        out.append(_act(CANCEL, False, "Nothing is running."))
    # Continue
    if s in _RESTING_CONTINUABLE:
        if f.stopping:
            out.append(_act(CONTINUE, False, STILL_STOPPING))
        elif is_legacy(f):
            out.append(_act(CONTINUE, False, LEGACY_NOTE))
        else:
            out.append(_act(CONTINUE, True))
    elif s == states.NEEDS_LINK:
        out.append(_act(CONTINUE, False, "Waiting for a fresh link: open the "
                                         "video page in Firefox and press play."))
    elif s == states.DONE:
        out.append(_act(CONTINUE, False, "Already saved."))
    else:
        out.append(_act(CONTINUE, False, IN_LINE if waiting else "It is still running."))
    # Re-detect: ask the browser for a fresh link. Offered on a stopped row
    # also while the extension is not connected: the row then waits for it
    # ("needs link") and asks as soon as it connects.
    if s in _RESTING_CONTINUABLE and not is_legacy(f):
        out.append(_act(REDETECT, False, STILL_STOPPING) if f.stopping
                   else _act(REDETECT, True))
    elif s == states.NEEDS_LINK:
        out.append(_act(REDETECT, False, "Already waiting for a fresh link."))
    elif is_legacy(f):
        out.append(_act(REDETECT, False, LEGACY_NOTE))
    elif s == states.DONE:
        out.append(_act(REDETECT, False, "Already saved."))
    else:
        out.append(_act(REDETECT, False, IN_LINE if waiting else "It is still running."))
    # Open file / folder
    if s == states.DONE and f.file_exists:
        out.append(_act(OPEN_FILE, True))
        out.append(_act(OPEN_FOLDER, True))
    elif s == states.DONE:
        out.append(_act(OPEN_FILE, False, "The file was moved or deleted."))
        out.append(_act(OPEN_FOLDER, False, "The file was moved or deleted."))
    else:
        out.append(_act(OPEN_FILE, False, "Not saved yet."))
        out.append(_act(OPEN_FOLDER, False, "Not saved yet."))
    if s == states.DONE and f.converting:
        out.append(_act(CONVERT, False, CONVERT_BUSY))
    elif s == states.DONE and is_convertible(f.path):
        out.append(_act(CONVERT, True))
    elif s == states.DONE and f.path.lower().endswith(".mp4"):
        out.append(_act(CONVERT, False, "It is an MP4 already."))
    elif s == states.DONE:
        out.append(_act(CONVERT, False, "Only a video file is converted."))
    else:
        out.append(_act(CONVERT, False, "Not saved yet."))
    out.extend(_queue_menu(f))
    # Remove: a stopped or finished row only (a running one is cancelled first)
    if s in (states.CANCELLED, states.FAILED, states.DONE):
        out.append(_act(REMOVE, True))
    elif s == states.CANCELLING:
        out.append(_act(REMOVE, False, "Stopping first - try again in a moment."))
    else:
        out.append(_act(REMOVE, False, "Cancel it first."))
    return out


STOPPING_FIRST = "Stopping first - try again in a moment."
IN_LINE = "It is waiting in line: use Start now."


def _start_now(f: RowFacts, waiting: bool) -> Action:
    s = f.state
    if waiting:
        return _act(START_NOW, True)
    if s == states.PAUSED:
        return _act(START_NOW, False, "Use Resume.")
    if s == states.NEEDS_LINK:
        return _act(START_NOW, False, "Waiting for a fresh link.")
    if s == states.CANCELLING:
        return _act(START_NOW, False, STOPPING_FIRST)
    if s in (states.CANCELLED, states.FAILED):
        return _act(START_NOW, False, "Use Continue.")
    if s == states.DONE:
        return _act(START_NOW, False, "Already saved.")
    return _act(START_NOW, False, "It is already running." if f.runner_alive else NO_RUNNER)


def _queue_menu(f: RowFacts) -> list[Action]:
    s = f.state
    if s == states.DONE:
        return [_act(MOVE_TO_QUEUE, False, "Already saved."),
                _act(REMOVE_FROM_QUEUE, False, "Already saved.")]
    if s == states.CANCELLING:
        return [_act(MOVE_TO_QUEUE, False, STOPPING_FIRST),
                _act(REMOVE_FROM_QUEUE, False, STOPPING_FIRST)]
    return [_act(MOVE_TO_QUEUE, True),
            _act(REMOVE_FROM_QUEUE, bool(f.queue), "" if f.queue else "It is in no queue.")]


# queue actions: not job actions, one function
START_QUEUE, STOP_QUEUE, DELETE_QUEUE = "start_queue", "stop_queue", "delete_queue"
SETTINGS_QUEUE = "queue_settings"      # the queue window


def can_wait_in_queue(f: RowFacts) -> bool:
    """Start queue would run it: never started, paused, or stopped by the
    queue, a quit or a restart (not by the user's own Cancel)."""
    return (is_waiting_in_line(f) or (f.state == states.PAUSED and f.queue_id)
            or (f.state == states.CANCELLED and f.reason in CONTINUED_REASONS))


def queue_actions_for(queue_id, is_main: bool, running: bool,
                      members: list[RowFacts]) -> list[Action]:
    can_start = not running and any(can_wait_in_queue(f) for f in members)
    return [
        Action(START_QUEUE, "Start queue", can_start,
               "Start its waiting downloads, a few at a time" if can_start else
               "It is running." if running else "Nothing to start in this queue."),
        Action(STOP_QUEUE, "Stop queue", running,
               "Stop what this queue started (parts kept)" if running
               else "This queue is not running."),
        Action(SETTINGS_QUEUE, "Queue settings...", True,
               "Its name, limits, schedule and what happens when it finishes"),
        Action(DELETE_QUEUE, "Delete queue", not is_main,
               "Delete it; its downloads move to the main queue" if not is_main
               else "The main queue cannot be deleted."),
    ]


def action(f: RowFacts, name: str) -> Action:
    return next(a for a in actions_for(f) if a.name == name)


def _parts(f: RowFacts) -> str:
    if f.kind == "file":            # one piece: never "0 of 1 parts" (0.6.1)
        return ""
    return f"{f.segments_done} of {f.segments_total} parts" if f.segments_total else ""


def queue_place(f: RowFacts) -> str:
    return f"#{f.queue_place}" if f.queue_place else "last"


def queue_column(f: RowFacts) -> str:
    """The Queue column: "Main queue #2"; empty in no queue."""
    if not f.queue:
        return ""
    return f"{f.queue} #{f.queue_place}" if f.queue_place else f.queue


def status_sentence(f: RowFacts) -> str:
    """One plain sentence per state."""
    s = f.state
    if s == states.QUEUED and is_waiting_in_line(f) and f.queue:
        return f"Waiting, {queue_place(f)} in {f.queue}."
    if s == states.QUEUED:
        return "Queued - starts when a download slot is free."
    if s == states.PREPARING:
        return "Reading the video's playlist..."
    if s == states.DOWNLOADING:
        bits = [f"Downloading - {_parts(f)}" if _parts(f) else "Downloading"]
        if f.speed:
            bits.append(human_speed(f.speed))
        if f.eta is not None:
            bits.append(f"about {format_eta(f.eta)} left")
        return ", ".join(bits) + "."
    if s == states.MERGING:
        return "Saving the file..."
    if s == states.PAUSED:
        text = f"Paused - {_parts(f)} kept." if _parts(f) else "Paused."
        if f.queue and f.queue_place:      # it waits for its turn
            text += f" Waits for its turn, {queue_place(f)} in {f.queue}."
        return text
    if s == states.NEEDS_LINK:
        # the reason the engine gave (no saved link, not connected, ...);
        # an expired link or a Re-detect uses the general sentence
        error = f.error.strip()
        why = (NEEDS_LINK_TEXT if not error or f.reason in ("link_expired", "user_redetect")
               else error)
        if f.waiting_left is not None:
            left = max(0, int(f.waiting_left))
            why += f" ({left // 60}:{left % 60:02d} left)"
        return why
    if s == states.CANCELLING:
        return "Stopping..."
    if s == states.CANCELLED:
        if f.stopping:
            return STILL_STOPPING
        if is_legacy(f):
            return LEGACY_NOTE
        if f.reason == "recovered" and f.error:
            return f.error.strip()
        kept = f" - {f.segments_done} parts kept" if f.segments_done and _parts(f) else ""
        return f"Stopped{kept}. Press Continue to go on."
    if s == states.FAILED:
        if f.stopping:
            return STILL_STOPPING
        if is_legacy(f):
            return LEGACY_NOTE
        return (f.error.strip().splitlines() or ["It stopped with an error."])[0]
    if s == states.DONE and f.converting:
        return CONVERTING
    if s == states.DONE:
        size = f" - {human_size(f.size)}" if f.size else ""
        note = f" ({f.note.strip()})" if f.note.strip() else ""
        # every saved non-MP4 video is marked, not only a failed copy
        if is_convertible(f.path) and "Not converted" not in note:
            note += " (Not converted)"
        return f"Saved{size}{note}"
    return s.replace("_", " ")


SIZE_EXACT_LATER = "The exact size is known when the download finishes."
# the widest Size text the format makes (numbers stay below 1024): the Size
# column is never narrower than this in the table's font
SIZE_TEXT_WIDEST = "1023 KiB / ~1023 MiB"
# how the total was estimated (hls/size.py qualities)
MEASURED = 3     # hls/size MEASURED: within 2 %
SIZE_TOOLTIPS = {
    1: ("Rough estimate from the parts kept on disk; a better one replaces it "
        "while the download runs. " + SIZE_EXACT_LATER),
    2: "Measured from real parts of this quality; it gets better while the download runs. "
       + SIZE_EXACT_LATER,
    3: "Within 2 % of the download size, from the parts downloaded and measured. "
       + SIZE_EXACT_LATER,
}


def _size_parts(n: int) -> tuple[str, str]:
    """A byte count as (number, binary unit), short: "20.3", "105", "850"."""
    value = float(n or 0)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            break
        value /= 1024
    if unit == "B":
        return str(int(value)), unit
    text = f"{value:.0f}" if value >= 100 else f"{value:.1f}"
    return text.removesuffix(".0"), unit


def approx_size(n: int) -> str:
    """An estimated total, marked: "~105 MiB" (the dialog and the
    rows use the same mark as the popup)."""
    num, unit = _size_parts(n)
    return f"~{num} {unit}"


def size_text(f: RowFacts) -> str:
    """Done: the real size. Unfinished: "downloaded / ~total" ("20.3 / ~105
    MiB", the unit once when both share it; "20.3 MiB / ?" without a
    total); the "~" marks the total as an estimate. When the
    downloaded amount is not known (an earlier session's row): "~X", or
    "unknown" without an estimate."""
    if f.state == states.DONE and f.size:
        return human_size(f.size)
    if f.bytes_done is None:
        if not f.size_estimate:
            return "unknown"
        t_num, t_unit = _size_parts(f.size_estimate)
        return f"~{t_num} {t_unit}"
    num, unit = _size_parts(f.bytes_done)
    if not f.size_estimate:
        return f"{num} {unit} / ?"
    t_num, t_unit = _size_parts(f.size_estimate)
    # "~" while above 2 %; a file's total is the server's exact length
    mark = "" if f.size_quality == MEASURED or f.kind == "file" else "~"
    if f.bytes_done == 0 or unit == t_unit:
        return f"{num} / {mark}{t_num} {t_unit}"
    return f"{num} {unit} / {mark}{t_num} {t_unit}"


MEASURING = "measuring\u2026"      # a size not measured yet
SIZE_UNKNOWN = "size unknown"


def measured_size_text(answer) -> tuple[str, str]:
    """(text, hover) of a measured answer (core/stream_size.StreamSize
    or None) for the quality list and the form: the measured total, or
    "size unknown" with the reason. Before the answer the caller shows
    MEASURING. Never a declared rate: there is no other
    source of a number."""
    if answer is None or not getattr(answer, "total", 0):
        return SIZE_UNKNOWN, getattr(answer, "why", "") or "The parts could not be measured."
    text = human_size(answer.total) if answer.quality == MEASURED else approx_size(answer.total)
    return text, SIZE_TOOLTIPS.get(answer.quality, "")


# the file a TS download
# becomes, as a share of its parts, seen so far: real streams 0.835, 0.874,
# about 0.88 (low rates), 0.942 (one record: 166.6 / 176.8 MiB), 0.947
# and 0.944 (later records); the TS fixture 0.967. fMP4 keeps about 1.0.
TS_FILE_SHARE = (0.83, 0.97)


def form_size_text(total: int, quality: int, media: dict | None = None) -> str:
    """The form's size: the download size (the unit of the row's counter)
    and, for MPEG-TS parts, the range the file is expected to end in."""
    text = human_size(total) if quality == MEASURED else approx_size(total)
    video = (media or {}).get("v")
    if video is None or getattr(video, "init_map", None):
        return text
    low, high = (int(total * f) for f in TS_FILE_SHARE)
    l_num, l_unit = _size_parts(low)
    h_num, h_unit = _size_parts(high)
    span = f"{l_num} to {h_num} {h_unit}" if l_unit == h_unit else \
        f"{l_num} {l_unit} to {h_num} {h_unit}"
    return f"{text} to download (file about {span})"


def size_tooltip(f: RowFacts) -> str:
    """Hover text of the Size cell: how an unfinished row's total was
    estimated (a total of unknown origin counts as rough)."""
    if f.state != states.DONE and f.size_estimate:
        tip = SIZE_TOOLTIPS.get(f.size_quality, SIZE_TOOLTIPS[1])
        if f.size_error and f.size_quality != MEASURED and f.size_error < f.size_estimate:
            # how sure the total is (never below what is on disk);
            # a bar as large as the total says nothing (the plain hover)
            high = f.size_estimate + f.size_error
            low = min(max(f.size_estimate - f.size_error, f.bytes_done or 0), high)
            l_num, l_unit = _size_parts(low)
            h_num, h_unit = _size_parts(high)
            span = f"{l_num} and {h_num} {h_unit}" if l_unit == h_unit else \
                f"{l_num} {l_unit} and {h_num} {h_unit}"
            tip = f"Likely between {span}. " + tip
        return tip
    return ""


def progress(f: RowFacts) -> int:
    """0-100 (done is 100)."""
    if f.state == states.DONE:
        return 100
    if f.kind == "file":               # 0.6.1: one piece, counted in bytes
        if not f.size_estimate or not f.bytes_done:
            return 0
        return max(0, min(100, int(100 * f.bytes_done / f.size_estimate)))
    if f.media_share is not None:      # media time, exact and monotone
        return max(0, min(100, int(100 * f.media_share)))
    if not f.segments_total:
        return 0
    return max(0, min(100, int(100 * f.segments_done / f.segments_total)))


def first_strong_rtl(text: str) -> bool:
    """True when the first strong character is right-to-left (Arabic,
    Hebrew); the cell then lays the text out from the right."""
    for ch in text or "":
        kind = unicodedata.bidirectional(ch)
        if kind in ("R", "AL"):
            return True
        if kind == "L":
            return False
    return False


def display_name(f: RowFacts) -> tuple[str, bool, str]:
    """(name, right_to_left, tooltip): the TYPED name, its direction and
    the page title as the tooltip."""
    name = f.name or f.page_title or "video"
    tip = f.page_title or name
    return name, first_strong_rtl(name), tip


@dataclass
class Notice:
    text: str
    at: float


@dataclass
class Notices:
    """One-off messages for the status line; each expires after
    NOTICE_SECONDS."""
    clock: object = time.monotonic
    items: list = field(default_factory=list)

    def add(self, text: str) -> None:
        self.items.append(Notice(text, self.clock()))

    def live(self, now: float | None = None) -> list[Notice]:
        now = self.clock() if now is None else now
        self.items = [n for n in self.items if now - n.at < NOTICE_SECONDS]
        return list(self.items)


NOTICES_SHOWN = 3


def queue_part(name: str, running: int, waiting: int) -> str:
    """One running queue in the status line."""
    return f"{name}: {running} running, {waiting} waiting"


def status_text(rows: list[RowFacts], notices: list[Notice], now: float,
                queues: list[str] = ()) -> str:
    """The status line: derived from the rows, the live notices (newest
    first, at most 3: several downloads never hide each other's message,
    ) and one part per running queue. Nothing in it outlives the state
    that caused it."""
    parts = []
    fresh = [n for n in notices if now - n.at < NOTICE_SECONDS]
    parts.extend(n.text for n in reversed(fresh[-NOTICES_SHOWN:]))
    parts.extend(queues)
    waiting = sum(1 for r in rows if r.state == states.NEEDS_LINK)
    if waiting:
        parts.append(f"{waiting} download{'s' if waiting > 1 else ''} "
                     f"need{'' if waiting > 1 else 's'} a fresh link - open "
                     f"{'their' if waiting > 1 else 'its'} video page in Firefox "
                     "and press play.")
    running = sum(1 for r in rows if r.state in _RUNNING)
    if rows:
        parts.append(f"{len(rows)} download{'s' if len(rows) != 1 else ''}"
                     + (f" - {running} running" if running else ""))
    else:
        parts.append("No downloads yet.")
    return " | ".join(parts)
