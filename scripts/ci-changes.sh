#!/usr/bin/env bash
# Decide which of CI's slow jobs a pull request needs (.github/workflows/ci.yml,
# job `changes`). Reads changed paths on stdin, one per line, and prints
# `name=true|false` lines for $GITHUB_OUTPUT:
#
#   runtime  something outside the docs and the mobile/desktop apps changed:
#            build and boot the images, run the Dex browser flows
#   image    what goes into an image besides our own code changed: scan it
#   deps     a dependency list or its audit allowlist changed: audit it
#
# Unsure means true. An empty list (the diff failed) and a change to CI itself
# both run everything, and pushes to main never ask.
set -euo pipefail

runtime=false image=false deps=false seen=false
while IFS= read -r path; do
  [ -n "$path" ] || continue
  seen=true
  case "$path" in
    .github/workflows/ci.yml|scripts/ci-changes.sh) runtime=true image=true deps=true ;;
  esac
  case "$path" in
    devlaptop/*|provisioner/*|keeper/*|.trivyignore|.dockerignore) image=true ;;
  esac
  case "${path##*/}" in
    package.json|package-lock.json|yarn.lock|audit-ci.jsonc|requirements*.txt) deps=true ;;
  esac
  # None of these reach an image: .dockerignore drops docs/ and mobile/, and no
  # Dockerfile copies the rest. A new top-level directory counts as runtime.
  case "$path" in
    docs/*|mobile/*|desktop/*|ios-assets/*|android-assets/*) ;;
    */*) runtime=true ;;
    *.md) ;;
    *) runtime=true ;;
  esac
done
[ "$seen" = true ] || runtime=true image=true deps=true

echo "runtime=$runtime"
echo "image=$image"
echo "deps=$deps"
