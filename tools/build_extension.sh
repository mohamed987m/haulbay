#!/usr/bin/env bash
# Build the unsigned Haulbay add-on zip and run web-ext lint when available.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
EXT="${HAULBAY_EXT:-$ROOT/extension}"
DIST="${HAULBAY_DIST:-$ROOT/dist}"
RELEASES="${HAULBAY_RELEASES:-$ROOT/docs/RELEASES.md}"

die() {
  echo "build_extension: $*" >&2
  exit 1
}

[ -f "$EXT/chromium/manifest.json" ] \
  || die "missing $EXT/chromium/manifest.json (the Chrome-family package's manifest)"

# the add-on's own version (both manifests agree); the app's may differ
VERSION="$(python3 "$ROOT/tools/bump_version.py" --root "$ROOT" --check --addon)" \
  || die "the add-on manifests disagree or a version is not MAJOR.MINOR.PATCH"

if [ -f "$RELEASES" ]; then
  python3 - "$RELEASES" "$VERSION" <<'PY' || exit 2
import re
import sys
from pathlib import Path

path, version = Path(sys.argv[1]), sys.argv[2]
section = ""
released = []
for line in path.read_text().splitlines():
    if line.startswith("## "):
        section = line[3:].strip().lower()
        continue
    if section in ("published", "released"):
        found = re.match(r"^\s*[-*]\s*v?(\d+\.\d+\.\d+)\b", line)
        if found:
            released.append(found.group(1))
if version in released:
    print(f"build_extension: {version} is already published; bump the version first",
          file=sys.stderr)
    sys.exit(1)
PY
else
  die "missing release ledger: $RELEASES"
fi

if [ -n "${WEB_EXT:-}" ]; then
  WEB_EXT_CMD="$WEB_EXT"
elif command -v web-ext >/dev/null 2>&1; then
  WEB_EXT_CMD="$(command -v web-ext)"
else
  WEB_EXT_CMD=""
fi

if [ -n "$WEB_EXT_CMD" ]; then
  echo "==> web-ext lint"
  if ! "$WEB_EXT_CMD" lint --source-dir "$EXT" --ignore-files "chromium/**" --output text; then
    die "web-ext lint reported errors; fix them before building"
  fi
  echo "    note: an Android warning (KEY_FIREFOX_ANDROID_*) is accepted: the add-on is desktop-only"
else
  echo "==> web-ext not found; lint skipped (install web-ext for release builds)"
fi

OUT="$DIST/haulbay-$VERSION.zip"
CHROMIUM="$DIST/haulbay-chromium-$VERSION"
mkdir -p "$DIST"
rm -rf "$OUT" "$OUT.sha256" "$CHROMIUM.zip" "$CHROMIUM.zip.sha256" "$CHROMIUM"
echo "==> packaging $VERSION"
# Firefox: the folder as it is, without the Chromium-only chromium/ folder.
# Chromium: the same files, with chromium/* at the root in
# place of Firefox's manifest.json; also unpacked, as Chrome loads a folder.
python3 - "$EXT" "$OUT" "$CHROMIUM" <<'PY'
import os
import shutil
import sys
import zipfile
from pathlib import Path

source, out, chromium = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
skip = {"STORE.md", "STORE_chromium.md",    # the listing packs
        "chromium/README.md", "chromium/public_key.txt"}   # notes for people
files = {}
for path in source.rglob("*"):
    if not path.is_file() or path.is_symlink():
        continue
    rel = path.relative_to(source)
    if rel.as_posix() in skip or any(part.startswith(".") for part in rel.parts):
        continue
    files[rel.as_posix()] = path
firefox = {k: v for k, v in files.items() if not k.startswith("chromium/")}
other = dict(firefox)
other.update({k[len("chromium/"):]: v for k, v in files.items() if k.startswith("chromium/")})


def pack(target, chosen):
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, path in sorted(chosen.items()):
            archive.write(path, name)


pack(out, firefox)
pack(chromium.with_name(chromium.name + ".zip"), other)
for name, path in other.items():
    (chromium / name).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, chromium / name)
# the local test key gives the unpacked TEST folder a fixed id;
# never in a zip (a store refuses a key in an upload and gives its own id)
key = source / "chromium" / "public_key.txt"
if key.is_file():
    import json
    manifest = json.loads((chromium / "manifest.json").read_text())
    manifest["key"] = "".join(key.read_text().split())
    (chromium / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
PY
( cd "$DIST" && sha256sum "$(basename "$OUT")" > "$(basename "$OUT").sha256" \
             && sha256sum "$(basename "$CHROMIUM").zip" > "$(basename "$CHROMIUM").zip.sha256" )
echo "$CHROMIUM.zip"
echo "$OUT"
