"""The action matrix: every state x every action, generated into
a table and checked by tests (split from view_model)."""

from __future__ import annotations

from ..core import states
from .view_model import ACTIONS, LABELS, RowFacts, actions_for


# ---- the action matrix -----------

MATRIX_ROWS = (
    # (row label, state, extra facts)
    ("queued", states.QUEUED, {}),
    ("preparing", states.PREPARING, {}),
    ("downloading", states.DOWNLOADING, {}),
    ("paused", states.PAUSED, {}),
    ("merging", states.MERGING, {}),
    ("needs_link", states.NEEDS_LINK, {}),
    ("cancelling", states.CANCELLING, {}),
    ("cancelled", states.CANCELLED, {}),
    ("failed", states.FAILED, {}),
    ("done", states.DONE, {}),
    ("cancelled, no saved link (older version)", states.CANCELLED,
     {"live": False, "has_link": False}),
    ("failed, no saved link (older version)", states.FAILED,
     {"live": False, "has_link": False}),
    ("cancelled, old run still stopping", states.CANCELLED, {"stopping": True}),
    ("downloading, no runner in this session", states.DOWNLOADING, {"runner_alive": False}),
    ("paused, no runner in this session", states.PAUSED, {"runner_alive": False}),
    # "Add to queue" adds it paused, no runner yet
    ("paused, added by Add to queue", states.PAUSED,
     {"runner_alive": False, "reason": "added_paused"}),
    ("needs_link, not this session's wait", states.NEEDS_LINK, {"live": False}),
    ("done, file moved or deleted", states.DONE, {"file_exists": False}),
    ("done, being converted to MP4", states.DONE, {"path": "clip.webm", "converting": True}),
    # a download waiting for its queue's turn, and one in no queue
    ("queued, waiting in line", states.QUEUED, {"runner_alive": False}),
    ("cancelled, in no queue", states.CANCELLED, {"queue": ""}),
)


# a runner works on these in the matrix's main rows (the variants say "no runner")
_MATRIX_RUNNER = states.RUNNING | {states.PAUSED, states.CANCELLING}


def matrix_facts(state: str, extra: dict) -> RowFacts:
    base = dict(job_id=1, state=state, live=True, has_link=True, queue="Main queue",
                file_exists=True, connected=True, runner_alive=state in _MATRIX_RUNNER)
    base.update(extra)
    return RowFacts(**base)


def actions_matrix_markdown() -> str:
    """The action table: every state (and the variants) x
    every action, each cell "enabled" or "disabled: <reason>"."""
    head = "| State | " + " | ".join(LABELS[a] for a in ACTIONS) + " |"
    sep = "|---" * (len(ACTIONS) + 1) + "|"
    lines = [head, sep]
    for label, state, extra in MATRIX_ROWS:
        acts = {a.name: a for a in actions_for(matrix_facts(state, extra))}
        cells = ["enabled" if acts[n].enabled else f"disabled: {acts[n].reason}"
                 for n in ACTIONS]
        lines.append(f"| {label} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"
