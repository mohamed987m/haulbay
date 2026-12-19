#!/usr/bin/env bash
# Export a scrubbed public copy of the repo. Never pushes.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# --out DIR keeps the scrubbed tree in DIR (the public-export
# check runs ./verify.sh there); without it a temp tree is used and removed
OUT=""
if [ "${1:-}" = "--out" ]; then
  [ -n "${2:-}" ] || { echo "--out needs a directory" >&2; exit 2; }
  OUT="$2"
fi
if [ -n "$OUT" ]; then
  # an earlier export's files would be published again
  if [ -d "$OUT" ] && [ -n "$(ls -A "$OUT")" ]; then
    echo "--out must name an empty (or new) folder: $OUT has files in it." >&2
    exit 2
  fi
  mkdir -p "$OUT"
  STAGE="$(cd "$OUT" && pwd)"
else
  STAGE="$(mktemp -d)"
  trap 'rm -rf "$STAGE"' EXIT
fi

# Copy everything git tracks, except the excluded paths
git -C "$ROOT" ls-files -z | while IFS= read -r -d '' f; do
  skip=0
  while IFS= read -r pat; do
    [ -z "$pat" ] && continue
    case "$f" in $pat) skip=1 ;; esac
  done < "$ROOT/tools/public_excludes.txt"
  if [ "$skip" = "0" ]; then
    mkdir -p "$STAGE/$(dirname "$f")"
    cp "$ROOT/$f" "$STAGE/$f"
  fi
done

# Scan for forbidden content
fail=0
scan() {
  if grep -rnE "$1" "$STAGE" --exclude="export_public.sh" 2>/dev/null; then
    echo "FAIL: found $2" >&2
    fail=1
  fi
}
scan "/home/[A-Za-z0-9._-]+" "home path"
scan "[A-Za-z]:[\\/]+Users[\\/]+[A-Za-z0-9._-]+" "Windows home path"
scan "STREAM_GRABBER|stream_grabber|stream-grabber|Stream Grabber|StreamGrabber" "old product name"
scan "YouTube|youtube|youtu\.be|Vimeo|vimeo|Netflix|Twitch" "video site name"
# private working notes (planning labels, notes to the maintainer, the
# private docs folder) never go public. Word bounds keep "around 10" and web
# addresses such as ".../docs/x" out; grep's own errors fail the export too.
notes=0
hits="$(grep -rniE '\bthe owner\b|claude|\bround[ -]?1[0-9]|(^|[^A-Za-z0-9/.])docs/[A-Za-z]|HANDOFF|OWNER_DECISIONS' \
  "$STAGE" --exclude="export_public.sh")" || notes=$?
if [ "$notes" -gt 1 ]; then
  echo "FAIL: the private-note scan could not read every file" >&2
  fail=1
elif [ -n "$hits" ]; then
  printf '%s\n' "$hits"
  echo "FAIL: found a private working note" >&2
  fail=1
fi

if [ "$fail" = "1" ]; then
  echo "Export aborted: forbidden content found." >&2
  exit 1
fi

# The public tree lacks some test files (public_excludes.txt), so it gets its
# own test-count floor: the number of cases its own suite loads.
PY="$(command -v python3)"
floor="$(cd "$STAGE" && QT_QPA_PLATFORM=offscreen "$PY" -c \
  'import unittest; print(unittest.defaultTestLoader.discover("tests").countTestCases())')"
case "$floor" in
  ''|*[!0-9]*) echo "Export aborted: could not count the exported tests." >&2; exit 1 ;;
esac
printf '%s\n' "$floor" > "$STAGE/tests/MIN_TESTS"
echo "Public test floor: $floor"

if [ -z "$OUT" ]; then
  # the temp tree is removed on exit, so never point at it
  echo "Check passed. To publish, run again with --out <an empty folder>."
  exit 0
fi
echo "Scrubbed tree in: $STAGE"
echo "To publish:"
echo "  cd $STAGE"
echo "  git init -b main"
echo "  git add -A"
echo "  git -c user.name='Haulbay' -c user.email='haulbay@users.noreply.github.com' commit -m 'Initial public release'"
echo "  # then: git remote add origin <url> && git push (run manually)"
