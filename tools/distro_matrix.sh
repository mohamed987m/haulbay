#!/usr/bin/env bash
# tools/distro_smoke.sh on every supported distribution, each
# in its own throw-away container (docker), from a folder of built packages:
#
#   tools/distro_matrix.sh <packages-dir> [image ...]
#
# Without images it runs the whole list below.
# The packages and the scripts are mounted read-only; nothing else is shared.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PKGS="$(cd "${1:?usage: distro_matrix.sh <packages-dir> [image ...]}" && pwd)"
shift
IMAGES=("$@")
if [ "${#IMAGES[@]}" = 0 ]; then
  IMAGES=(ubuntu:22.04 ubuntu:24.04 ubuntu:26.04 debian:12 debian:13
          linuxmintd/mint22-amd64 fedora:42 fedora:latest
          opensuse/leap:15.6 opensuse/tumbleweed archlinux:latest)
fi

package_for() {
  case "$1" in
    ubuntu:*|debian:*|linuxmintd/*) ls "$PKGS"/haulbay_*_amd64.deb ;;
    fedora:*|opensuse/*) ls "$PKGS"/haulbay-*.x86_64.rpm ;;
    archlinux:*) ls "$PKGS"/haulbay-*-x86_64.pkg.tar.zst ;;
    *) echo "no package type for $1" >&2; return 1 ;;
  esac
}

failed=()
for image in "${IMAGES[@]}"; do
  pkg="$(package_for "$image" | head -1)"
  if docker run --rm -v "$PKGS:/pkgs:ro" -v "$ROOT/tools:/tools:ro" "$image" \
       bash /tools/distro_smoke.sh "/pkgs/$(basename "$pkg")"; then
    echo "OK    $image"
  else
    echo "FAIL  $image"
    failed+=("$image")
  fi
done
[ "${#failed[@]}" = 0 ] || { echo "failed on: ${failed[*]}" >&2; exit 1; }
echo "all ${#IMAGES[@]} distributions passed"
