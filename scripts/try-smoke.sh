#!/usr/bin/env bash
# Smoke-test "Try in Docker" (#1040): docker compose up -> checks -> down.
#
# Boots docker-compose.yml from the repo root, then checks, through the edge
# proxy (the only published port), that:
#   - /health is healthy and the dashboard SPA HTML is served at /
#   - the ttyd terminal answers at /terminal/ and upgrades its websocket
#   - the Task API creates a tmux session (and kills it again)
#   - the dashboard is published on 127.0.0.1 only
#   - state in /home/dev survives `docker compose restart`
# and tears everything down (volumes included) on exit.
#
# Usage: scripts/try-smoke.sh
# Env:   KC_SMOKE_NO_BUILD=1   use an existing $KC_IMAGE, never build (CI)
#        KC_SMOKE_KEEP=1       leave the stack running afterwards
#        KC_SMOKE_HOST_CHECK=0 skip curling the published host port (when the
#                              Docker daemon is remote, e.g. a DinD sidecar)
#        KC_SMOKE_PORT=16080   host port for the smoke stack
#        KC_IMAGE, KC_CODE_SERVER, KC_BROWSER, KC_T3 — as in compose
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"

# A project name of its own so the smoke run never touches (or deletes the
# volumes of) a `docker compose up` you are actually using.
# Its own host port too (KC_SMOKE_PORT), so it never collides with one on 6080.
export COMPOSE_PROJECT_NAME="${COMPOSE_PROJECT_NAME:-kube-coder-smoke}"
export KC_PORT="${KC_SMOKE_PORT:-16080}"
port="$KC_PORT"
dc() { docker compose "$@"; }
in_ws() { dc exec -T workspace "$@"; }
# HTTP through the edge, from inside the compose network.
edge_curl() { in_ws curl -sS --max-time 20 "$@"; }

fail() { echo "FAIL: $*" >&2; dc logs --no-color --tail=80 >&2 || true; exit 1; }
ok() { echo "ok   $*"; }

cleanup() {
  if [ "${KC_SMOKE_KEEP:-0}" = "1" ]; then
    echo "KC_SMOKE_KEEP=1: leaving project $COMPOSE_PROJECT_NAME running"
  else
    dc down -v --remove-orphans >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

up_args=(-d --wait --wait-timeout 300)
[ "${KC_SMOKE_NO_BUILD:-0}" = "1" ] && up_args+=(--no-build)
start=$(date +%s)
dc up "${up_args[@]}" || fail "docker compose up did not reach healthy"
ok "docker compose up healthy in $(( $(date +%s) - start ))s"

health="$(edge_curl http://edge:8080/health)" || fail "/health unreachable through the edge"
echo "$health" | grep -q '"status": *"healthy"' || fail "/health not healthy: $health"
echo "$health" | grep -q '"terminal": *{"status": *"up"' || fail "/health: terminal not up: $health"
ok "/health healthy, terminal up"

edge_curl http://edge:8080/ | grep -qi '<!doctype html' || fail "/ did not serve the dashboard HTML"
ok "/ serves the dashboard SPA"

code="$(edge_curl -o /dev/null -w '%{http_code}' http://edge:8080/terminal/)"
[ "$code" = "200" ] || fail "/terminal/ returned $code"
# ttyd answers the upgrade with 101 and then holds the socket open, so curl
# times out after the status line — the status is what we check.
code="$(in_ws curl -sS -o /dev/null -w '%{http_code}' --max-time 3 \
  -H 'Connection: Upgrade' -H 'Upgrade: websocket' -H 'Sec-WebSocket-Version: 13' \
  -H 'Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==' -H 'Sec-WebSocket-Protocol: tty' \
  http://edge:8080/terminal/ws 2>/dev/null || true)"
[ "$code" = "101" ] || fail "/terminal/ws websocket upgrade returned '$code', want 101"
ok "/terminal/ serves ttyd and upgrades its websocket"

task="$(edge_curl -X POST http://edge:8080/api/claude/tasks \
  -H 'Content-Type: application/json' \
  -d '{"prompt":"try-smoke: no-op","workdir":"/home/dev"}')" || fail "POST /api/claude/tasks failed"
task_id="$(printf '%s' "$task" | sed -n 's/.*"task_id": *"\([^"]*\)".*/\1/p')"
session="$(printf '%s' "$task" | sed -n 's/.*"tmux_session": *"\([^"]*\)".*/\1/p')"
{ [ -n "$task_id" ] && [ -n "$session" ]; } || fail "task create response missing task_id/tmux_session: $task"
in_ws tmux has-session -t "$session" 2>/dev/null || fail "tmux session $session was not created"
edge_curl -X DELETE "http://edge:8080/api/claude/tasks/$task_id" -o /dev/null || fail "DELETE task $task_id failed"
ok "Task API created tmux session $session (then killed it)"

published="$(dc port edge 8080)"
case "$published" in
  127.0.0.1:*) ok "dashboard published on $published only" ;;
  *) fail "edge published on '$published', want 127.0.0.1:<port>" ;;
esac

if [ "${KC_SMOKE_HOST_CHECK:-1}" = "1" ]; then
  curl -fsS --max-time 20 "http://127.0.0.1:$port/health" | grep -q '"status"' \
    || fail "http://127.0.0.1:$port/health unreachable from this host"
  ok "http://127.0.0.1:$port/health reachable from the host"
fi

marker="/home/dev/.kc-try-smoke-$$"
in_ws sh -c "echo persisted > $marker"
dc restart workspace >/dev/null
# `restart` doesn't wait for health; poll the same check compose uses.
for _ in $(seq 1 60); do
  in_ws curl -fsS -o /dev/null --max-time 5 http://127.0.0.1:6080/livez 2>/dev/null && break
  sleep 2
done
in_ws curl -fsS -o /dev/null --max-time 5 http://127.0.0.1:6080/livez || fail "workspace not live after restart"
[ "$(in_ws cat "$marker")" = "persisted" ] || fail "$marker did not survive docker compose restart"
edge_curl http://edge:8080/health | grep -q '"status"' || fail "/health unreachable after restart"
ok "/home/dev state survives docker compose restart"

echo "PASS: Try in Docker smoke test"
