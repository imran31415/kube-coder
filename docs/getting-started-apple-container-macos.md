# Running kube-coder locally on Apple's `container` (no Docker Desktop)

`make local LOCAL_DRIVER=apple` runs the same local workspace as the
[minikube guide](getting-started-minikube-macos.md). The difference is the
cluster underneath: Apple's [`container`](https://github.com/apple/container)
(`container cluster`, a kind-style Kubernetes node in a lightweight VM)
replaces Docker Desktop + minikube. The chart, `deployments/local/values.yaml`
and the `local-secret` / `local-deploy` / `local-forward` / `local-info`
targets are the same for both drivers. (#879)

> **Status: experimental.** Smoke-tested end to end on macOS 26.2, Apple
> silicon (16 GB), `container` 1.7.1 in December 2026 (see the
> [smoke checklist](#smoke-checklist)). `cluster` is still marked experimental
> upstream. minikube remains the default and the supported path, and it is the
> only path for Intel Macs and Linux. Please report what you find on #879.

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
- About 4 CPUs and 6 GB of RAM free for the cluster node, plus 6 GB for the
  image builder while it builds (see [Troubleshooting](#troubleshooting)).
- **About 50 GB of free disk.** A full build peaks around there under
  `~/Library/Application Support/com.apple.container`: ~19 GB of builder cache,
  ~7 GB for the node's disk once it has pulled the image, plus the image layers.
  `local-build` warns below 50 GB. When the Mac's disk fills, the node's
  filesystem goes read-only and its API server stops answering, which looks
  like a dead cluster rather than a full disk. After building you can reclaim
  the cache with `container builder delete` (the next build is then cold,
  ~13 minutes).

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
| `local-up` | `minikube start -p kube-coder --driver=docker --cpus=4 --memory=6g` | `container cluster create --name kube-coder-apple --cpus 4 --memory 6g --shared-image-store`, then puts your previous current kubectl context back (`cluster create` switches it) |
| ingress | `minikube addons enable ingress` | upstream ingress-nginx `controller-v1.15.1` **kind** manifest |
| metrics | `minikube addons enable metrics-server` | metrics-server `v0.9.1` + `--kubelet-insecure-tls` (needed on kind kubelets) |
| storage | minikube's `standard` hostpath class | `container cluster` nodes come up with **no** StorageClass, so `local-up` installs rancher `local-path-provisioner` `v0.0.31` (what kind uses) as the default, only if no default class exists |
| `LOCAL_CNI=calico` | `--cni=calico` | Calico `v3.33.1` manifest passed to `--cni`, with its IP pool set to `10.244.0.0/16` (the manifest's `192.168.0.0/16` default overlaps the `192.168.64.0/24` subnet `container` uses for its VMs). Override with `LOCAL_APPLE_POD_CIDR`. |
| `local-build` | `minikube image build` inside the node | `container build --cpus 4 --memory 6g` (native arm64) into the Mac's image store, which the node reads through `--shared-image-store`. No registry and no load step. Honours `LOCAL_IMAGE_TARGET` (`full`, the default, or `core`; #1038). `container build` sends the Dockerfile in a single HTTP/2 header frame and fails on anything over ~14–16 KB ([apple/container#735](https://github.com/apple/container/issues/735)); `devlaptop/Dockerfile` is ~48 KB. `scripts/apple_dockerfile_split.py` drops comments and builds the target's `FROM` chain (`core-base` → `full-base` → `runtime` → `full`) as chained builds (`kube-coder-part1:local` … `kube-coder:local`), each under 12 KB and each `FROM` the previous part in the local store. |
| `local-deploy` | values file's `IfNotPresent` (keeper: `Never`) | adds `--set image.pullPolicy=Always` (keeper: `Always`). With `IfNotPresent`, a node keeps the copy of `kube-coder:local` it already has, so a rebuilt image would be silently ignored. `Always` makes it re-read the local store; it does not go to a registry for a tag the local store has. |
| context | `kube-coder` | `kube-coder-apple`: its own default, so it never collides with a minikube `kube-coder` context on the same Mac. `container cluster` names the context after the cluster; `local-up` refuses to create a cluster when a context of that name already exists, and checks the context afterwards. Override with `LOCAL_PROFILE=<name>` on every `local-*` target. |
| `local-down DELETE=1` | `minikube delete -p kube-coder` | `container cluster delete --name kube-coder-apple` |

As with minikube, every `kubectl` and `helm` call names `--context
kube-coder-apple` explicitly, so nothing here touches whatever context is
current, and `local-up` leaves your current context as it found it.

## ⚠️ Your workspace data does not survive a stopped cluster

Apple's documented recovery for a cluster whose node has stopped (after
`container system stop`, a reboot, or a crash) is **delete and re-create**.
That deletes the workspace's PVC, which is your whole `/home/dev`.

`make local-up LOCAL_DRIVER=apple` will **not** do this for you. If the
cluster exists but its API server does not answer, it stops with an error
rather than re-creating it. Before you delete it, back up the home volume
while it is still reachable. A node that has already stopped cannot be
started again (there is no `container cluster start`), so back up while it is
running, for example before a reboot or `container system stop`. To back up:

```bash
kubectl --context kube-coder-apple -n ws-local exec deploy/ws-local -c ide -- \
  tar czf - -C /home/dev . > kube-coder-local-home.tgz
```

[BACKUP_RESTORE.md](BACKUP_RESTORE.md) has the full backup and restore tooling
(`make backup-user` / `restore-user`). Point it at the local cluster with
`kubectl config use-context kube-coder-apple` and use `USER=local`. This path has not
been tried against a `container` cluster yet.

Then:

```bash
make local-down LOCAL_DRIVER=apple DELETE=1
make local LOCAL_DRIVER=apple
```

## Smoke checklist

Run on macOS 26.2 / Apple silicon / `container` 1.7.1 (December 2026). Ticked
items passed; please re-check on your machine and report on #879.

- [x] `make local LOCAL_DRIVER=apple` completes from a clean cluster: about
      13.5 minutes cold, almost all of it the image build (two chained
      `container build` parts).
- [x] `kubectl --context kube-coder-apple get storageclass` shows a default class
      (`local-path`, installed by `local-up`), and the `ws-local` PVC binds with
      no values change.
- [x] Through `make local-forward LOCAL_DRIVER=apple`: the dashboard, the API,
      `/oauth/` and code-server (`/code/`) answer 200 with basic auth, 401
      without. Not yet tried by hand: the terminal, a Claude Build, Memory and
      Files.
- [x] `pullPolicy: Always` is needed and safe: after a rebuild an
      `IfNotPresent` pod kept the old image, an `Always` pod got the new one,
      and the node pulled it from the local store (~0.4 s) without contacting a
      registry.
- [x] After a rebuild (new app code in the second build part), `make
      local-deploy LOCAL_DRIVER=apple` runs the new image: a marker file added
      to `charts/workspace/` was present in the new pod.
- [x] Data in `/home/dev` survives
      `kubectl --context kube-coder-apple -n ws-local rollout restart deploy/ws-local`.
- [x] `make keeper-build-local local-deploy LOCAL_DRIVER=apple KEEPER=1` works,
      and `kubectl --context kube-coder-apple top pod -n ws-local` reports numbers.
- [ ] (`LOCAL_CNI=calico`) the nodes go `Ready`, the pod CIDR
      `kubectl --context kube-coder-apple get nodes -o jsonpath='{.items[*].spec.podCIDR}'`
      is consistent with `LOCAL_APPLE_POD_CIDR`, and a NetworkPolicy is
      actually enforced.
- [x] After `container system stop` and `container system start` the cluster
      stays `stopped`, and `make local-up LOCAL_DRIVER=apple` fails with the
      "API server does not answer" error instead of re-creating it. **A stopped
      node cannot be restarted**: `container cluster` has no `start`, and the
      node is not a container `container start` can find. So a reboot or
      `container system stop` means delete + re-create and losing
      `/home/dev`: back up first (see the warning above).
- [ ] With `LOCAL_CNI=calico`, not yet tried (see below).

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
| `local-build` is killed or very slow | `container build` sizes its builder VM per build (its own default is 2 CPUs / 2 GB). `local-build` passes 4 CPUs / 6 GB; raise it with `LOCAL_BUILD_CPUS=6 LOCAL_BUILD_MEMORY=8g`. Starting the builder by hand with `container builder start` does not stick: the next build restarts it at the size it was given. |
| `Stream unexpectedly closed` or `Dockerfile size ... exceeds the maximum allowed size of 16384 bytes` | A Dockerfile over Apple's header cap reached `container build` directly ([apple/container#735](https://github.com/apple/container/issues/735)). `local-build` splits it for you; if you build by hand, run `scripts/apple_dockerfile_split.py` first. |
| `a kubeconfig context named 'kube-coder-apple' already exists but there is no container cluster of that name` | A leftover context from a deleted cluster or another tool. Remove it (`kubectl config delete-context kube-coder-apple`) or pick another `LOCAL_PROFILE`. |
| `cluster 'kube-coder-apple' exists but its API server does not answer` | See [the data warning](#️-your-workspace-data-does-not-survive-a-stopped-cluster): back up, then `make local-down LOCAL_DRIVER=apple DELETE=1`. |
| `no kubeconfig context named 'kube-coder-apple'` | `container cluster write-config --name kube-coder-apple`, then re-run `make local-up LOCAL_DRIVER=apple`. |
| Pods still run the old image after a rebuild | Check that `local-deploy` got `LOCAL_DRIVER=apple`. Without it, the pull policy stays `IfNotPresent`. |
