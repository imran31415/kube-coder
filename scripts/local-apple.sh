#!/usr/bin/env bash
# The Apple `container` backend for `make local` (#879).
#
#   make local LOCAL_DRIVER=apple
#
# Swaps Docker Desktop + minikube for Apple's `container cluster` (a kind-style
# Kubernetes node in a lightweight VM; macOS 26 + Apple silicon only). The
# chart, the values file and every other `local-*` target are unchanged — the
# Makefile only routes the cluster-lifecycle and image-build steps here.
#
# Subcommands (all read their settings from env; the Makefile passes them):
#   up             create the cluster (if absent) + ingress-nginx + metrics-server
#   build          `container build` the workspace image into the local store
#   keeper-build   same for the keeper image (#728)
#   down-cluster   delete the cluster (DESTROYS the local PVC)
#
# Env:
#   LOCAL_PROFILE   cluster name == kubectl context name     (default kube-coder)
#   LOCAL_IMAGE     workspace image tag                       (default kube-coder:local)
#   LOCAL_KEEPER_IMAGE                                        (default kube-coder-keeper:local)
#   LOCAL_CNI       empty (bundled kindnet, IGNORES NetworkPolicy), `calico`,
#                   or a path to a plain CNI manifest
#   LOCAL_CPUS / LOCAL_MEMORY   node size                     (default 4 / 6g)
#   LOCAL_APPLE_POD_CIDR   Calico IP pool                     (default 10.244.0.0/16)
#   LOCAL_APPLE_CACHE      where downloaded manifests live    (default ${TMPDIR:-/tmp}/kube-coder-local-apple)
#
# Safety: like the minikube targets, every kubectl call names the cluster's
# context explicitly, so this never touches whatever context is current.
#
# Keep this bash-3.2 compatible: it runs on macOS's /bin/bash.
set -euo pipefail

LOCAL_PROFILE="${LOCAL_PROFILE:-kube-coder}"
LOCAL_IMAGE="${LOCAL_IMAGE:-kube-coder:local}"
LOCAL_KEEPER_IMAGE="${LOCAL_KEEPER_IMAGE:-kube-coder-keeper:local}"
LOCAL_CNI="${LOCAL_CNI:-}"
LOCAL_CPUS="${LOCAL_CPUS:-4}"
LOCAL_MEMORY="${LOCAL_MEMORY:-6g}"
LOCAL_APPLE_POD_CIDR="${LOCAL_APPLE_POD_CIDR:-10.244.0.0/16}"
LOCAL_APPLE_CACHE="${LOCAL_APPLE_CACHE:-${TMPDIR:-/tmp}/kube-coder-local-apple}"

# Pinned add-on manifests. kind clusters have no `minikube addons`, so these
# are the upstream equivalents. ingress-nginx's `kind` provider manifest
# tolerates the control-plane taint and needs no node label as of v1.15.
INGRESS_NGINX_VERSION="controller-v1.15.1"
INGRESS_NGINX_URL="https://raw.githubusercontent.com/kubernetes/ingress-nginx/${INGRESS_NGINX_VERSION}/deploy/static/provider/kind/deploy.yaml"
METRICS_SERVER_VERSION="v0.9.1"
METRICS_SERVER_URL="https://github.com/kubernetes-sigs/metrics-server/releases/download/${METRICS_SERVER_VERSION}/components.yaml"
CALICO_VERSION="v3.33.1"
CALICO_URL="https://raw.githubusercontent.com/projectcalico/calico/${CALICO_VERSION}/manifests/calico.yaml"

KUBECTL=(kubectl --context "$LOCAL_PROFILE")
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

die() { echo "ERROR: $*" >&2; exit 1; }

require_container() {
  command -v container >/dev/null 2>&1 || die "Apple 'container' not found. It needs macOS 26 on Apple silicon.
       Install the signed .pkg from https://github.com/apple/container/releases, then run 'container system start'."
  # Every `container` subcommand needs the system service; fail with the fix
  # rather than a socket error from deep inside `cluster create`.
  container system status >/dev/null 2>&1 || die "the container system service is not running. Run: container system start"
}

cluster_exists() {
  container cluster list -q 2>/dev/null | grep -qx "$LOCAL_PROFILE"
}

# LOCAL_CNI=calico -> a pinned calico.yaml with its IP pool moved off the
# manifest default (192.168.0.0/16), which overlaps the 192.168.64.0/24 subnet
# `container` gives its VMs. Echoes the manifest path for --cni.
calico_manifest() {
  local raw="$LOCAL_APPLE_CACHE/calico-${CALICO_VERSION}.yaml"
  local out="$LOCAL_APPLE_CACHE/calico-${CALICO_VERSION}-pool.yaml"
  mkdir -p "$LOCAL_APPLE_CACHE"
  [ -s "$raw" ] || curl -fsSL -o "$raw" "$CALICO_URL" || die "could not download $CALICO_URL"
  # The manifest ships the pool env var commented out; enable it with our CIDR.
  sed -e 's|^\( *\)# - name: CALICO_IPV4POOL_CIDR|\1- name: CALICO_IPV4POOL_CIDR|' \
      -e 's|^\( *\)#   value: "192.168.0.0/16"|\1  value: "'"$LOCAL_APPLE_POD_CIDR"'"|' \
      "$raw" > "$out"
  grep -q "value: \"$LOCAL_APPLE_POD_CIDR\"" "$out" \
    || die "could not set CALICO_IPV4POOL_CIDR in $raw (manifest layout changed?)"
  echo "$out"
}

cni_args() {
  case "$LOCAL_CNI" in
    "") ;;
    calico) echo "--cni"; calico_manifest ;;
    *) [ -f "$LOCAL_CNI" ] || die "LOCAL_CNI must be empty, 'calico', or a path to a CNI manifest (got '$LOCAL_CNI')"
       echo "--cni"; echo "$LOCAL_CNI" ;;
  esac
}

cmd_up() {
  require_container
  if cluster_exists; then
    echo "Cluster '$LOCAL_PROFILE' already exists; reusing it."
    if ! "${KUBECTL[@]}" get nodes >/dev/null 2>&1; then
      die "cluster '$LOCAL_PROFILE' exists but its API server does not answer (stopped after 'container system stop' or a reboot?).
       Apple's documented recovery is delete + re-create, which DESTROYS the workspace PVC.
       Back up first (docs/BACKUP_RESTORE.md), then: make local-down LOCAL_DRIVER=apple DELETE=1 && make local LOCAL_DRIVER=apple"
    fi
  else
    # A plain assignment (not `local x=$(..)`, not `< <(..)`) so a failed
    # Calico download aborts here instead of creating a cluster without it.
    local cni args=() line
    cni="$(cni_args)"
    while IFS= read -r line; do [ -n "$line" ] && args+=("$line"); done <<< "$cni"
    # --shared-image-store: pods resolve `kube-coder:local` from the Mac's
    # local image store, so `container build` output needs no registry.
    container cluster create --name "$LOCAL_PROFILE" \
      --cpus "$LOCAL_CPUS" --memory "$LOCAL_MEMORY" --shared-image-store ${args[@]+"${args[@]}"}
  fi

  # `container cluster create` merges a context named after the cluster. The
  # Makefile's LOCAL_KUBECTL/LOCAL_HELM bind to that name, so check it rather
  # than let a later helm call land on some other context.
  kubectl config get-contexts -o name | grep -qx "$LOCAL_PROFILE" \
    || die "no kubeconfig context named '$LOCAL_PROFILE' after cluster create. Try: container cluster write-config --name $LOCAL_PROFILE"

  echo "Installing ingress-nginx ($INGRESS_NGINX_VERSION, kind provider)..."
  "${KUBECTL[@]}" apply -f "$INGRESS_NGINX_URL"

  echo "Installing metrics-server ($METRICS_SERVER_VERSION) for 'kubectl top' (#728)..."
  "${KUBECTL[@]}" apply -f "$METRICS_SERVER_URL"
  # kind kubelets serve self-signed certs. `apply` above resets args to the
  # manifest's, so appending here stays idempotent across re-runs.
  "${KUBECTL[@]}" -n kube-system patch deployment metrics-server --type=json \
    -p '[{"op":"add","path":"/spec/template/spec/containers/0/args/-","value":"--kubelet-insecure-tls"}]'

  echo "Waiting for the ingress controller to be ready..."
  "${KUBECTL[@]}" -n ingress-nginx rollout status deployment/ingress-nginx-controller --timeout=180s

  if [ -z "$LOCAL_CNI" ]; then
    echo ""
    echo "NOTE: this cluster uses the bundled kindnet CNI, which IGNORES NetworkPolicy."
    echo "      Any NetworkPolicy assertion here passes without being enforced."
    echo "      For the real thing: make local-down LOCAL_DRIVER=apple DELETE=1 && make local-up LOCAL_DRIVER=apple LOCAL_CNI=calico"
  fi
}

cmd_build() {
  require_container
  echo "Building $LOCAL_IMAGE (native arm64) into the local image store..."
  # Goes straight into the store the cluster shares (--shared-image-store), so
  # there is no separate load step. local-deploy's pull policy override makes
  # the node re-read the rebuilt tag.
  (cd "$REPO_ROOT" && container build -t "$LOCAL_IMAGE" -f devlaptop/Dockerfile .)
}

cmd_keeper_build() {
  require_container
  echo "Building $LOCAL_KEEPER_IMAGE into the local image store..."
  (cd "$REPO_ROOT" && container build -t "$LOCAL_KEEPER_IMAGE" -f keeper/Dockerfile .)
  echo ""
  echo "Deploy it with:"
  echo "  make local-deploy LOCAL_DRIVER=apple KEEPER=1"
}

cmd_down_cluster() {
  require_container
  echo "Deleting container cluster $LOCAL_PROFILE (this also deletes the workspace PVC)..."
  container cluster delete --name "$LOCAL_PROFILE"
}

case "${1:-}" in
  up) cmd_up ;;
  build) cmd_build ;;
  keeper-build) cmd_keeper_build ;;
  down-cluster) cmd_down_cluster ;;
  *) echo "usage: $0 {up|build|keeper-build|down-cluster}" >&2; exit 2 ;;
esac
