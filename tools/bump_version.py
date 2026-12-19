#!/usr/bin/env python3
"""Check or bump the app version or the add-on version; each moves on its own.

The app version lives in app/__init__.py. The add-on version lives in both
add-on manifests (Firefox and Chrome-family), which must always agree.
--app (the default) moves only the app; --addon moves only the add-on.
What lets the two work together is the message protocol, not the version.

Usage:
    tools/bump_version.py --check            # print the app version
    tools/bump_version.py --check --addon    # print the add-on version
    tools/bump_version.py --set 0.8.2        # the app only
    tools/bump_version.py --addon --part patch
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERSION_RE = re.compile(r'^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$')
INIT_RE = re.compile(r'^__version__\s*=\s*"([^"]+)"[ \t]*$', re.MULTILINE)


def paths(root: Path):
    return root / "extension" / "manifest.json", root / "app" / "__init__.py"


def read_versions(root: Path):
    manifest_path, init_path = paths(root)
    try:
        manifest = json.loads(manifest_path.read_text())
    except (OSError, ValueError) as exc:
        raise SystemExit(f"cannot read {manifest_path}: {exc}")
    try:
        init_text = init_path.read_text()
    except OSError as exc:
        raise SystemExit(f"cannot read {init_path}: {exc}")
    match = INIT_RE.search(init_text)
    if not match:
        raise SystemExit(f"no __version__ = \"...\" line in {init_path}")
    return manifest_path, init_path, manifest, init_text, match, str(manifest.get("version", "")), match.group(1)


def valid(version: str) -> bool:
    return bool(VERSION_RE.match(version))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=ROOT)
    side = parser.add_mutually_exclusive_group()
    side.add_argument("--app", action="store_true",
                      help="the app version in app/__init__.py (the default)")
    side.add_argument("--addon", action="store_true",
                      help="the add-on version in both add-on manifests")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true",
                      help="check both versions and print the chosen one")
    mode.add_argument("--set", help="set the chosen version to MAJOR.MINOR.PATCH")
    mode.add_argument("--part", choices=("major", "minor", "patch"),
                      help="raise one part of the chosen version")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    root = args.root.resolve()
    (manifest_path, init_path, manifest, init_text, match,
     addon_version, app_version) = read_versions(root)

    # the Chromium manifest moves with Firefox's (absent in old test copies)
    chromium_path = root / "extension" / "chromium" / "manifest.json"
    chromium = json.loads(chromium_path.read_text()) if chromium_path.is_file() else None
    if chromium is not None and str(chromium.get("version", "")) != addon_version:
        raise SystemExit(
            f"add-on versions must match: chromium manifest {chromium.get('version')!r} "
            f"!= manifest {addon_version!r}")
    for name, version in (("app", app_version), ("add-on", addon_version)):
        if not valid(version):
            raise SystemExit(f"current {name} version is not MAJOR.MINOR.PATCH: {version!r}")

    name, current = ("add-on", addon_version) if args.addon else ("app", app_version)
    if args.check:
        print(current)
        return 0

    if args.set is not None:
        new_version = args.set
    else:
        major, minor, patch = (int(x) for x in current.split("."))
        if args.part == "major":
            new_version = f"{major + 1}.0.0"
        elif args.part == "minor":
            new_version = f"{major}.{minor + 1}.0"
        else:
            new_version = f"{major}.{minor}.{patch + 1}"

    if not valid(new_version):
        raise SystemExit(f"version must be MAJOR.MINOR.PATCH: {new_version!r}")
    if new_version == current:
        raise SystemExit(f"{name} version is already {new_version}")

    other = f"app stays {app_version}" if args.addon else f"add-on stays {addon_version}"
    line = f"{name} {current} -> {new_version} ({other})"
    if args.dry_run:
        print(f"{line} (dry run)")
        return 0

    if args.addon:
        manifest_path.write_text(json.dumps(dict(manifest, version=new_version), indent=2) + "\n")
        if chromium is not None:
            chromium_path.write_text(json.dumps(dict(chromium, version=new_version), indent=2) + "\n")
    else:
        init_path.write_text(INIT_RE.sub(f'__version__ = "{new_version}"', init_text, count=1))
    print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
