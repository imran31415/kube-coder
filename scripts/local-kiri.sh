#!/usr/bin/env bash
# Opt-in Kiri (libracoder/kiri) backend for `make local` (#1049).
#
#   make local LOCAL_DRIVER=kiri
#
# Runs kube-coder's Helm chart on Kiri's single-node Kubernetes (`kiri k8s start`,
# k3s inside a Kiri container) across macOS, Linux, and Windows/WSL 2 without
# Docker Desktop or minikube.
#
# Subcommands (all read their settings from env; the Makefile passes them):
#   up             start `kiri k8s` + install pinned ingress-nginx & metrics-server
#   build          build the workspace image with `docker --context kiri` and
#                  stream it into k3s's embedded containerd (`ctr images import`)
#   keeper-build   same for the keeper image (#728)
#   down-cluster   stop and delete the `kiri k8s` cluster (DESTROYS PVCs)
#
# Env:
#   LOCAL_PROFILE       kubectl context name              (default kiri)
#   LOCAL_KIRI_CONTEXT  docker context name               (default kiri)
#   LOCAL_KIRI_NODE     k3s container name in Kiri        (default kiri-k8s)
#   LOCAL_IMAGE         workspace image tag               (default kube-coder:local)
#   LOCAL_KEEPER_IMAGE  keeper image tag                  (default kube-coder-keeper:local)
#   LOCAL_IMAGE_TARGET  devlaptop/Dockerfile target       (default full; or core)
#
# Safety:
#   - Every kubectl call names --context "$LOCAL_PROFILE" explicitly.
#   - Never use `kiri share` to expose kube-coder workspaces; keep kube-coder's
#     own auth + ingress/gateway boundary.
#
# Keep this bash-3.2 compatible (runs on macOS's /bin/bash as well as Linux).
set -euo pipefail

LOCAL_PROFILE="${LOCAL_PROFILE:-kiri}"
LOCAL_KIRI_CONTEXT="${LOCAL_KIRI_CONTEXT:-kiri}"
LOCAL_KIRI_NODE="${LOCAL_KIRI_NODE:-kiri-k8s}"
LOCAL_IMAGE="${LOCAL_IMAGE:-kube-coder:local}"
LOCAL_KEEPER_IMAGE="${LOCAL_KEEPER_IMAGE:-kube-coder-keeper:local}"
LOCAL_IMAGE_TARGET="${LOCAL_IMAGE_TARGET:-full}"

# Pinned add-on manifests (same versions as scripts/local-apple.sh).
# Kiri launches k3s with `--disable traefik`, and k3s ships kube-router
# (NetworkPolicy enforced out of the box), local-path StorageClass, ServiceLB and
# metrics-server.
#
# ingress-nginx uses the `cloud` manifest, NOT `kind` (#1049 smoke test): the
# kind manifest gives the controller pod hostPorts 80/443 AND a LoadBalancer
# Service, and k3s's ServiceLB answers that Service with svclb pods that take
# hostPorts 80/443 first, so the controller never schedules ("didn't have free
# ports"). The cloud manifest has no hostPorts; ServiceLB fronts it, and
# `make local-forward` port-forwards the Service as on every other driver.
INGRESS_NGINX_VERSION="controller-v1.15.1"
INGRESS_NGINX_URL="https://raw.githubusercontent.com/kubernetes/ingress-nginx/${INGRESS_NGINX_VERSION}/deploy/static/provider/cloud/deploy.yaml"
METRICS_SERVER_VERSION="v0.9.1"
METRICS_SERVER_URL="https://github.com/kubernetes-sigs/metrics-server/releases/download/${METRICS_SERVER_VERSION}/components.yaml"

KUBECTL=(kubectl --context "$LOCAL_PROFILE")
DOCKER=(docker --context "$LOCAL_KIRI_CONTEXT")
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

die() { echo "ERROR: $*" >&2; exit 1; }

require_kiri() {
  command -v kiri >/dev/null 2>&1 || die "kiri CLI not found. Install Kiri >= v0.3.1 from https://github.com/libracoder/kiri"
  command -v docker >/dev/null 2>&1 || die "docker CLI not found (needed for 'docker --context $LOCAL_KIRI_CONTEXT')"
  command -v kubectl >/dev/null 2>&1 || die "kubectl not found"
}

kiri_import_image() {
  local tag="$1"
  echo "Importing $tag into $LOCAL_KIRI_NODE (k3s containerd)..."
  "${DOCKER[@]}" save "$tag" \
    | "${DOCKER[@]}" exec -i "$LOCAL_KIRI_NODE" ctr -n k8s.io images import -
}

cmd_up() {
  require_kiri
  local prev_ctx
  prev_ctx="$(kubectl config current-context 2>/dev/null || true)"

  echo "Starting Kiri single-node Kubernetes (k3s)..."
  kiri k8s start

  if [ -n "$prev_ctx" ] && [ "$prev_ctx" != "$LOCAL_PROFILE" ]; then
    kubectl config use-context "$prev_ctx" >/dev/null
    echo "Kept your current kubectl context ($prev_ctx); this cluster is context '$LOCAL_PROFILE'."
  fi

  kubectl config get-contexts -o name | grep -qx "$LOCAL_PROFILE" \
    || die "no kubeconfig context named '$LOCAL_PROFILE' after 'kiri k8s start'."

  echo "Installing ingress-nginx ($INGRESS_NGINX_VERSION)..."
  "${KUBECTL[@]}" apply -f "$INGRESS_NGINX_URL"

  # k3s bundles metrics-server (a k3s addon that already runs with
  # --kubelet-insecure-tls). Applying the upstream manifest over it fights the
  # addon controller, so only install it when the cluster has none.
  if "${KUBECTL[@]}" -n kube-system get deployment metrics-server >/dev/null 2>&1; then
    echo "metrics-server: using the one k3s ships ('kubectl top' works, #728)."
  else
    echo "Installing metrics-server ($METRICS_SERVER_VERSION) for 'kubectl top' (#728)..."
    "${KUBECTL[@]}" apply -f "$METRICS_SERVER_URL"
    if ! "${KUBECTL[@]}" -n kube-system get deployment metrics-server \
        -o jsonpath='{.spec.template.spec.containers[0].args}' | grep -q -- '--kubelet-insecure-tls'; then
      "${KUBECTL[@]}" -n kube-system patch deployment metrics-server --type=json \
        -p '[{"op":"add","path":"/spec/template/spec/containers/0/args/-","value":"--kubelet-insecure-tls"}]'
    fi
  fi

  echo "Waiting for ingress-nginx controller to be ready..."
  "${KUBECTL[@]}" -n ingress-nginx rollout status deployment/ingress-nginx-controller --timeout=180s
}

cmd_build() {
  require_kiri
  echo "Building $LOCAL_IMAGE ($LOCAL_IMAGE_TARGET target) via docker --context $LOCAL_KIRI_CONTEXT..."
  local target_args=()
  if [ "$LOCAL_IMAGE_TARGET" != "full" ]; then
    target_args=(--target "$LOCAL_IMAGE_TARGET")
  fi
  (cd "$REPO_ROOT" && "${DOCKER[@]}" build ${target_args[@]+"${target_args[@]}"} \
    -t "$LOCAL_IMAGE" -f devlaptop/Dockerfile .)
  kiri_import_image "$LOCAL_IMAGE"
}

cmd_keeper_build() {
  require_kiri
  echo "Building $LOCAL_KEEPER_IMAGE via docker --context $LOCAL_KIRI_CONTEXT..."
  (cd "$REPO_ROOT" && "${DOCKER[@]}" build -t "$LOCAL_KEEPER_IMAGE" -f keeper/Dockerfile .)
  kiri_import_image "$LOCAL_KEEPER_IMAGE"
  echo ""
  echo "Deploy it with:"
  echo "  make local-deploy LOCAL_DRIVER=kiri KEEPER=1"
}

cmd_down_cluster() {
  require_kiri
  echo "Deleting Kiri Kubernetes cluster (this also deletes the workspace PVC)..."
  kiri k8s delete
}

case "${1:-}" in
  up) cmd_up ;;
  build) cmd_build ;;
  keeper-build) cmd_keeper_build ;;
  down-cluster) cmd_down_cluster ;;
  *) echo "usage: $0 {up|build|keeper-build|down-cluster}" >&2; exit 2 ;;
esac
