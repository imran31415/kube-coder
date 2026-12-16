# Workspace image targets: `core` and `full`

`devlaptop/Dockerfile` builds two images from one file (#1038):

| Target | What's in it | Build |
|--------|--------------|-------|
| **`full`** (alias `runtime`, the default) | Everything: the dashboard, ttyd/tmux, every agent CLI, the language SDKs, Docker CLI, kubectl, code-server, T3 Code, and Firefox with the Xvfb/noVNC desktop. | `make build`, `make push`, `make local`, `docker build` with no `--target` |
| **`core`** | Dashboard + backend, ttyd, tmux, git/gh, Python 3.12, Node 20, **Claude Code**, the MCP/memory deps (sqlite-vec, the embedding clients), ripwire, herdr, and small shell tools. | `make build-core`, `make local LOCAL_IMAGE_TARGET=core`, `docker build --target core` |

`full` is the Dockerfile's last stage, so every existing build, release, and
Helm chart keeps getting the full image without changing anything.

## What `core` leaves out

| Left out | Roughly | What happens on a core workspace |
|----------|---------|----------------------------------|
| OpenCode, Codex, DeepSeek Harness (+ its Node 24), Antigravity, Ante, LibreFang | ~2.8 GB | Not baked into `core`; install any of them on demand onto the workspace PVC via **Settings → Providers → Agent harnesses**, inline from the Build/Assistant picker, or `kc-harnesses install <id>` (#1039). |
| code-server (VS Code) | ~0.5 GB | start.sh skips it; the VS Code tab is hidden. |
| Firefox, Xvfb, x11vnc, websockify, fluxbox, GTK | ~0.4 GB | start.sh skips the desktop and the agent display `:98`; the Browser tab is hidden; `kc-gui` is not installed. |
| T3 Code | ~0.2 GB | start.sh skips it; the T3 tab is hidden. |
| JDK 17, Go, build-essential, pkg-config, mysql-client | ~0.8 GB | Not available in the terminal. `pip`/`npm` installs that need a C compiler fail. |
| Docker CLI + compose, kubectl | ~0.2 GB | `docker`/`kubectl` are not on PATH. Features that shell out to them don't work on core: scheduled tasks (`CronManager`) and page watches (`PageWatchManager`) create CronJobs with `kubectl`, and security scans need `docker`. Scans are off by default (`strix.enabled`); the app-preview container lookup already skips itself when `docker` is missing. |

The sizes above are approximate layer sizes from a local build; see *Measured* below.

## How the dashboard degrades

No Helm value has to change. `codeServer.enabled`, `browser.enabled` and
`t3.enabled` can stay `true` on a core image:

1. Before launching anything, start.sh checks `command -v` for `code-server`,
   `Xvfb`/`x11vnc`/`websockify` and `t3`. For each one that is missing it
   exports `CODE_SERVER_ENABLED=false`, `BROWSER_ENABLED=false` or
   `T3_ENABLED=false`, and logs one `[stage]` line saying so.
2. The boot launch and the 30-second watchdog restart of each service check
   that flag. A core pod neither logs `command not found` at boot nor retries
   a service it doesn't have.
3. server.py is started after the probe, so it inherits the flags. `/api/mode`
   reports `codeServerEnabled`, `browserEnabled` and `t3Enabled` as false, and
   the System Apps menu, command palette and mobile sheet hide those apps.
4. `/health` reports those services as `"disabled"` instead of `"down"`. The
   workspace counts as `healthy` while the terminal is up; on full it also
   needs the browser. The topbar health dot ignores disabled services.

A full image changes nothing: every binary is present, so the chart's values
decide as before.

## Running one

```bash
# Local minikube, lean image
make local LOCAL_IMAGE_TARGET=core

# Plain Docker
make build-core                      # -> $(REGISTRY):devlaptop-core-<version>
docker build --target core -f devlaptop/Dockerfile -t kube-coder:core .

# A deployed chart: point image.repository/tag at a core image
helm upgrade … --set image.repository=ghcr.io/imran31415/kube-coder/devlaptop-core \
               --set image.tag=<version>
```

Releases publish `ghcr.io/imran31415/kube-coder/devlaptop-core:<version>`
next to `devlaptop`. It goes through the same matrix as the other release
images, with keyless cosign signing, a BuildKit SBOM, and SLSA provenance
(`.github/workflows/release.yml`). `make push` still pushes only the full
image to the DigitalOcean registry.

## Supply chain

Nothing about how a binary arrives changed. The `FROM` images are
digest-pinned. Every download is checksum- or digest-verified (`sha256sum -c`
/ `sha512sum -c`) exactly as before: each install block moved between stages
verbatim. CI's *Docker Build Smoke Test* builds both targets. It runs the
agent-CLI contract on `runtime`, and `scripts/image-profile-smoke.sh` on
`core`, which checks the contents, the boot, and the size.

## On-demand agent harnesses (`#1039`)

A `core` workspace ships with Claude Code baked in and can install or update any
of the 7 declared harnesses (`claude`, `opencode`, `codex`, `dsh`, `agy`,
`ante`, `librefang`) onto `/home/dev/.local/harnesses` on demand — without
rebuilding or restarting the workspace image:

- **Web & Mobile UI:** open **Settings → Providers → Agent harnesses** (or pick
  an entry under *Available to install* in the New Build / Assistant picker) to
  install or update with live progress. Backed by `GET /api/harnesses` and
  `POST /api/harnesses/<id>/install`.
- **CLI:** `kc-harnesses list`, `kc-harnesses status --json`,
  `kc-harnesses install <id>` (verifies npm SRI `integrity` or per-arch
  `sha256`/`sha512` fail-closed before extracting; shims prepend `PATH` so PVC
  installs override image-baked versions and persist across restarts).
- **Preinstall at boot:** set Helm value `assistant.harnesses.preinstall`
  (`KC_PREINSTALL_HARNESSES`), e.g. `["codex", "dsh"]`.
- **Version bumps:** `charts/workspace/harness_manifest.json` mirrors the pinned
  ARGs in `devlaptop/Dockerfile` (enforced by `harness_install_test.py`).
  Renovate runs `node scripts/renovate/harness-manifest-sync.mjs` automatically
  on harness bumps; run it by hand after manual edits too.

## Layer layout

```
dashboard-builder ─┐
node-dist ─────────┤
                   ├─> app-src (dashboard dist + Python backend)
core-base ─────────┼─────────────────────────> core
   └─> full-base ──┴─> runtime ─> full (alias, default)
```

Both targets copy `app-src` as their final layers. A backend-only change
rebuilds two small `COPY` layers in each target and never invalidates the
SDK, agent or desktop layers beneath them.

## Measured

Local `docker buildx build --platform linux/amd64` of this Dockerfile,
2026-12-14, uncompressed `docker image inspect` size:

| Image | Size | Notes |
|-------|------|-------|
| `full` (no `--target`) | 7,646 MB | Agent-CLI contract (`cli_contract.py`) passes for all five CLIs. |
| `core` (`--target core`) | 1,385 MB | **18% of full** (82% smaller). |

Where full's extra ~6.3 GB goes, from `docker history`: dsh + Node 22 ~1.1 GB,
OpenCode ~0.8 GB, Codex ~0.6 GB, agy ~0.3 GB, Ante ~0.1 GB, plus code-server,
the JDK/Go/C toolchain, Firefox and its GTK deps, T3, and the Docker
CLI/kubectl.

Core boot, from `scripts/image-profile-smoke.sh`: `server.py` answered
`/health` 0.97–1.5 s after launch, with `vscode` and `browser` reported
`disabled`. The rendered start.sh probe, run inside each image: on core it
exports `CODE_SERVER_ENABLED`, `BROWSER_ENABLED` and `T3_ENABLED` as `false`
and logs one line each; on full it leaves all three unset. On core,
`/api/mode` reports all three apps off, and with `OPENROUTER_API_KEY` and
`DEEPSEEK_API_KEY` set the assistant list is `['claude']`.

Not measured here: a whole pod booting on core in a real cluster (start.sh
end to end, under Kubernetes), and compressed registry pull sizes.
