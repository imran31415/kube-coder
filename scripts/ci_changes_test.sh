#!/usr/bin/env bash
# Tests for scripts/ci-changes.sh. Offline.
set -euo pipefail
cd "$(dirname "$0")"
fails=0
check() { # name, expected "runtime image deps", paths...
  local name=$1 want=$2 got; shift 2
  got=$(printf '%s\n' "$@" | bash ./ci-changes.sh | cut -d= -f2 | paste -sd' ' -)
  if [ "$got" = "$want" ]; then echo "ok   $name"; else echo "FAIL $name: want '$want', got '$got'"; fails=$((fails + 1)); fi
}
check "docs only"                  "false false false" docs/a.md README.md
check "mobile code only"           "false false false" mobile/src/App.tsx ios-assets/x.png
check "mobile lockfile"            "false false true"  mobile/package-lock.json
check "server code"                "true false false"  charts/workspace/server.py
check "one app file among docs"    "true false false"  docs/a.md charts/workspace/web/src/main.tsx mobile/App.tsx
check "a README inside a chart"    "true false false"  charts/workspace/README.md
check "dashboard lockfile"         "true false true"   charts/workspace/web/yarn.lock
check "Python requirements"        "true true true"    devlaptop/requirements.txt
check "Dockerfile"                 "true true false"   devlaptop/Dockerfile
check "keeper"                     "true true false"   keeper/main.go
check "Trivy allowlist"            "true true false"   .trivyignore
check "Makefile"                   "true false false"  Makefile
check "unknown top-level folder"   "true false false"  newthing/a.txt
check "CI itself"                  "true true true"    .github/workflows/ci.yml
check "no paths: run everything"   "true true true"    ""
[ "$fails" = 0 ] || exit 1
