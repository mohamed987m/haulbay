#!/usr/bin/env bash
# Haulbay installer for Linux + Firefox.
#
#   1. creates a virtualenv in <project>/.venv and installs the Python deps
#   2. registers the Firefox native-messaging host (bridge to the app),
#      including the locations used by Flatpak and Snap Firefox builds
#   3. installs a .desktop entry so the app launches from the menu
#   4. checks for ffmpeg and prints a summary
#
# Usage: ./install.sh [--no-pip] [--no-desktop] [--dry-run]
#        ./install.sh --uninstall [--dry-run]   remove this user's setup
#          (haulbay --unregister: Firefox connection, start at login, the
#          scheduled-start timer), the wrapper and the menu entry; never
#          downloads, settings or history

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
NAME="haulbay"
EXT_ID="{97935a21-4dc9-4e83-9e7f-26c071b52467}"
VENV_DIR="$ROOT/.venv"
NATIVE_HOST_JS="$ROOT/run-haulbay.sh"

PIP=1
DESKTOP=1
DRY_RUN=0
UNINSTALL=0
# The wrapper is generated, so tests can redirect it (and the real repo file
# stays untouched): --host-js <path>
NATIVE_HOST_JS="$ROOT/run-haulbay.sh"
# Refuse to run against the real account home unless --real is passed:
# a sandboxed HOME is required for tests and safe runs.
REAL_HOME_CHECK=1
while [ $# -gt 0 ]; do
  case "$1" in
    --no-pip) PIP=0 ;;
    --no-desktop) DESKTOP=0 ;;
    --dry-run) DRY_RUN=1 ;;
    --uninstall) UNINSTALL=1 ;;
    --host-js)
      [ -n "${2:-}" ] || { echo "--host-js needs a path" >&2; exit 2; }
      NATIVE_HOST_JS="$2"
      shift
      ;;
    --real) REAL_HOME_CHECK=0 ;;
  -h|--help) sed -n '2,25p' "$0"; exit 0 ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done

PY_CMD="$(command -v python3 || true)"

say() { printf '%s\n' "$*"; }
warn() { printf 'WARNING: %s\n' "$*" >&2; }

run() {
  if [ "$DRY_RUN" = "1" ]; then
    say "  (dry-run) $*"
  else
    "$@"
  fi
}

# ---------------------------------------------------------------------------
# 1. Python environment: virtualenv in the project directory
# ---------------------------------------------------------------------------
ensure_venv() {
  if [ "$DRY_RUN" = "1" ]; then
    say "==> 1/4 Python dependencies (dry-run: would create $VENV_DIR and pip install)"
    return
  fi
  if [ "$PIP" != "1" ]; then
    say "==> 1/4 Python dependencies (skipped, --no-pip; using $PY_CMD)"
    return
  fi
  say "==> 1/4 Python dependencies (virtualenv: $VENV_DIR)"
  if [ ! -d "$VENV_DIR" ]; then
    if ! "$PY_CMD" -m venv "$VENV_DIR" 2>/dev/null; then
      warn "python3-venv is not available (try: sudo apt install python3-venv)."
      warn "Falling back to a user pip install; the app will still work."
    "$PY_CMD" -m pip install --user --break-system-packages -r "$ROOT/requirements.txt" \
      || "$PY_CMD" -m pip install --user -r "$ROOT/requirements.txt"
    return
  fi
  fi
  "$VENV_DIR/bin/pip" install --upgrade pip >/dev/null 2>&1 || true
  "$VENV_DIR/bin/pip" install -r "$ROOT/requirements.txt"
  "$VENV_DIR/bin/python" -c "import PySide6, requests, cryptography" \
    || { warn "the virtualenv imports failed; check the output above."; return 1; }
}

HOST_PY_FALLBACK="$PY_CMD"

# ---------------------------------------------------------------------------
# 2. Native messaging host + Firefox flavour detection
# ---------------------------------------------------------------------------
detect_firefox_kinds() {
  # Prints one of: classic flatpak snap (blank line separated, may be several)
  local kinds=""
  kinds="${kinds}classic"
  if command -v flatpak >/dev/null 2>&1 || [ -d "$HOME/.var/app/org.mozilla.firefox" ]; then
    kinds="${kinds}
flatpak"
  fi
  if command -v snap >/dev/null 2>&1 && snap list firefox >/dev/null 2>&1; then
    kinds="${kinds}
snap"
  elif [ -d "$HOME/snap/firefox/current" ]; then
    kinds="${kinds}
snap"
  fi
  printf '%s\n' "$kinds"
}

write_manifest() { # <dir> <python-binary>
  local dir="$1" hostpy="$2"
  if [ "$DRY_RUN" = "1" ]; then
    say "  (dry-run) would write $dir/$NAME.json -> $hostpy"
    return
  fi
  mkdir -p "$dir"
  cat > "$dir/$NAME.json" <<EOF
{
  "name": "$NAME",
  "description": "Haulbay native messaging host",
  "path": "$NATIVE_HOST_JS",
  "type": "stdio",
  "allowed_extensions": ["$EXT_ID"]
}
EOF
  say "  wrote $dir/$NAME.json (classic profile location)"
}

write_host_wrapper() {
  if [ "$DRY_RUN" = "1" ]; then
    say "  (dry-run) would write $NATIVE_HOST_JS"
    return
  fi
  cat > "$NATIVE_HOST_JS" <<EOF
#!/usr/bin/env bash
# Launched by Firefox (strictly, only for extension $EXT_ID).
# Talks to the app over its Unix socket.
# Snap Firefox is verified on one machine with this user-level setup;
# Flatpak Firefox is not verified.
ROOT="$ROOT"
if [ -x "\$ROOT/.venv/bin/python" ]; then
  HOST_PY="\$ROOT/.venv/bin/python"
else
  HOST_PY="$HOST_PY_FALLBACK"
fi
# the socket path comes from the app's own rule (app/platform/paths.py socket_path)
export HAULBAY_SOCK="\${HAULBAY_SOCK:-\$("\$HOST_PY" "\$ROOT/app/native_host.py" --print-socket)}"
exec "\$HOST_PY" "\$ROOT/app/native_host.py"
EOF
  chmod +x "$NATIVE_HOST_JS" "$ROOT/app/native_host.py"
  say "  wrote $NATIVE_HOST_JS"
}

register_host() {
  local kinds
  kinds="$(detect_firefox_kinds)"
  write_host_wrapper
  # Only the classic profile location is written: sandboxed builds are not
  # verified and get an explicit warning instead of a half-working setup.
  write_manifest "$HOME/.mozilla/native-messaging-hosts" "${VENV_PY:-$PY_CMD}"
  while IFS= read -r kind; do
    [ -n "$kind" ] || continue
    case "$kind" in
      flatpak)
        warn "Flatpak Firefox detected (org.mozilla.firefox)."
        warn "Native messaging from Flatpak builds is UNVERIFIED and not supported:"
        warn "nothing was written inside the sandbox. If the extension reports"
        warn "'app is not running', install Mozilla's own Firefox from the .deb or"
        warn "the tarball (mozilla.org/firefox) - that build is the supported one."
        ;;
      snap)
        say "Snap Firefox detected. Native messaging has been verified to work"
        say "with the user-level ~/.mozilla/native-messaging-hosts connection"
        say "file on one machine (Firefox 155 snap). If the extension reports"
        say "'app is not running' on your machine, install Mozilla's own Firefox"
        say "from the .deb or the tarball (mozilla.org/firefox) instead."
        ;;
    esac
  done <<< "$kinds"
}

# ---------------------------------------------------------------------------
# 3. Desktop entry
# ---------------------------------------------------------------------------
install_desktop_entry() {
  if [ "$DESKTOP" != "1" ]; then
    say "==> 3/4 desktop entry (skipped, --no-desktop)"
    return
  fi
  say "==> 3/4 desktop entry"
  local dir="$HOME/.local/share/applications"
  local exec_bin
  if [ -x "$VENV_DIR/bin/python" ]; then
    exec_bin="$VENV_DIR/bin/python -m app.main"
  else
    exec_bin="$PY_CMD -m app.main"
  fi
  if [ "$DRY_RUN" = "1" ]; then
    say "  (dry-run) would write $dir/haulbay.desktop (Exec: $exec_bin)"
    return
  fi
  mkdir -p "$dir"
  cat > "$dir/haulbay.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Haulbay
Comment=Download HLS video streams with your browser session
Exec=$exec_bin
Path=$ROOT
Icon=video-x-generic
Terminal=false
Categories=Network;FileTransfer;
StartupNotify=false
EOF
  command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$dir" 2>/dev/null || true
  say "  wrote $dir/haulbay.desktop"
}

# ---------------------------------------------------------------------------
# 4. Media tools + summary
# ---------------------------------------------------------------------------
check_ffmpeg() {
  say "==> 4/4 media tools"
  if command -v ffmpeg >/dev/null 2>&1; then
    say "  ffmpeg found: $(command -v ffmpeg)"
    return
  fi
  say "  No system ffmpeg found."
  say "  The app falls back to the portable imageio-ffmpeg build (installed with"
  say "  the Python dependencies). For better performance install ffmpeg with"
  say "  your package manager, e.g.:"
  say "      sudo apt install ffmpeg"
}

summary() {
  cat <<DONE

Done. Next steps:

  1. Start the app:
       $([ -x "$VENV_DIR/bin/python" ] && echo "$VENV_DIR/bin/python -m app.main" || echo "$PY_CMD -m app.main")
     (or launch "Haulbay" from the menu)
  2. Load the extension in Firefox:
       about:debugging -> This Firefox -> Load Temporary Add-on...
       -> pick $ROOT/extension/manifest.json
     or use 'web-ext run' for a persistent install (the extension ID
     $EXT_ID matches the registered native-messaging manifest).
  3. Play a video and click the "Download" button over the player.
DONE
}

# ---------------------------------------------------------------------------
# the uninstall step (it was missing; the scheduled-start timer
# stayed behind)
# ---------------------------------------------------------------------------
uninstall() {
  local py="$PY_CMD"
  [ -x "$VENV_DIR/bin/python" ] && py="$VENV_DIR/bin/python"
  say "==> removing this user's Haulbay setup"
  if [ "$DRY_RUN" = "1" ]; then
    say "  (dry-run) would run: $py -m app.main --unregister"
  else
    (cd "$ROOT" && "$py" -m app.main --unregister) \
      || { warn "nothing more was removed (see the message above)."; exit 1; }
  fi
  run rm -f "$NATIVE_HOST_JS" "$HOME/.local/share/applications/haulbay.desktop"
  say "Done. Your downloads, settings and history are kept."
}

# ---------------------------------------------------------------------------
main() {
  if [ "$REAL_HOME_CHECK" = "1" ]; then
    # compare $HOME with the account's real home, as resolved folders (a
    # trailing slash or a link is the same home); unknown means refuse
    account_home=""
    if command -v getent >/dev/null 2>&1; then
      account_home="$(getent passwd "$(id -un)" 2>/dev/null | cut -d: -f6 || true)"
    fi
    if [ -z "$account_home" ]; then
      echo "Refusing to run: this account's home folder is unknown, so a sandbox" >&2
      echo "cannot be told from the real home. Pass --real to install for real." >&2
      exit 2
    fi
    if [ "$(cd "$HOME" 2>/dev/null && pwd -P)" = "$(cd "$account_home" 2>/dev/null && pwd -P)" ]; then
      echo "Refusing to run against the real home directory ($HOME)." >&2
      echo "Pass --real to override, or set HOME to a sandboxed directory." >&2
      exit 2
    fi
  fi
  [ -n "$PY_CMD" ] || { warn "python3 is required but was not found."; exit 1; }
  if [ "$UNINSTALL" = "1" ]; then
    uninstall
    return
  fi
  VENV_PY=""
  ensure_venv
  [ -x "$VENV_DIR/bin/python" ] && VENV_PY="$VENV_DIR/bin/python"
  say "==> 2/4 native messaging host"
  register_host
  install_desktop_entry
  check_ffmpeg
  summary
}

main "$@"
