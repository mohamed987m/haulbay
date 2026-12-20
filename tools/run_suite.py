#!/usr/bin/env python3
"""Run the test suite in parallel groups: the gate's step d.

Every tests/test_*.py module runs exactly once, in one of --jobs groups
balanced by the seconds in tests/SUITE_TIMES. Each group is its own process
with its own throw-away HOME and XDG folders, so groups never share a
socket, a lock or a settings file. The combined output ends with one
"Ran N tests" line and one OK/FAILED line that always names skipped=, so
verify.sh reads it as it read one `unittest discover -s tests` run. A group
that crashed leaves no "Ran" line at all, so the gate's count floor fails
as it did for a crashed discover run.

    python3 tools/run_suite.py [--jobs N] [--python-flag FLAG]

Exit 0 only when every group passed.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# shortcut: a module missing from SUITE_TIMES weighs this much; re-measure
# (unittest --durations 0) when the groups drift apart
DEFAULT_SECONDS = 4.0
_RAN = re.compile(r"^Ran (\d+) tests? in ", re.M)
_STATUS = re.compile(r"^(OK|FAILED)(?: \((.*)\))?\s*$", re.M)
_COUNT = re.compile(r"(failures|errors|skipped)=(\d+)")
# a failure's name and, when its traceback follows, the first line after the
# traceback's indented frames: the error itself
_FAILED_TEST = re.compile(r"^((?:FAIL|ERROR): .*)$(?:\n-{70}\nTraceback \(most recent call "
                          r"last\):\n(?:(?:[ \t].*)?\n)*?(\S.*))?", re.M)


def read_times(path: Path) -> dict[str, float]:
    """`<seconds> <module>` per line; '#' starts a comment."""
    times: dict[str, float] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return times
    for line in lines:
        parts = line.split("#", 1)[0].split()
        if len(parts) == 2:
            try:
                times[parts[1]] = float(parts[0])
            except ValueError:
                pass
    return times


def partition(names: list[str], times: dict[str, float], jobs: int) -> list[list[str]]:
    """The slowest module first into the lightest group (balanced enough)."""
    groups: list[list[str]] = [[] for _ in range(max(1, min(jobs, len(names))))]
    loads = [0.0] * len(groups)
    for name in sorted(names, key=lambda n: (-times.get(n, DEFAULT_SECONDS), n)):
        i = loads.index(min(loads))
        groups[i].append(name)
        loads[i] += times.get(name, DEFAULT_SECONDS)
    # inside a group the old discover order (alphabetical) is kept
    return [sorted(g) for g in groups if g]


def summary(outputs: list[tuple[int, str]], wall: float) -> tuple[bool, str]:
    """The combined tail: one Ran line (none if a group never got that far)
    and one status line with failures, errors and skipped added up."""
    ok, ran, complete = True, 0, True
    counts = {"failures": 0, "errors": 0, "skipped": 0}
    for rc, text in outputs:
        ok = ok and rc == 0
        rans = _RAN.findall(text)
        if not rans:
            complete = False
            continue
        ran += int(rans[-1])                     # the group's own line is its last
        statuses = _STATUS.findall(text)
        if statuses:
            for key, n in _COUNT.findall(statuses[-1][1]):
                counts[key] += int(n)
    ok = ok and complete
    failed = [line for _rc, text in outputs for name, why in _FAILED_TEST.findall(text)
              for line in ([name, "    " + why[:300]] if why else [name])]
    # the gate shows only the log's tail: the names of what failed go there
    lines = (["=== failed tests ===", *failed, ""] if failed else [])
    lines += [f"Ran {ran} tests in {wall:.3f}s", ""] if complete else [""]
    if ok:
        lines.append(f"OK (skipped={counts['skipped']})")
    else:
        lines.append(f"FAILED (failures={counts['failures']}, errors={counts['errors']}, "
                     f"skipped={counts['skipped']})")
    return ok, "\n".join(lines) + "\n"


def _group_env(home: Path, tests_dir: Path) -> dict[str, str]:
    env = dict(os.environ)
    for key, sub in (("HOME", "home"), ("XDG_CONFIG_HOME", "config"),
                     ("XDG_STATE_HOME", "state"), ("XDG_CACHE_HOME", "cache"),
                     ("XDG_DATA_HOME", "data"), ("XDG_RUNTIME_DIR", "run")):
        d = home / sub
        d.mkdir(parents=True, exist_ok=True)
        env[key] = str(d)
    (home / "run").chmod(0o700)
    # never a window on the screen, never the user's session bus
    env["QT_QPA_PLATFORM"] = "offscreen"
    env.pop("DBUS_SESSION_BUS_ADDRESS", None)
    # as `discover -s tests`: the modules import as top-level test_x
    env["PYTHONPATH"] = os.pathsep.join(
        [str(tests_dir)] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []))
    return env


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--jobs", type=int,
                    default=int(os.environ.get("HAULBAY_GATE_JOBS") or min(6, os.cpu_count() or 2)))
    ap.add_argument("--python-flag", action="append", default=[])
    args = ap.parse_args(argv)
    tests_dir = Path("tests").resolve()
    names = sorted(p.stem for p in tests_dir.glob("test_*.py"))
    groups = partition(names, read_times(tests_dir / "SUITE_TIMES"), args.jobs)
    flags = [f for flag in args.python_flag for f in flag.split()]
    start = time.monotonic()
    outputs = []
    with tempfile.TemporaryDirectory(prefix="haulbay-suite-") as base:
        running = []
        for i, group in enumerate(groups, 1):
            log = open(Path(base) / f"group{i}.log", "w+", encoding="utf-8", errors="replace")
            proc = subprocess.Popen([sys.executable, *flags, "-m", "unittest", *group],
                                    stdout=log, stderr=subprocess.STDOUT,
                                    env=_group_env(Path(base) / f"group{i}", tests_dir))
            running.append((i, group, proc, log))
        for i, group, proc, log in running:
            rc = proc.wait()
            log.seek(0)
            text = log.read()
            log.close()
            print(f"=== group {i} of {len(groups)} ({len(group)} modules, exit {rc}): "
                  + " ".join(group))
            print(text)
            outputs.append((rc, text))
    ok, tail = summary(outputs, time.monotonic() - start)
    print(tail, end="")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
