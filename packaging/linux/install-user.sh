#!/usr/bin/env bash
# Haulbay: install for this user only, without root.
# For any Linux where the .deb, .rpm or Arch package does not fit.
#
#   ./install-user.sh                         install, or update in place
#   ./install-user.sh --uninstall [--purge]   remove it again
#
# Installs the program into ~/.local/share/haulbay/app, the command into
# ~/.local/bin/haulbay, the menu entry and icons into ~/.local/share, then
# connects Firefox (haulbay --register). --uninstall first removes your own
# setup (haulbay --unregister: Firefox connection, start at login,
# scheduled start); --purge also removes settings and history. Downloads are
# never removed.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}"
case "$DATA" in /*) ;; *) DATA="$HOME/.local/share" ;; esac
APP="$DATA/haulbay/app"
BIN="$HOME/.local/bin"
ENTRY="$DATA/applications/haulbay.desktop"
ICONS="$DATA/icons/hicolor"

say() { printf '%s\n' "$*"; }
die() { printf 'Haulbay: %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" != "0" ] || die "run this as your own user, not as root (it installs only for you)."
{ [ -n "${HOME:-}" ] && [ -d "$HOME" ]; } || die "HOME is not set to your home folder."

uninstall() {
  if [ -x "$APP/haulbay" ]; then
    "$APP/haulbay" --unregister "$@" || die "your setup could not be removed (see the message above); nothing else was removed."
  fi
  rm -f -- "$BIN/haulbay" "$ENTRY"
  if [ -d "$ICONS" ]; then
    find "$ICONS" \( -name 'haulbay.png' -o -name 'haulbay.svg' \) -type f -exec rm -f -- {} +
  fi
  rm -rf -- "$APP"
  rmdir "$DATA/haulbay" 2>/dev/null || true
  command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database -q "$DATA/applications" 2>/dev/null || true
  say "Haulbay is removed. Your downloads are kept."
}

install() {
  [ -x "$HERE/haulbay/haulbay" ] || die "the haulbay folder is missing next to this script; unpack the whole archive."
  mkdir -p "$DATA/haulbay" "$BIN" "$(dirname "$ENTRY")"
  # a new copy beside the old one, then swapped: a failed copy keeps the old
  rm -rf -- "$APP.new"
  cp -a "$HERE/haulbay" "$APP.new"
  rm -rf -- "$APP.old"
  if [ -d "$APP" ]; then mv -- "$APP" "$APP.old"; fi
  mv -- "$APP.new" "$APP"
  rm -rf -- "$APP.old"
  ln -sfn "$APP/haulbay" "$BIN/haulbay"
  if [ -d "$HERE/icons/hicolor" ]; then
    mkdir -p "$ICONS"
    cp -R "$HERE/icons/hicolor/." "$ICONS/"
  fi
  # the desktop entry spec: a quoted Exec escapes backslash and double quote
  local exec_path="$APP/haulbay"
  exec_path="${exec_path//\\/\\\\}"
  exec_path="${exec_path//\"/\\\"}"
  cat > "$ENTRY.tmp" <<EOF
[Desktop Entry]
Type=Application
Name=Haulbay
GenericName=Download Manager
Comment=Download videos and files from Firefox, a whole video or a part of it
Exec="$exec_path"
Icon=haulbay
Terminal=false
Categories=Network;FileTransfer;
StartupNotify=false
StartupWMClass=haulbay
EOF
  mv -- "$ENTRY.tmp" "$ENTRY"
  command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database -q "$DATA/applications" 2>/dev/null || true
  "$APP/haulbay" --register || die "the Firefox connection could not be written (see the message above)."
  say "Haulbay is installed for you: start it from the menu or with 'haulbay'."
  case ":${PATH:-}:" in *":$BIN:"*) ;; *) say "Note: $BIN is not on your PATH; the menu entry works anyway." ;; esac
  say "Next: install the Haulbay add-on in Firefox, then reload any open video page."
}

case "${1:-}" in
  "") install ;;
  --uninstall)
    case "${2:-}" in "") uninstall ;; --purge) uninstall --purge ;; *) die "unknown option: $2" ;; esac ;;
  -h|--help) sed -n '2,13p' "$0" ;;
  *) die "unknown option: $1 (use --uninstall [--purge])" ;;
esac
