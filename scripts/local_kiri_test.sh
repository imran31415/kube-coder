#!/usr/bin/env bash
# Tests for scripts/local-kiri.sh + Makefile LOCAL_DRIVER=kiri routing (#1049).
#
# Runs offline by shimming kiri/docker/kubectl on PATH and asserting the exact
# commands emitted (context preservation, ingress-nginx + metrics-server apply,
# image build + ctr import into kiri-k8s, delete, and Makefile routing).
#
# Run:  bash scripts/local_kiri_test.sh
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
SCRIPT="$HERE/local-kiri.sh"

PASS=0
FAIL=0
ok()  { PASS=$((PASS + 1)); echo "ok   $1"; }
bad() { FAIL=$((FAIL + 1)); echo "FAIL $1: ${2:-}" >&2; }

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

make_stubs() {
  local dir="$TMP/bin-$1"
  mkdir -p "$dir"
  cat > "$dir/kiri" <<EOF
#!/usr/bin/env bash
echo "kiri \$*" >> "$TMP/log-$1"
EOF
  cat > "$dir/docker" <<EOF
#!/usr/bin/env bash
echo "docker \$*" >> "$TMP/log-$1"
if [ "\$1" = "--context" ] && [ "\$3" = "save" ]; then
  echo "FAKE_TAR_BYTES"
fi
if [ "\$1" = "--context" ] && [ "\$3" = "exec" ]; then
  cat >/dev/null
fi
EOF
  cat > "$dir/kubectl" <<EOF
#!/usr/bin/env bash
echo "kubectl \$*" >> "$TMP/log-$1"
case "\$*" in
  "config current-context") echo "prod-ctx" ;;
  "config get-contexts -o name") printf "prod-ctx\nkiri\n" ;;
  *"get deployment metrics-server -o jsonpath"*) echo '["/metrics-server"]' ;;
  *"get deployment metrics-server"*) if [ -n "\${KC_NO_MS:-}" ]; then exit 1; fi ;;
esac
EOF
  chmod +x "$dir/kiri" "$dir/docker" "$dir/kubectl"
  echo "$dir"
}

# 1. up starts kiri k8s, restores previous kubectl context, installs ingress + metrics
BIN="$(make_stubs up)"
PATH="$BIN:$PATH" bash "$SCRIPT" up >/dev/null
LOG="$(cat "$TMP/log-up")"
echo "$LOG" | grep -q '^kiri k8s start$' && ok "up runs kiri k8s start" || bad "up start" "$LOG"
echo "$LOG" | grep -q '^kubectl config use-context prod-ctx$' && ok "up restores previous kubectl context" || bad "up restore ctx" "$LOG"
echo "$LOG" | grep -q '^kubectl --context kiri apply -f .*ingress-nginx/controller-v[0-9.]*/deploy/static/provider/cloud/deploy.yaml$' \
  && ok "up installs ingress-nginx's cloud manifest (no hostPorts to fight k3s ServiceLB)" || bad "up ingress" "$LOG"
! echo "$LOG" | grep -q 'provider/kind/' && ok "up never applies the kind ingress manifest (controller would stay Pending)" || bad "kind manifest" "$LOG"
! echo "$LOG" | grep -qE 'metrics-server.*(apply|patch)|apply -f .*metrics-server' \
  && ok "up keeps k3s's bundled metrics-server (no apply/patch over it)" || bad "up metrics bundled" "$LOG"

# 1b. a cluster without metrics-server gets the pinned one, patched for kubelet TLS
BIN="$(make_stubs upnoms)"
KC_NO_MS=1 PATH="$BIN:$PATH" bash "$SCRIPT" up >/dev/null
LOG="$(cat "$TMP/log-upnoms")"
echo "$LOG" | grep -q '^kubectl --context kiri apply -f .*metrics-server/releases/download/v[0-9.]*/components.yaml$' \
  && echo "$LOG" | grep -q '^kubectl --context kiri -n kube-system patch deployment metrics-server' \
  && ok "up installs + patches metrics-server only when the cluster has none" || bad "up metrics install" "$LOG"

# 2. build builds with --target when core and pipes docker save -> ctr images import
BIN="$(make_stubs build)"
PATH="$BIN:$PATH" LOCAL_IMAGE_TARGET=core bash "$SCRIPT" build >/dev/null
LOG="$(cat "$TMP/log-build")"
echo "$LOG" | grep -q '^docker --context kiri build --target core -t kube-coder:local -f devlaptop/Dockerfile \.$' \
  && ok "build passes --target core on docker --context kiri" || bad "build cmd" "$LOG"
echo "$LOG" | grep -q '^docker --context kiri save kube-coder:local$' \
  && ok "build saves image from kiri context" || bad "build save" "$LOG"
echo "$LOG" | grep -q '^docker --context kiri exec -i kiri-k8s ctr -n k8s.io images import -$' \
  && ok "build imports image into kiri-k8s containerd" || bad "build import" "$LOG"

# 3. keeper-build builds keeper and imports into k3s
BIN="$(make_stubs keeper)"
PATH="$BIN:$PATH" bash "$SCRIPT" keeper-build >/dev/null
LOG="$(cat "$TMP/log-keeper")"
echo "$LOG" | grep -q '^docker --context kiri build -t kube-coder-keeper:local -f keeper/Dockerfile \.$' \
  && ok "keeper-build builds keeper/Dockerfile" || bad "keeper build" "$LOG"
echo "$LOG" | grep -q '^docker --context kiri exec -i kiri-k8s ctr -n k8s.io images import -$' \
  && ok "keeper-build imports keeper image" || bad "keeper import" "$LOG"

# 4. down-cluster calls kiri k8s delete
BIN="$(make_stubs down)"
PATH="$BIN:$PATH" bash "$SCRIPT" down-cluster >/dev/null
LOG="$(cat "$TMP/log-down")"
echo "$LOG" | grep -q '^kiri k8s delete$' && ok "down-cluster deletes kiri k8s" || bad "down-cluster" "$LOG"

# 5. Makefile LOCAL_DRIVER=kiri routing
mk() { make -C "$ROOT" -n --no-print-directory "$@" 2>&1; }

for pair in "local-up:up" "local-build:build" "keeper-build-local:keeper-build"; do
  r="$(mk "${pair%%:*}" LOCAL_DRIVER=kiri)"
  echo "$r" | grep -q "scripts/local-kiri.sh ${pair##*:}" \
    && ok "kiri ${pair%%:*} -> local-kiri.sh ${pair##*:}" || bad "kiri ${pair%%:*}" "$r"
done

r="$(mk local-up LOCAL_DRIVER=kiri)"
echo "$r" | grep -q "LOCAL_PROFILE=kiri" && ok "kiri defaults LOCAL_PROFILE=kiri" || bad "kiri default profile" "$r"

r="$(mk local-deploy LOCAL_DRIVER=kiri)"
echo "$r" | grep -q -- "--kube-context kiri" && ok "kiri local-deploy targets kiri context" || bad "kiri deploy ctx" "$r"
echo "$r" | grep -q -- "--set image.pullPolicy=Never" && ok "kiri local-deploy sets image.pullPolicy=Never" || bad "kiri pullPolicy" "$r"

li="$(mk local-info LOCAL_DRIVER=kiri)"
echo "$li" | grep -q "make local-forward LOCAL_DRIVER=kiri" && ok "kiri local-info prints LOCAL_DRIVER=kiri hint" || bad "kiri local-info" "$li"

r="$(mk local-down LOCAL_DRIVER=kiri DELETE=1)"
echo "$r" | grep -q "local-kiri.sh down-cluster" && ok "kiri local-down DELETE=1 calls down-cluster" || bad "kiri down" "$r"

echo "local-kiri: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
