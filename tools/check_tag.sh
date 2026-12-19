#!/usr/bin/env bash
# A version tag must be "v" + the app's version in app/__init__.py:
# the update check reads the app
# version from the tag. Run by the first job of build.yml and release.yml on
# a tag (GITHUB_REF_NAME); the add-on keeps its own version.
set -euo pipefail
cd "$(dirname "$0")/.."
ref="${GITHUB_REF_NAME:-}"
version="$(sed -n 's/^__version__ = "\([0-9][0-9.]*\)"$/\1/p' app/__init__.py)"
if [ -z "$version" ]; then
  echo "::error::no __version__ found in app/__init__.py"
  exit 1
fi
if [ "$ref" != "v$version" ]; then
  echo "::error::the tag '$ref' is not v$version (app/__init__.py): fix the tag or the version"
  exit 1
fi
echo "the tag $ref matches the app version"
