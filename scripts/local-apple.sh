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
#   LOCAL_IMAGE_TARGET  devlaptop/Dockerfile target: full | core (#1038)  (default full)
#   LOCAL_CNI       empty (bundled kindnet, IGNORES NetworkPolicy), `calico`,
#                   or a path to a plain CNI manifest
#   LOCAL_CPUS / LOCAL_MEMORY   node size                     (default 4 / 6g)
#   LOCAL_BUILD_CPUS / LOCAL_BUILD_MEMORY   builder VM size   (default 4 / 6g)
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
LOCAL_IMAGE_TARGET="${LOCAL_IMAGE_TARGET:-full}"
LOCAL_CNI="${LOCAL_CNI:-}"
LOCAL_CPUS="${LOCAL_CPUS:-4}"
LOCAL_MEMORY="${LOCAL_MEMORY:-6g}"
# `container build` (re)starts its builder VM at the size it is given, and its
# own default is 2 CPUs / 2 GB, which is too small for the workspace image (and
# a mismatched size restarts the builder under a running build). Always pass one.
LOCAL_BUILD_CPUS="${LOCAL_BUILD_CPUS:-4}"
LOCAL_BUILD_MEMORY="${LOCAL_BUILD_MEMORY:-6g}"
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
# kind's node image ships a local-path StorageClass, but `container cluster`
# nodes come up with NO StorageClass at all, so the workspace PVC would stay
# Pending forever. Same provisioner kind uses, installed only when no default
# class exists.
LOCAL_PATH_VERSION="v0.0.31"
LOCAL_PATH_URL="https://raw.githubusercontent.com/rancher/local-path-provisioner/${LOCAL_PATH_VERSION}/deploy/local-path-storage.yaml"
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
    # The context name must be free: `cluster create` writes a context named
    # after the cluster, so a leftover one (e.g. a minikube profile of the same
    # name) would satisfy the check below without pointing at this cluster.
    if kubectl config get-contexts -o name 2>/dev/null | grep -qx "$LOCAL_PROFILE"; then
      die "a kubeconfig context named '$LOCAL_PROFILE' already exists but there is no container cluster of that name.
       It probably belongs to minikube or an old cluster. Pick another name (make ... LOCAL_PROFILE=<name>)
       or remove it: kubectl config delete-context $LOCAL_PROFILE"
    fi
    # `cluster create` also SWITCHES the current context to the new cluster.
    # Every target here names its context, but anything else run afterwards
    # (a remote deploy, a plain kubectl) would land on the local cluster, so
    # put the previous one back.
    local prev_ctx
    prev_ctx="$(kubectl config current-context 2>/dev/null || true)"
    # A plain assignment (not `local x=$(..)`, not `< <(..)`) so a failed
    # Calico download aborts here instead of creating a cluster without it.
    local cni args=() line
    cni="$(cni_args)"
    while IFS= read -r line; do [ -n "$line" ] && args+=("$line"); done <<< "$cni"
    # --shared-image-store: pods resolve `kube-coder:local` from the Mac's
    # local image store, so `container build` output needs no registry.
    container cluster create --name "$LOCAL_PROFILE" \
      --cpus "$LOCAL_CPUS" --memory "$LOCAL_MEMORY" --shared-image-store ${args[@]+"${args[@]}"}
    if [ -n "$prev_ctx" ] && [ "$prev_ctx" != "$LOCAL_PROFILE" ]; then
      kubectl config use-context "$prev_ctx" >/dev/null
      echo "Kept your current kubectl context ($prev_ctx); this cluster is context '$LOCAL_PROFILE'."
    fi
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
  # kind kubelets serve self-signed certs. Client-side `apply` leaves an arg
  # it never set in place, so only add the flag when it is missing; appending
  # unconditionally stacked one copy (and a restart) per re-run.
  if ! "${KUBECTL[@]}" -n kube-system get deployment metrics-server \
      -o jsonpath='{.spec.template.spec.containers[0].args}' | grep -q -- '--kubelet-insecure-tls'; then
    "${KUBECTL[@]}" -n kube-system patch deployment metrics-server --type=json \
      -p '[{"op":"add","path":"/spec/template/spec/containers/0/args/-","value":"--kubelet-insecure-tls"}]'
  fi

  if "${KUBECTL[@]}" get storageclass \
      -o jsonpath='{range .items[*]}{.metadata.annotations.storageclass\.kubernetes\.io/is-default-class}{"\n"}{end}' \
      | grep -qx true; then
    echo "A default StorageClass exists; leaving storage alone."
  else
    echo "No default StorageClass: installing local-path-provisioner ($LOCAL_PATH_VERSION) as the default..."
    "${KUBECTL[@]}" apply -f "$LOCAL_PATH_URL"
    "${KUBECTL[@]}" patch storageclass local-path \
      -p '{"metadata":{"annotations":{"storageclass.kubernetes.io/is-default-class":"true"}}}'
    "${KUBECTL[@]}" -n local-path-storage rollout status deployment/local-path-provisioner --timeout=120s
  fi

  echo "Waiting for the ingress controller to be ready..."
  "${KUBECTL[@]}" -n ingress-nginx rollout status deployment/ingress-nginx-controller --timeout=180s

  if [ -z "$LOCAL_CNI" ]; then
    echo ""
    echo "NOTE: this cluster uses the bundled kindnet CNI, which IGNORES NetworkPolicy."
    echo "      Any NetworkPolicy assertion here passes without being enforced."
    echo "      For the real thing: make local-down LOCAL_DRIVER=apple DELETE=1 && make local-up LOCAL_DRIVER=apple LOCAL_CNI=calico"
  fi
}

# container_build <dockerfile> <tag> [target]
# `container build` sends the Dockerfile inside one HTTP/2 header frame, so
# anything over ~13.8-16 KB fails ("Stream unexpectedly closed";
# apple/container#735). devlaptop/Dockerfile is ~43 KB. apple_dockerfile_split.py
# drops comments and builds the target's FROM chain (core-base -> full-base ->
# runtime -> full) as chained builds under the cap, each FROM the previous
# one's tag in the local store. Each build goes
# straight into the store the cluster shares (--shared-image-store), so there is
# no separate load step.
container_build() {
  local dockerfile="$1" tag="$2" target="${3:-}" outdir plan line part_tag part_file n=0 total
  command -v python3 >/dev/null 2>&1 || die "python3 is required to prepare the Dockerfile for 'container build' (xcode-select --install)"
  outdir="$LOCAL_APPLE_CACHE/dockerfiles/$(echo "$tag" | tr '/:' '__')"
  rm -rf "$outdir"
  plan="$(python3 "$REPO_ROOT/scripts/apple_dockerfile_split.py" -f "$REPO_ROOT/$dockerfile" \
    -t "$tag" -o "$outdir" ${target:+--target "$target"})" || die "could not prepare $dockerfile for container build"
  total="$(printf '%s\n' "$plan" | grep -c .)"
  while IFS=' ' read -r part_tag part_file; do
    [ -n "$part_tag" ] || continue
    n=$((n + 1))
    echo "==> [$n/$total] container build -t $part_tag ($(wc -c < "$part_file" | tr -d ' ') bytes of Dockerfile)"
    (cd "$REPO_ROOT" && container build --cpus "$LOCAL_BUILD_CPUS" --memory "$LOCAL_BUILD_MEMORY" \
      -t "$part_tag" -f "$part_file" .) || die "container build failed for $part_tag (Dockerfile: $part_file)"
  done <<< "$plan"
}

# A full build peaks around 50 GB under ~/Library/Application Support/
# com.apple.container: ~19 GB of builder cache, the node's disk (~7 GB once it
# has pulled the image) and the image layers. When the Mac's disk fills, the
# node's ext4 goes read-only mid-run and etcd stalls, which looks like a dead
# API server rather than a full disk. Warn up front.
LOCAL_APPLE_MIN_FREE_GB="${LOCAL_APPLE_MIN_FREE_GB:-50}"
check_disk() {
  local free_gb
  free_gb="$(df -Pk "$HOME" 2>/dev/null | awk 'NR==2 {print int($4/1048576)}')"
  [ -n "$free_gb" ] || return 0
  if [ "$free_gb" -lt "$LOCAL_APPLE_MIN_FREE_GB" ]; then
    echo "WARNING: only ${free_gb} GB free on this Mac; a full build needs about ${LOCAL_APPLE_MIN_FREE_GB} GB." >&2
    echo "         If the disk fills, the cluster node's filesystem goes read-only and its API server stops answering." >&2
    echo "         Free space, or after building reclaim the builder cache with: container builder delete" >&2
  fi
}

cmd_build() {
  require_container
  check_disk
  echo "Building $LOCAL_IMAGE ($LOCAL_IMAGE_TARGET target, native arm64) into the local image store..."
  # local-deploy's pull policy override makes the node re-read the rebuilt tag.
  container_build devlaptop/Dockerfile "$LOCAL_IMAGE" "$LOCAL_IMAGE_TARGET"
}

cmd_keeper_build() {
  require_container
  echo "Building $LOCAL_KEEPER_IMAGE into the local image store..."
  container_build keeper/Dockerfile "$LOCAL_KEEPER_IMAGE"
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
