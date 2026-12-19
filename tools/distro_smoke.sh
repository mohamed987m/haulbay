#!/usr/bin/env bash
# install a Haulbay package on a clean distribution and check
# it, as root INSIDE a throw-away container of that distribution:
#
#   tools/distro_smoke.sh <package-file>
#
# The package manager installs it with its dependencies (the check that the
# names in packaging/linux/nfpm.yaml exist there); then the command, the
# menu entry and Firefox's manifest(s) are in place; tools/frozen_smoke.sh
# passes on /opt/haulbay; the real window starts on an X server (Xvfb, the
# xcb plugin: every Qt library is found); removal leaves nothing in /opt or
# /usr. tools/distro_matrix.sh runs it on every supported distribution.
set -euo pipefail
PKG="$(cd "$(dirname "${1:?usage: distro_smoke.sh <package-file>}")" && pwd)/$(basename "$1")"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ok() { printf 'PASS  %s\n' "$*"; }
fail() { printf 'FAIL  %s\n' "$*" >&2; exit 1; }
[ "$(id -u)" = "0" ] || fail "run as root inside a throw-away container"
[ -f /.dockerenv ] || [ -n "${container:-}" ] || [ -n "${GITHUB_ACTIONS:-}" ] \
  || fail "not a container: this script installs packages system-wide"

. /etc/os-release
echo "== ${PRETTY_NAME:-$ID}"
case "$PKG" in
  *.deb)
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq
    apt-get install -y -qq python3 xvfb xauth >/dev/null
    apt-get install -y -qq "$PKG" >/dev/null || fail "apt could not install the package"
    remove() { apt-get remove -y -qq haulbay >/dev/null; }
    lib64=no ;;
  *.rpm)
    if command -v zypper >/dev/null; then
      zypper -q --non-interactive install python3 xvfb-run >/dev/null
      zypper -q --non-interactive --no-gpg-checks install --allow-unsigned-rpm "$PKG" \
        || fail "zypper could not install the package"
      remove() { zypper -q --non-interactive remove haulbay >/dev/null; }
    else
      dnf -y -q install python3 xorg-x11-server-Xvfb >/dev/null
      dnf -y -q install "$PKG" || fail "dnf could not install the package"
      remove() { dnf -y -q remove haulbay >/dev/null; }
    fi
    lib64=yes ;;
  *.pkg.tar.zst)
    pacman -Syu --noconfirm --needed python xorg-server-xvfb >/dev/null
    pacman -U --noconfirm "$PKG" >/dev/null || fail "pacman could not install the package"
    remove() { pacman -R --noconfirm haulbay >/dev/null; }
    lib64=no ;;
  *) fail "unknown package type: $PKG" ;;
esac
ok "installed with its dependencies"

# the link the package installs (Fedora 42+ finds it through /usr/sbin -> bin)
[ "$(readlink -f "$(command -v haulbay)")" = /opt/haulbay/haulbay ] || fail "haulbay is not on the PATH"
[ -f /usr/share/applications/haulbay.desktop ] || fail "no menu entry"
ls /usr/share/icons/hicolor/*/apps/haulbay.png >/dev/null 2>&1 || fail "no icons"
grep -q '"/opt/haulbay/haulbay-host"' /usr/lib/mozilla/native-messaging-hosts/haulbay.json \
  || fail "no system Firefox manifest in /usr/lib"
if [ "$lib64" = yes ]; then
  grep -q '"/opt/haulbay/haulbay-host"' /usr/lib64/mozilla/native-messaging-hosts/haulbay.json \
    || fail "no system Firefox manifest in /usr/lib64"
fi
ok "command, menu entry, icons and Firefox manifest in place"

PYTHON=python3 bash "$HERE/frozen_smoke.sh" /opt/haulbay

# the real window on an X server: the xcb plugin and every library it needs
SANDBOX="$(mktemp -d)"
for d in home config state cache runtime; do mkdir -p -m 0700 "$SANDBOX/$d"; done
Xvfb :91 -nolisten tcp >/dev/null 2>&1 &
XPID=$!
sleep 2
log="$SANDBOX/gui.log"
env -i PATH="$PATH" HOME="$SANDBOX/home" XDG_CONFIG_HOME="$SANDBOX/config" \
  XDG_STATE_HOME="$SANDBOX/state" XDG_CACHE_HOME="$SANDBOX/cache" \
  XDG_RUNTIME_DIR="$SANDBOX/runtime" DISPLAY=:91 QT_QPA_PLATFORM=xcb \
  HAULBAY_NO_AUTOSTART=1 haulbay >"$log" 2>&1 &
APID=$!
sleep 6
if ! kill -0 "$APID" 2>/dev/null; then cat "$log"; kill "$XPID"; fail "the window did not stay up"; fi
kill -TERM "$APID"; rc=0; wait "$APID" || rc=$?
kill "$XPID" 2>/dev/null || true
if grep -qi "could not load the qt platform plugin\|cannot open shared object" "$log"; then
  cat "$log"; fail "a library is missing for the window"
fi
[ "$rc" = 0 ] || { cat "$log"; fail "the window's Quit ended with $rc"; }
ok "the window started on X (xcb) and quit cleanly"

remove || fail "removal failed"
for path in /opt/haulbay /usr/bin/haulbay /usr/share/applications/haulbay.desktop \
            /usr/lib/mozilla/native-messaging-hosts/haulbay.json \
            /usr/lib64/mozilla/native-messaging-hosts/haulbay.json; do
  [ ! -e "$path" ] && [ ! -L "$path" ] || fail "left behind after removal: $path"
done
if ls /usr/share/icons/hicolor/*/apps/haulbay.png >/dev/null 2>&1; then fail "icons left behind"; fi
ok "removed: nothing left in /opt or /usr"
