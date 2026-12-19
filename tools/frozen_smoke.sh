#!/usr/bin/env bash
# check a frozen Haulbay folder in a throw-away HOME and XDG
# folders: --version, --doctor (offscreen), --register points Firefox at the
# sibling host, and the frozen host answers a hello through the real channel
# to the frozen app.  Usage: tools/frozen_smoke.sh <frozen-folder>
set -euo pipefail
DIR="$(cd "${1:?usage: frozen_smoke.sh <frozen-folder>}" && pwd -P)"
PY="${PYTHON:-python3}"
SANDBOX="$(mktemp -d)"
APP_PID=""
cleanup() {
  if [ -n "$APP_PID" ]; then kill "$APP_PID" 2>/dev/null || true; wait "$APP_PID" 2>/dev/null || true; fi
  rm -rf -- "$SANDBOX"
}
trap cleanup EXIT
for d in home config state cache runtime; do mkdir -p -m 0700 "$SANDBOX/$d"; done
export HOME="$SANDBOX/home" XDG_CONFIG_HOME="$SANDBOX/config" XDG_STATE_HOME="$SANDBOX/state" \
       XDG_CACHE_HOME="$SANDBOX/cache" XDG_RUNTIME_DIR="$SANDBOX/runtime" \
       QT_QPA_PLATFORM=offscreen HAULBAY_NO_AUTOSTART=1
unset HAULBAY_SOCK HAULBAY_STATE_DIR HAULBAY_FFMPEG HAULBAY_LAUNCHER
unset DBUS_SESSION_BUS_ADDRESS DISPLAY WAYLAND_DISPLAY
case "$HOME" in "$SANDBOX"/*) ;; *) echo "not in the sandbox" >&2; exit 2 ;; esac

ok() { printf 'PASS  %s\n' "$*"; }
fail() { printf 'FAIL  %s\n' "$*" >&2; exit 1; }

# desktop libraries come from the system (packaging/haulbay.spec SYSTEM_LIBS)
for lib in libstdc++.so libxcb.so libX11.so libfontconfig.so libglib-2.0.so libEGL.so; do
  if ls "$DIR/_internal/$lib"* >/dev/null 2>&1; then fail "$lib was bundled; it must come from the system"; fi
done
ok "no desktop library was copied from the build base"

version="$("$DIR/haulbay" --version)" || fail "--version"
case "$version" in "Haulbay "[0-9]*) ok "--version: $version" ;; *) fail "--version said: $version" ;; esac

doctor="$("$DIR/haulbay" --doctor 2>&1 || true)"
case "$doctor" in *"Native messaging"*) ok "--doctor ran" ;; *) printf '%s\n' "$doctor"; fail "--doctor" ;; esac

ffmpeg="$(ls "$DIR"/_internal/imageio_ffmpeg/binaries/ffmpeg-* 2>/dev/null | head -1)"
[ -x "$ffmpeg" ] || fail "no bundled ffmpeg"
build="$("$ffmpeg" -hide_banner -version)" || fail "the bundled ffmpeg does not run"
case "$build" in *--enable-gpl*) ;; *) fail "the bundled ffmpeg is not the GPL build" ;; esac
read -r _ _ ffver _ <<< "$build"      # "ffmpeg version <v> ...", first line
grep -qF "${ffver%-*}" "$DIR/THIRD_PARTY_LICENSES.txt" \
  || fail "THIRD_PARTY_LICENSES.txt does not name the bundled ffmpeg ($ffver)"
ok "the bundled ffmpeg runs and matches THIRD_PARTY_LICENSES.txt (${ffver%-*})"

"$DIR/haulbay" --register >/dev/null || fail "--register"
manifest="$HOME/.mozilla/native-messaging-hosts/haulbay.json"
grep -q "\"$DIR/haulbay-host\"" "$manifest" || fail "the manifest does not name $DIR/haulbay-host"
ok "--register wrote the manifest for the sibling host"

"$DIR/haulbay" --no-ui >"$SANDBOX/app.log" 2>&1 &
APP_PID=$!
for _ in $(seq 100); do [ -S "$XDG_RUNTIME_DIR/haulbay.sock" ] && break; sleep 0.1; done
[ -S "$XDG_RUNTIME_DIR/haulbay.sock" ] || { cat "$SANDBOX/app.log"; fail "the frozen app did not open its channel"; }
reply="$(timeout 20 "$PY" - "$DIR/haulbay-host" <<'PYEOF'
import json, struct, subprocess, sys
msg = json.dumps({"v": 2, "type": "hello", "id": "smoke", "extension_version": "0",
                  "protocol": 2}).encode()
host = subprocess.Popen([sys.argv[1]], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
host.stdin.write(struct.pack("<I", len(msg)) + msg)
host.stdin.flush()
size = struct.unpack("<I", host.stdout.read(4))[0]
print(json.loads(host.stdout.read(size)).get("type"))
host.kill()
PYEOF
)" || fail "the host round trip"
[ "$reply" = "welcome" ] || fail "the host answered '$reply', not welcome"
ok "the frozen host reached the frozen app (welcome)"

if "$DIR/haulbay" --unregister >/dev/null 2>&1; then fail "--unregister must refuse while Haulbay runs"; fi
kill "$APP_PID" 2>/dev/null || true; wait "$APP_PID" 2>/dev/null || true; APP_PID=""
"$DIR/haulbay" --unregister >/dev/null || fail "--unregister"
[ ! -e "$manifest" ] || fail "--unregister left the manifest"
ok "--unregister removed the manifest"
