# Try kube-coder in Docker

Run one workspace on your machine with `docker compose`. You don't need Kubernetes, minikube, Helm or a registry.

```bash
git clone https://github.com/imran31415/kube-coder && cd kube-coder
docker compose up          # or: make try   (detached, waits until healthy)
```

Open **http://127.0.0.1:6080**.

The first `up` builds the workspace image from `devlaptop/Dockerfile`, which takes several minutes once. After that the stack is healthy in about 10 seconds.

Needs Docker Engine 26+ or Docker Desktop 4.29+ (for volume `subpath` mounts). Give Docker at least 4 GB of memory.

> **Alternative lightweight runtime: Kiri (`>= v0.3.1`, opt-in, #1049).**
> [Kiri](https://github.com/libracoder/kiri) (Apache-2.0, macOS / Linux / Windows WSL 2) supports volume `subpath` from **v0.3.1**. Point Compose (or `make try`) at its Docker context:
> ```bash
> DOCKER_CONTEXT=kiri make try          # or: docker --context kiri compose up -d --build --wait
> DOCKER_CONTEXT=kiri make try-smoke    # end-to-end check
> ```
> For local Kubernetes without Docker Desktop or minikube, `make local LOCAL_DRIVER=kiri` runs the Helm chart on `kiri k8s start` (k3s). NetworkPolicy is enforced out of the box, and `local-path` PVCs survive `kiri k8s stop` / `start`.
>
> **Smoke-tested** 2026-12-19 on macOS 26.2 (Apple silicon), Kiri 0.3.3, with `KC_IMAGE_TARGET=core` / `LOCAL_IMAGE_TARGET=core`:
> - `make try-smoke` passes: healthy in about 107 s, terminal websocket, Task API, bound to 127.0.0.1 only, state survives a restart.
> - `make local LOCAL_DRIVER=kiri` deploys in about 2 min. Basic auth works through `make local-forward` (401 without credentials, 200 with).
> - NetworkPolicy is enforced: the workspace is reachable from `ingress-nginx` and blocked from `default`.
> - `/home/dev` survives `kiri k8s stop` / `start` (about 3 s each).
> - Kiri used about 9.5 GB of disk for both tests together.
>
> Not yet tested: the `full` image target, a Linux host, Windows/WSL 2, and the VM's 60 s idle sleep during long agent builds.
>
> **Notes:**
> - Installing Kiri adds a `kiri` Docker context but leaves your default context alone.
> - The Kiri app listens on the Mac's ports **80 and 443** (for its `*.kiri.localhost` names).
> - `kiri setup` adds a `PATH` line to your shell profiles; `kiri setup --uninstall` removes it.
>
> **Security note:** Do **not** use `kiri share` to expose a kube-coder workspace. It routes through an external tunnel and bypasses kube-coder's own authentication. Keep `KC_BIND_ADDR=127.0.0.1` (or deploy the Helm chart with OAuth2 + TLS for remote access).

## What you get

| | |
|---|---|
| Dashboard SPA | `http://127.0.0.1:6080/` — Chat, Builds, Memory, Settings, Software Factory |
| Terminal | the dashboard's terminal (ttyd + tmux), also at `/terminal/` |
| VS Code | `/vscode` (code-server) |
| Desktop | the VNC browser tab (Xvfb + noVNC) |
| MCP servers | memory, dashboard, agent orchestrator — seeded on boot as in a pod |
| Persistence | `/home/dev` lives on the `kube-coder_kc-home` volume: repos, memory DB, tasks, agent logins |

Chat and Builds need an agent login. Put a key in a `.env` file next to `docker-compose.yml` (it is git-ignored), or sign in from **Settings** in the dashboard:

```bash
# .env — every line is optional
ANTHROPIC_API_KEY=sk-ant-...
OPENAI_API_KEY=...
GEMINI_API_KEY=...
OPENROUTER_API_KEY=...
DEEPSEEK_API_KEY=...
GH_TOKEN=ghp_...
GIT_USER_NAME=Your Name
GIT_USER_EMAIL=you@example.com
```

Restart after editing it: `docker compose up -d`.

## Bring a local repo

```bash
WORKSPACE_REPO=../my-project docker compose up
```

The checkout is bind-mounted at `/home/dev/repo`. When `WORKSPACE_REPO` is unset, `/home/dev/repo` is an empty named volume instead. The workspace runs as uid 1000. On Linux, a repo owned by a different uid is read-only inside the workspace. Docker Desktop on macOS and Windows maps ownership for you.

## Settings

Set these in `.env` or in your shell:

| Variable | Default | |
|---|---|---|
| `KC_PORT` | `6080` | host port for the dashboard |
| `KC_IMAGE` | `kube-coder-workspace:try` | use a prebuilt image instead of building one |
| `KC_IMAGE_TARGET` | `runtime` | Dockerfile target to build |
| `KC_CODE_SERVER` / `KC_BROWSER` / `KC_T3` | `true` | turn off code-server, the VNC desktop or T3 Code |
| `KC_BIND_ADDR` | `127.0.0.1` | host address to publish on (see *Security*) |

## How it works

`docker-compose.yml` has three services:

- **`init`** runs once and exits. It does two jobs:
  - It prepares the home volume the way Kubernetes prepares a new PVC: empty, and owned by uid/gid 1000.
  - It runs `helm template` (in an `alpine/helm` container) on the workspace chart's ConfigMaps: `start.sh`, the terminal scripts, the browser index and `CLAUDE.md`. The rendered files go to a volume. Docker therefore boots exactly the script a pod boots, with no second copy to drift. `deployments/docker/render.sh` does the rendering, using `deployments/docker/values.yaml` as its values file.
- **`workspace`** is the workspace image. It runs the Deployment's own command (`bash -l /workspace-entrypoint/start.sh`) as the pod's user (uid 1000, so `HOME=/home/ubuntu`, as in a pod). The rendered files are mounted at the pod's ConfigMap paths. It publishes no ports.
- **`edge`** is nginx standing in for the ingress (`deployments/docker/nginx.conf`). It routes `/`, `/terminal`, `/vscode`, `/vnc-direct` and `/websockify` to the same ports the chart's ingress uses. It is the only published port.

Docker mode does not include these Kubernetes-only parts:

- the Docker-in-Docker sidecar, so `docker` inside the workspace has no daemon
- the GitHub App token daemon (use `GH_TOKEN` or `gh auth login` instead)
- SSH
- keeper sleep/wake
- the controller console

## Security

The dashboard has **no login** in this mode. It mirrors the chart's basic-auth mode with the auth layer removed: `server.py` trusts the edge in front of it. Anyone who can reach the port gets a shell in the workspace. For that reason:

- The edge is published on `127.0.0.1` only.
- If `KC_BIND_ADDR` is anything other than a loopback address, the edge refuses to start (`deployments/docker/bind-guard.sh`). You can override this with `KC_ALLOW_REMOTE=yes-i-understand-there-is-no-auth`, but only do that behind an authenticating proxy of your own.

For a shared or remote workspace, use the Helm chart (README, *Option B*), which adds OAuth2 and TLS.

## Everyday commands

```bash
make try            # build if needed, start detached, wait until healthy
make try-logs       # follow the workspace logs
make try-shell      # shell in the workspace, as the pod user
make try-down       # stop (keeps /home/dev)
make try-down DELETE=1   # stop and delete the /home/dev volume
make try-smoke      # end-to-end smoke test (own project + port 16080, tears itself down)
```

## Smoke test

`scripts/try-smoke.sh` is the end-to-end check that CI runs in the `docker-build` job against the image it just built:

1. Runs `docker compose up --wait`.
2. Checks through the edge that `/health` is healthy, `/` serves the SPA, and `/terminal/` serves ttyd and upgrades its websocket.
3. Checks that the Task API creates a tmux session.
4. Checks that the edge is published on `127.0.0.1` only.
5. Checks that a file in `/home/dev` survives `docker compose restart`.
6. Tears everything down.

`charts/workspace/tests/docker_try_test.py` holds the fast static checks: rendering, edge routes matching the ingress, the compose file matching the Deployment, and the bind guard.
