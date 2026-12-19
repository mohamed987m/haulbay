#!/usr/bin/env bash
# every Linux artifact from one frozen build.
#
#   tools/build_linux.sh <out-dir> [--frozen <frozen-folder>]
#
# Without --frozen it freezes first, in a throw-away AlmaLinux 9 container
# (docker; tools/freeze_linux.sh). Then, from the repository root:
#   haulbay_<v>-1_amd64.deb, haulbay-<v>-1.x86_64.rpm,
#   haulbay-<v>-1-x86_64.pkg.tar.zst      (nfpm, packaging/linux/nfpm.yaml)
#   haulbay-<v>-linux-x86_64.tar.gz       (install-user.sh, no root)
#   SHA256SUMS
# nfpm comes from NFPM=<path>, the PATH, or a pinned download (checksum checked).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="$(mkdir -p "${1:?usage: build_linux.sh <out-dir> [--frozen <dir>]}" && cd "$1" && pwd)"
FROZEN=""
if [ "${2:-}" = "--frozen" ]; then FROZEN="$(cd "${3:?--frozen needs a folder}" && pwd)"; fi

BASE_IMAGE="almalinux:9@sha256:02df05719ef287ebd0df0a1eedb9172a00bd70703aed7b25660e426b8e0d6047"
NFPM_VERSION="2.49.0"
NFPM_SHA256="2afaa5ffb5e3493402e31e7c67a5a1fb42133e3f66fc315ca0051934125561c7"
VERSION="$(sed -n 's/^__version__ = "\(.*\)"$/\1/p' "$ROOT/app/__init__.py")"
[ -n "$VERSION" ] || { echo "no __version__ in app/__init__.py" >&2; exit 1; }

WORK="$(mktemp -d)"
trap 'rm -rf -- "$WORK"' EXIT

if [ -z "$FROZEN" ]; then
  echo "==> freezing in $BASE_IMAGE"
  docker run --rm -v "$ROOT:/src:ro" -v "$WORK:/out" "$BASE_IMAGE" bash -c '
    set -e
    dnf -y -q install python3.12 python3.12-devel python3.12-pip binutils fontconfig \
      freetype glib2 libxkbcommon dbus-libs mesa-libEGL mesa-libGL >/dev/null
    /src/tools/freeze_linux.sh /out/frozen
    chown -R "$0" /out' "$(id -u):$(id -g)"
  FROZEN="$WORK/frozen/haulbay"
fi
if [ ! -x "$FROZEN/haulbay" ] || [ ! -x "$FROZEN/haulbay-host" ]; then
  echo "not a frozen folder: $FROZEN" >&2; exit 1
fi

NFPM="${NFPM:-$(command -v nfpm || true)}"
if [ -z "$NFPM" ]; then
  echo "==> fetching nfpm $NFPM_VERSION"
  tarball="nfpm_${NFPM_VERSION}_Linux_x86_64.tar.gz"
  curl -fsSL -o "$WORK/$tarball" \
    "https://github.com/goreleaser/nfpm/releases/download/v${NFPM_VERSION}/$tarball"
  echo "$NFPM_SHA256  $WORK/$tarball" | sha256sum -c --quiet
  tar -xzf "$WORK/$tarball" -C "$WORK" nfpm
  NFPM="$WORK/nfpm"
fi

echo "==> packages $VERSION (.deb, .rpm, Arch)"
cd "$ROOT"
# nfpm expands variables in some fields only, never in file paths: fill both in
sed -e "s|\${HAULBAY_FROZEN}|$FROZEN|g" -e "s|\${HAULBAY_VERSION}|$VERSION|g" \
  packaging/linux/nfpm.yaml > "$WORK/nfpm.yaml"
for packager in deb rpm archlinux; do
  "$NFPM" package --config "$WORK/nfpm.yaml" --packager "$packager" --target "$OUT/"
done

echo "==> the user-level archive"
stage="$WORK/haulbay-$VERSION"
mkdir -p "$stage/icons"
cp -a "$FROZEN" "$stage/haulbay"
cp -R packaging/linux/icons/hicolor "$stage/icons/hicolor"
install -m 0755 packaging/linux/install-user.sh "$stage/install-user.sh"
chmod -R u=rwX,go=rX "$stage"       # the builder's umask never reaches the archive
tar -C "$WORK" --owner=0 --group=0 -czf "$OUT/haulbay-$VERSION-linux-x86_64.tar.gz" "haulbay-$VERSION"

cd "$OUT"
sha256sum haulbay[-_]"$VERSION"* > SHA256SUMS
cat SHA256SUMS
