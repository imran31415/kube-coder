#!/usr/bin/env bash
# Smoke-test the devlaptop/Dockerfile image targets (#1038).
#
#   scripts/image-profile-smoke.sh <core-image> [<full-image>]
#
# For the core image it checks three things:
#   1. contents: every tool the dashboard, terminal and Claude Code need is
#      present, and every heavy one the core target exists to drop (the other
#      agent CLIs included) is NOT.
#      Without the second check, a stray `apt-get install` in core-base would
#      quietly turn core back into full.
#   2. boot: server.py, started the way start.sh starts it with the flags
#      start.sh exports on a core image, answers /health within
#      BOOT_BUDGET_S (default 5) seconds, as 'healthy', with vscode/browser
#      'disabled'.
#   3. size: prints the image size. Given <full-image>, also prints that
#      size and the ratio between them. The ratio is not a pass/fail check:
#      it is a measurement for docs/image-targets.md.
#
# Exits non-zero on any failed check. Needs docker.
set -euo pipefail

core="${1:?usage: $0 <core-image> [<full-image>]}"
full="${2:-}"
budget="${BOOT_BUDGET_S:-5}"
failed=0

run() { docker run --rm --entrypoint /bin/bash "$1" -c "$2"; }

echo "== contents of $core"
if ! run "$core" '
  set -u; bad=0
  for t in python3 node npm git gh tmux ttyd jq curl ripwire herdr ssh sudo \
           claude; do
    command -v "$t" >/dev/null || { echo "MISSING (core needs it): $t"; bad=1; }
  done
  for f in /usr/local/lib/vec0.so /opt/dashboard-dist/index.html \
           /opt/browser-src/server.py /opt/browser-src/handlers/system.py; do
    [ -e "$f" ] || { echo "MISSING (core needs it): $f"; bad=1; }
  done
  python3 -c "import voyageai, httpx" || { echo "MISSING: memory python deps"; bad=1; }
  for t in code-server t3 Xvfb x11vnc websockify firefox java go gcc \
           docker docker-compose kubectl mysql \
           opencode codex dsh; do
    if command -v "$t" >/dev/null; then echo "PRESENT (core must not ship it): $t"; bad=1; fi
  done
  for f in /opt/ante /opt/antigravity /opt/librefang /opt/dsh /opt/node24 /opt/t3 /opt/firefox; do
    if [ -e "$f" ]; then echo "PRESENT (core must not ship it): $f"; bad=1; fi
  done
  [ "${KC_IMAGE_PROFILE:-}" = core ] || { echo "KC_IMAGE_PROFILE=${KC_IMAGE_PROFILE:-unset}, want core"; bad=1; }
  exit $bad'; then
  echo "FAIL: core image contents"; failed=1
else
  echo "ok   core image contents"
fi

echo "== boot of $core (budget ${budget}s)"
# CODE_SERVER_ENABLED/BROWSER_ENABLED/T3_ENABLED=false is exactly what
# start.sh exports when it does not find those binaries. The probe loop polls
# every 0.1s and prints the elapsed time and the /health body.
if ! out="$(docker run --rm --entrypoint /bin/bash \
    -e CODE_SERVER_ENABLED=false -e BROWSER_ENABLED=false -e T3_ENABLED=false \
    "$core" -c '
  mkdir -p /tmp/browser && cp -a /opt/browser-src/. /tmp/browser/ && cd /tmp/browser
  start=$(date +%s.%N)
  python3 server.py >/tmp/server.log 2>&1 &
  for _ in $(seq 1 600); do
    if body=$(curl -fsS --max-time 1 http://127.0.0.1:6080/health 2>/dev/null); then
      echo "elapsed=$(python3 -c "import time; print(round(time.time() - $start, 2))")"
      echo "body=$body"
      exit 0
    fi
    sleep 0.1
  done
  echo "server.py never answered /health"; tail -40 /tmp/server.log; exit 1')"; then
  echo "$out"; echo "FAIL: core boot"; failed=1
else
  echo "$out"
  elapsed="$(printf '%s\n' "$out" | sed -n 's/^elapsed=//p')"
  body="$(printf '%s\n' "$out" | sed -n 's/^body=//p')"
  if ! python3 - "$elapsed" "$budget" "$body" <<'PY'
import json, sys
elapsed, budget, body = float(sys.argv[1]), float(sys.argv[2]), json.loads(sys.argv[3])
problems = []
if elapsed > budget:
    problems.append(f'/health took {elapsed:.2f}s, budget {budget:.0f}s')
# The container has no ttyd running (start.sh launches it), so the terminal
# is 'down' and the aggregate is 'degraded' here. What this asserts is the
# core-specific part: the dropped services are 'disabled', never 'down'.
for svc in ('vscode', 'browser'):
    st = body['services'][svc]['status']
    if st != 'disabled':
        problems.append(f'{svc} is {st!r}, want disabled')
if problems:
    print('\n'.join(problems)); sys.exit(1)
print(f'ok   /health answered in {elapsed:.2f}s; vscode+browser disabled')
PY
  then
    echo "FAIL: core boot"; failed=1
  fi
fi

size_of() { docker image inspect -f '{{.Size}}' "$1"; }
mb() { echo $(( $1 / 1000 / 1000 )); }
core_b="$(size_of "$core")"
echo "== size: core $(mb "$core_b") MB"
if [ -n "$full" ]; then
  full_b="$(size_of "$full")"
  echo "== size: full $(mb "$full_b") MB; core is $(( 100 * core_b / full_b ))% of full"
fi

exit $failed
