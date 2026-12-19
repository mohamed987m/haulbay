#!/usr/bin/env bash
# Package the repository as a zip: ONLY the files git tracks, no caches, no
# .git, no logs, no generated files. The zip lands in the parent folder.
#
#   ./make_zip.sh                      -> ../haulbay.zip
#   HAULBAY_ZIP=/tmp/x.zip ./make_zip.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OUT="${HAULBAY_ZIP:-$(dirname "$ROOT")/haulbay.zip}"
STAGING="$(mktemp -d)"
trap 'rm -rf "$STAGING"' EXIT

git -C "$ROOT" ls-files -z \
  | tar -C "$ROOT" --null --files-from=- -cf - \
  | tar -C "$STAGING" -xf -

mkdir -p "$(dirname "$OUT")"
rm -f "$OUT"
if command -v zip >/dev/null 2>&1; then
  (cd "$STAGING" && zip -qr "$OUT" .)
else
  (cd "$STAGING" && python3 -m zipfile -c "$OUT" .)
fi

echo "$OUT"
