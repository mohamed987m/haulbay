#!/usr/bin/env bash
# freeze Haulbay with PyInstaller into
# <out-dir>/haulbay and check it (tools/frozen_smoke.sh). Run it on the
# oldest supported base (glibc 2.34: AlmaLinux 9 with python3.12 and
# python3.12-devel), e.g. through tools/build_linux.sh or the CI job.
#   tools/freeze_linux.sh <out-dir>
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="$(mkdir -p "${1:?usage: freeze_linux.sh <out-dir>}" && cd "$1" && pwd)"
PY="${PYTHON:-python3.12}"
"$PY" - <<'PYEOF'
import sys, sysconfig
if not sysconfig.get_config_var("Py_ENABLE_SHARED"):
    sys.exit("this Python has no shared libpython: PyInstaller needs one (T4)")
PYEOF
WORK="$(mktemp -d)"
trap 'rm -rf -- "$WORK"' EXIT
# pip's and PyInstaller's caches stay in the work folder, never the real home
export PIP_CACHE_DIR="$WORK/pip-cache" PYINSTALLER_CONFIG_DIR="$WORK/pyinstaller" \
       XDG_CACHE_HOME="$WORK/cache"
"$PY" -m venv "$WORK/venv"
"$WORK/venv/bin/pip" install --quiet --require-hashes --no-deps \
  -r "$ROOT/packaging/requirements-build.txt"
cd "$ROOT"
PYTHONDONTWRITEBYTECODE=1 "$WORK/venv/bin/pyinstaller" --noconfirm --clean --log-level WARN \
  --distpath "$OUT" --workpath "$WORK/build" packaging/haulbay.spec
"$WORK/venv/bin/python" "$ROOT/packaging/collect_licenses.py" "$OUT/haulbay"
# The C libraries PyInstaller copied from the build base: each one's package
# and licence. shortcut: rpm only (the AlmaLinux 9 base); the Ubuntu
# fallback base would need dpkg-query here.
SYS="$OUT/haulbay/licenses/system-libraries"
mkdir -p "$SYS"
printf 'C libraries copied from the build system, with their package and licence:\n\n' \
  > "$SYS/README.txt"
for lib in "$OUT/haulbay/_internal"/*.so*; do
  name="$(basename "$lib")"
  src="$(/sbin/ldconfig -p | awk -v n="$name" '$1 == n {print $NF; exit}')"
  [ -n "$src" ] || continue      # a library a wheel brought (its licence is above)
  pkg="$(rpm -qf --qf '%{NAME}\n' "$src" | head -1)"
  printf '%s: package %s, licence %s\n' "$name" "$pkg" \
    "$(rpm -q --qf '%{LICENSE}\n' "$pkg" | head -1)" >> "$SYS/README.txt"
  if [ -d "/usr/share/licenses/$pkg" ]; then cp -rn "/usr/share/licenses/$pkg" "$SYS/"; fi
done
PYTHON="$WORK/venv/bin/python" "$ROOT/tools/frozen_smoke.sh" "$OUT/haulbay"
echo "size: $(du -sh "$OUT/haulbay" | cut -f1) ($(find "$OUT/haulbay" -type f | wc -l) files)"
