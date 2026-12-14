# Running kube-coder locally on Apple's `container` (no Docker Desktop)

`make local LOCAL_DRIVER=apple` runs the same local workspace as the
[minikube guide](getting-started-minikube-macos.md). The difference is the
cluster underneath: Apple's [`container`](https://github.com/apple/container)
(`container cluster`, a kind-style Kubernetes node in a lightweight VM)
replaces Docker Desktop + minikube. The chart, `deployments/local/values.yaml`
and the `local-secret` / `local-deploy` / `local-forward` / `local-info`
targets are the same for both drivers. (#879)

> **Status: experimental, not yet smoke-tested on a Mac.** The backend
> (`scripts/local-apple.sh`) follows Apple's `container` 1.7.1 docs and is
> covered by offline tests (`scripts/local_apple_test.sh`). Nobody has run it
> end to end on Apple silicon yet. If you are the first, please work through
> the [smoke checklist](#smoke-checklist) and report what you find on #879.
> minikube remains the default and the supported path, and it is the only
> path for Intel Macs and Linux.

## Requirements

- **macOS 26 or later on Apple silicon.** `container` does not support older
  macOS versions or Intel Macs.
- **`container` 1.7.1 or later.** `cluster` is marked experimental upstream.
  Install the signed `.pkg` from
  <https://github.com/apple/container/releases> (it installs to `/usr/local`),
  then start its service once:

  ```bash
  container system start
  ```

- **kubectl and helm**: `brew install kubectl helm`.
- About 4 CPUs and 6 GB of RAM free for the cluster node, plus memory for the
  image builder (see [Troubleshooting](#troubleshooting)).

No Docker Desktop and no minikube.

## Quick start

```bash
git clone https://github.com/imran31415/kube-coder.git && cd kube-coder
make local LOCAL_DRIVER=apple
```

Then follow the access steps it prints. They are the same as with minikube:

```bash
echo '127.0.0.1  kube-coder.local' | sudo tee -a /etc/hosts   # one time
make local-forward LOCAL_DRIVER=apple                          # keep running
open http://kube-coder.local:8080/                             # admin / admin
```

**Pass `LOCAL_DRIVER=apple` to every `local-*` target of this cluster**, or
export it once with `export LOCAL_DRIVER=apple`. Without it, `local-up`,
`local-build`, `keeper-build-local` and `local-down` take the minikube path.

## What the apple driver does differently

| Step | minikube (default) | `LOCAL_DRIVER=apple` |
|---|---|---|
| `local-up` | `minikube start -p kube-coder --driver=docker --cpus=4 --memory=6g` | `container cluster create --name kube-coder --cpus 4 --memory 6g --shared-image-store` |
| ingress | `minikube addons enable ingress` | upstream ingress-nginx `controller-v1.15.1` **kind** manifest |
| metrics | `minikube addons enable metrics-server` | metrics-server `v0.9.1` + `--kubelet-insecure-tls` (needed on kind kubelets) |
| `LOCAL_CNI=calico` | `--cni=calico` | Calico `v3.33.1` manifest passed to `--cni`, with its IP pool set to `10.244.0.0/16` (the manifest's `192.168.0.0/16` default overlaps the `192.168.64.0/24` subnet `container` uses for its VMs). Override with `LOCAL_APPLE_POD_CIDR`. |
| `local-build` | `minikube image build` inside the node | `container build -t kube-coder:local -f devlaptop/Dockerfile .` (native arm64) into the Mac's image store, which the node reads through `--shared-image-store`. No registry and no load step. |
| `local-deploy` | values file's `IfNotPresent` (keeper: `Never`) | adds `--set image.pullPolicy=Always` (keeper: `Always`). With `IfNotPresent`, a node keeps the copy of `kube-coder:local` it already has, so a rebuilt image would be silently ignored. `Always` makes it re-read the local store; it does not go to a registry for a tag the local store has. |
| context | `kube-coder` | `kube-coder` (`container cluster` names the context after the cluster; `local-up` checks this before running any `kubectl`) |
| `local-down DELETE=1` | `minikube delete -p kube-coder` | `container cluster delete --name kube-coder` |

As with minikube, every `kubectl` and `helm` call names `--context kube-coder`
explicitly, so nothing here touches whatever context is current.

## ⚠️ Your workspace data does not survive a stopped cluster

Apple's documented recovery for a cluster whose node has stopped (after
`container system stop`, a reboot, or a crash) is **delete and re-create**.
That deletes the workspace's PVC, which is your whole `/home/dev`.

`make local-up LOCAL_DRIVER=apple` will **not** do this for you. If the
cluster exists but its API server does not answer, it stops with an error
rather than re-creating it. Before you delete it, back up the home volume
while it is still reachable. If the node is already down, start it again
first; whether a stopped node can be restarted at all is one of the open
questions below. To back up:

```bash
kubectl --context kube-coder -n ws-local exec deploy/ws-local -c ide -- \
  tar czf - -C /home/dev . > kube-coder-local-home.tgz
```

[BACKUP_RESTORE.md](BACKUP_RESTORE.md) has the full backup and restore tooling
(`make backup-user` / `restore-user`). Point it at the local cluster with
`kubectl config use-context kube-coder` and use `USER=local`. This path has not
been tried against a `container` cluster yet.

Then:

```bash
make local-down LOCAL_DRIVER=apple DELETE=1
make local LOCAL_DRIVER=apple
```

## Smoke checklist

This is what #879 needs confirmed on real hardware. Note the macOS and
`container` versions you used.

- [ ] `make local LOCAL_DRIVER=apple` completes from a clean machine.
- [ ] `kubectl --context kube-coder get storageclass` shows a default class,
      and the `ws-local` PVC binds with no values change.
- [ ] Through `make local-forward LOCAL_DRIVER=apple`: the dashboard loads, and
      the terminal, code-server, a Claude Build, Memory and Files all work.
- [ ] Change something, run `make local-build local-deploy LOCAL_DRIVER=apple`,
      and confirm the new image is running. This checks the `Always` pull
      policy override.
- [ ] Data in `/home/dev` survives
      `kubectl --context kube-coder -n ws-local rollout restart deploy/ws-local`.
- [ ] `make keeper-build-local local-deploy LOCAL_DRIVER=apple KEEPER=1` works,
      and `kubectl --context kube-coder top pod -n ws-local` reports numbers.
- [ ] With `LOCAL_CNI=calico`, the nodes go `Ready`, the pod CIDR
      `kubectl --context kube-coder get nodes -o jsonpath='{.items[*].spec.podCIDR}'`
      is consistent with `LOCAL_APPLE_POD_CIDR`, and a NetworkPolicy is
      actually enforced.
- [ ] After `container system stop` and `container system start`: does
      `make local-up LOCAL_DRIVER=apple` find a healthy cluster, or does it hit
      the "API server does not answer" error?

Open questions this does not try to answer yet:

- **`build.mode=buildkit`** runs a privileged `dind` sidecar. It is unknown
  whether that works inside a kind node in an Apple VM. The local default is
  kaniko, which does not need it.
- **The Desktop/noVNC tab** still won't render on Apple silicon, because the
  bundled Firefox is x86_64. This is the same gap as minikube on Apple silicon.
- **No prebuilt arm64 image.** CI publishes `linux/amd64` only, so the first
  `local-build` builds the ~2–3 GB image locally.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `Apple 'container' not found` | Install the `.pkg` from the releases page. It needs macOS 26 and Apple silicon. |
| `container system service is not running` | `container system start` |
| `local-build` is killed or very slow | The builder VM defaults to 2 CPUs / 2 GB. Restart it larger: `container builder stop && container builder start --cpus 4 --memory 8g` |
| `cluster 'kube-coder' exists but its API server does not answer` | See [the data warning](#️-your-workspace-data-does-not-survive-a-stopped-cluster): back up, then `make local-down LOCAL_DRIVER=apple DELETE=1`. |
| `no kubeconfig context named 'kube-coder'` | `container cluster write-config --name kube-coder`, then re-run `make local-up LOCAL_DRIVER=apple`. |
| Pods still run the old image after a rebuild | Check that `local-deploy` got `LOCAL_DRIVER=apple`. Without it, the pull policy stays `IfNotPresent`. |
