#!/usr/bin/env bash
# Tests for scripts/local-apple.sh + the Makefile's LOCAL_DRIVER routing (#879).
#
# Apple's `container` only exists on macOS 26 / Apple silicon, so CI can never
# run the real thing. What CAN be pinned offline, by shimming container /
# kubectl / curl on PATH and recording every call:
#   * the cluster is created with the name the Makefile's --context uses, the
#     laptop sizing, and --shared-image-store (no registry otherwise);
#   * every kubectl call names that context — never the current one;
#   * an existing-but-dead cluster fails loudly instead of being re-created
#     (re-create = losing the workspace PVC);
#   * LOCAL_CNI=calico hands `cluster create` a manifest whose IP pool is moved
#     off 192.168.0.0/16, and a failed download aborts before create;
#   * the apple driver deploys with pullPolicy Always (IfNotPresent would keep
#     a stale :local image) while the minikube path is unchanged.
#
# Run:  bash scripts/local_apple_test.sh
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
SCRIPT="$HERE/local-apple.sh"
PASS=0; FAIL=0
ok()  { PASS=$((PASS+1)); printf '  ok   %s\n' "$1"; }
bad() { FAIL=$((FAIL+1)); printf '  FAIL %s\n     %s\n' "$1" "${2:-}"; }

T="$(mktemp -d)"
trap 'rm -rf "$T"' EXIT
SHIMS="$T/bin"; mkdir -p "$SHIMS"
export KC_LOG="$T/calls.log"

# container: `cluster list -q` prints $KC_CLUSTERS; `system status` honors
# KC_SYSTEM_DOWN; everything is logged.
cat > "$SHIMS/container" <<'SHIM'
#!/usr/bin/env bash
echo "container $*" >> "$KC_LOG"
case "$*" in
  "system status"*) [ -z "${KC_SYSTEM_DOWN:-}" ]; exit ;;
  "cluster list -q"*) [ -n "${KC_CLUSTERS:-}" ] && printf '%s\n' $KC_CLUSTERS; exit 0 ;;
  "build "*) echo "cwd=$PWD" >> "$KC_LOG" ;;
esac
exit 0
SHIM
# kubectl: `config get-contexts -o name` prints $KC_CONTEXTS; `get nodes`
# honors KC_API_DOWN.
cat > "$SHIMS/kubectl" <<'SHIM'
#!/usr/bin/env bash
echo "kubectl $*" >> "$KC_LOG"
case "$*" in
  "config get-contexts -o name") printf '%s\n' ${KC_CONTEXTS:-} ;;
  *"get nodes"*) [ -z "${KC_API_DOWN:-}" ]; exit ;;
esac
exit 0
SHIM
# curl: serves a calico.yaml with the upstream commented-out pool stanza.
cat > "$SHIMS/curl" <<'SHIM'
#!/usr/bin/env bash
echo "curl $*" >> "$KC_LOG"
[ -z "${KC_CURL_FAIL:-}" ] || exit 22
out=""; while [ $# -gt 0 ]; do [ "$1" = "-o" ] && out="$2"; shift; done
cat > "$out" <<'YAML'
            - name: CALICO_NETWORKING_BACKEND
              value: "bird"
            # - name: CALICO_IPV4POOL_CIDR
            #   value: "192.168.0.0/16"
YAML
SHIM
chmod +x "$SHIMS"/*

run() {  # run <subcommand> [VAR=val ...] — fresh log + cache each time
  : > "$KC_LOG"
  local sub="$1"; shift
  env PATH="$SHIMS:$PATH" LOCAL_APPLE_CACHE="$T/cache.$RANDOM" \
      KC_CLUSTERS="" KC_CONTEXTS="kube-coder" "$@" bash "$SCRIPT" "$sub" > "$T/out" 2>&1
}
has()  { grep -qF -- "$1" "$KC_LOG"; }

echo "== up: fresh cluster"
if run up; then ok "exits 0"; else bad "exits 0" "$(cat "$T/out")"; fi
has "container cluster create --name kube-coder --cpus 4 --memory 6g --shared-image-store" \
  && ok "creates kube-coder (4 CPU / 6g) with --shared-image-store" || bad "create args" "$(grep create "$KC_LOG")"
grep 'cluster create' "$KC_LOG" | grep -q -- '--cni' && bad "no --cni by default" || ok "no --cni by default"
stray="$(grep '^kubectl ' "$KC_LOG" | grep -v '^kubectl config get-contexts' | grep -v -- '--context kube-coder' || true)"
[ -z "$stray" ] && ok "every kubectl call names --context kube-coder" || bad "kubectl without context" "$stray"
has "deploy/static/provider/kind/deploy.yaml" && ok "applies ingress-nginx kind manifest" || bad "ingress-nginx"
has "--kubelet-insecure-tls" && ok "metrics-server gets --kubelet-insecure-tls" || bad "metrics-server patch"
grep -q 'IGNORES NetworkPolicy' "$T/out" && ok "warns kindnet ignores NetworkPolicy" || bad "kindnet warning"

echo "== up: existing, healthy cluster"
run up KC_CLUSTERS="other kube-coder" && ok "exits 0" || bad "exits 0" "$(cat "$T/out")"
has "cluster create" && bad "does not re-create" || ok "does not re-create"

echo "== up: existing cluster whose API is down (after system stop / reboot)"
run up KC_CLUSTERS="kube-coder" KC_API_DOWN=1 && bad "fails" || ok "fails"
has "cluster create" && bad "never re-creates it (would lose the PVC)" || ok "never re-creates it (would lose the PVC)"
has " apply " && bad "applies nothing" || ok "applies nothing"
grep -q 'BACKUP_RESTORE' "$T/out" && ok "points at the backup doc" || bad "backup hint" "$(cat "$T/out")"

echo "== up: context missing after create"
run up KC_CONTEXTS="minikube" && bad "fails" || ok "fails"
has " apply " && bad "applies nothing to an unknown context" || ok "applies nothing to an unknown context"

echo "== up: LOCAL_CNI=calico"
run up LOCAL_CNI=calico && ok "exits 0" || bad "exits 0" "$(cat "$T/out")"
cni="$(grep 'cluster create' "$KC_LOG" | sed -n 's/.*--cni \([^ ]*\).*/\1/p')"
if [ -n "$cni" ] && [ -f "$cni" ]; then
  ok "passes --cni <manifest>"
  grep -q '^            - name: CALICO_IPV4POOL_CIDR' "$cni" && grep -q '^              value: "10.244.0.0/16"' "$cni" \
    && ok "pool CIDR enabled at 10.244.0.0/16" || bad "pool CIDR" "$(cat "$cni")"
  grep -q '192.168.0.0/16' "$cni" && bad "192.168.0.0/16 gone" || ok "192.168.0.0/16 gone"
else bad "passes --cni <manifest>" "$(grep create "$KC_LOG")"; fi
grep -q 'IGNORES NetworkPolicy' "$T/out" && bad "no kindnet warning with calico" || ok "no kindnet warning with calico"

echo "== up: calico download fails"
run up LOCAL_CNI=calico KC_CURL_FAIL=1 && bad "fails" || ok "fails"
has "cluster create" && bad "does not create a cluster without the CNI" || ok "does not create a cluster without the CNI"

echo "== up: LOCAL_CNI=<missing path>"
run up LOCAL_CNI="$T/nope.yaml" && bad "fails" || ok "fails"
has "cluster create" && bad "does not create" || ok "does not create"

echo "== preflight"
run up KC_SYSTEM_DOWN=1 && bad "fails when container system is stopped" || ok "fails when container system is stopped"
grep -q 'container system start' "$T/out" && ok "says how to start it" || bad "start hint"
mkdir -p "$T/nocontainer"; for b in bash env grep sed cat dirname mkdir; do ln -sf "$(command -v $b)" "$T/nocontainer/$b"; done
: > "$KC_LOG"
env PATH="$T/nocontainer" bash "$SCRIPT" up > "$T/out" 2>&1 && bad "fails without container" || ok "fails without container"
grep -q 'apple/container/releases' "$T/out" && ok "points at the installer" || bad "install hint" "$(cat "$T/out")"

echo "== build / keeper-build / down-cluster"
run build && has "container build -t kube-coder:local -f devlaptop/Dockerfile ." && has "cwd=$ROOT" \
  && ok "build: container build from repo root" || bad "build" "$(cat "$KC_LOG")"
run keeper-build && has "container build -t kube-coder-keeper:local -f keeper/Dockerfile ." \
  && ok "keeper-build" || bad "keeper-build" "$(cat "$KC_LOG")"
run down-cluster && has "container cluster delete --name kube-coder" \
  && ok "down-cluster deletes kube-coder" || bad "down-cluster" "$(cat "$KC_LOG")"
run bogus && bad "unknown subcommand fails" || ok "unknown subcommand fails"

echo "== Makefile routing"
if command -v make >/dev/null; then
  mk() { make -s -C "$ROOT" -n "$@" 2>&1; }
  a="$(mk local-deploy LOCAL_DRIVER=apple KEEPER=1)"
  echo "$a" | grep -q -- '--set image.pullPolicy=Always' && echo "$a" | grep -q -- 'keeper.imagePullPolicy=Always' \
    && ok "apple deploy: pullPolicy Always (workspace + keeper)" || bad "apple pull policy" "$a"
  m="$(mk local-deploy KEEPER=1)"
  echo "$m" | grep -q 'image.pullPolicy' && bad "minikube deploy: no pullPolicy override" "$m" || ok "minikube deploy: no pullPolicy override"
  echo "$m" | grep -q -- 'keeper.imagePullPolicy=Never' && ok "minikube keeper stays Never" || bad "minikube keeper" "$m"
  for t in local-up:up local-build:build keeper-build-local:keeper-build; do
    mk "${t%%:*}" LOCAL_DRIVER=apple | grep -q "scripts/local-apple.sh ${t##*:}" \
      && ok "apple ${t%%:*} -> local-apple.sh ${t##*:}" || bad "apple ${t%%:*}"
  done
  mk local-up | grep -q 'minikube start' && ok "default driver is still minikube" || bad "default driver"
  mk local-down LOCAL_DRIVER=apple DELETE=1 | grep -q 'local-apple.sh down-cluster' && ok "apple local-down DELETE=1" || bad "apple local-down"
  # Captured first: make exits 2 here by design, which pipefail would report.
  e="$(mk local-up LOCAL_DRIVER=bogus)"
  echo "$e" | grep -q "LOCAL_DRIVER must be" && ok "rejects unknown LOCAL_DRIVER" || bad "LOCAL_DRIVER validation"
else
  echo "  skip (no make)"
fi

echo ""
echo "local-apple: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
