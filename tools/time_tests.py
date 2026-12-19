#!/usr/bin/env python3
"""Time every tests/test_*.py module.

Each module runs alone in its own process and its own throw-away HOME/XDG
(the same sandbox as tools/run_suite.py), --jobs at a time, so the load is
like the gate's. Prints `<seconds> <module>` lines, slowest first, in the
format of tests/SUITE_TIMES, and a last line with the exit codes that were
not 0. Run from the project root:

    python3 tools/time_tests.py [--jobs 6] > /tmp/times.txt
"""

from __future__ import annotations

import argparse
import site
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from run_suite import _group_env  # noqa: E402


def time_one(name: str, base: Path, tests_dir: Path) -> tuple[float, int, str]:
    env = _group_env(base / name, tests_dir)
    # as verify.sh: no window ever opens on the screen, no session bus
    env["QT_QPA_PLATFORM"] = "offscreen"
    env.pop("DBUS_SESSION_BUS_ADDRESS", None)
    # the user's own packages (pyflakes, quickjs) are still found, as in verify.sh
    env.setdefault("PYTHONUSERBASE", site.getuserbase())
    start = time.monotonic()
    rc = subprocess.run([sys.executable, "-m", "unittest", name], env=env,
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode
    return time.monotonic() - start, rc, name


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--jobs", type=int, default=6)
    args = ap.parse_args(argv)
    tests_dir = Path("tests").resolve()
    names = sorted(p.stem for p in tests_dir.glob("test_*.py"))
    with tempfile.TemporaryDirectory(prefix="haulbay-times-") as base, \
            ThreadPoolExecutor(max(1, args.jobs)) as pool:
        results = list(pool.map(lambda n: time_one(n, Path(base), tests_dir), names))
    for secs, _rc, name in sorted(results, reverse=True):
        print(f"{secs:.1f} {name}")
    bad = [f"{name}={rc}" for _secs, rc, name in results if rc]
    print(f"# not 0: {' '.join(bad) or 'none'}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
