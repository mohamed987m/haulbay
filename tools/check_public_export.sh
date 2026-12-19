#!/usr/bin/env bash
# Prove the public export has a green gate.
#
# 1. a temporary git repo is made from HEAD (committed work only),
# 2. tools/export_public.sh writes the scrubbed tree into a temp dir,
# 3. that tree becomes a fresh one-commit repo, as the human publishes it,
# 4. ./verify.sh --quiet runs there. HAULBAY_IN_PUBLIC_EXPORT_CHECK=1 stops
#    the inner run from starting this check again (recursion guard);
#    HAULBAY_GATE_PROFILE (set by the outer verify.sh) = "slice" skips the
#    inner full suite and its count floor.
# Nothing outside the temp dir is written; nothing is pushed.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/haulbay-public-check.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT

snapshot() {  # <dir>: turn a plain tree into a one-commit git repo
  git -C "$1" init -q -b main
  git -C "$1" add -A
  git -C "$1" -c user.name="Haulbay check" -c user.email="check@example.invalid" \
    commit -q -m "snapshot"
}

mkdir -p "$WORK/src"
git -C "$ROOT" archive HEAD | tar -x -C "$WORK/src"
snapshot "$WORK/src"
bash "$WORK/src/tools/export_public.sh" --out "$WORK/public" >/dev/null
snapshot "$WORK/public"
cd "$WORK/public"
HAULBAY_IN_PUBLIC_EXPORT_CHECK=1 bash ./verify.sh --quiet
