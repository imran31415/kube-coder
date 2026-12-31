# Environment Variables

This document describes all environment variables used by kube-coder components. Environment variables can be configured in Helm values files, Kubernetes ConfigMaps, or directly in container specifications.

## Workspace Server (`server.py`)

### Core Configuration

| Variable | Default | Description |
|----------|---------|-------------|
| `AUTH_MODE` | `basic` | Authentication mode. Options: `basic` (username/password), `oauth` (GitHub OAuth), `none` (disabled for local development). |
| `READONLY_MODE` | `false` | When `true`, all write operations (task creation, memory updates, file uploads) are disabled. |
| `TRUSTED_PROXY` | `true` | When `true`, trust `X-Forwarded-*` and `Remote-User` headers from the proxy. **Security:** Set to `false` if your ingress doesn't strip these headers. |
| `ALLOW_INTERNAL_HOOKS` | `false` | When `true`, allow webhooks and cron jobs to fire tasks on the same workspace (single-user/trusted deployments only). |
| `DEMO_SHOW_ALL` | `false` | When `true`, show all UI elements in demo mode regardless of actual configuration. |
| `PUBLIC_FILE_ROOT` | `` (empty) | Only meaningful with `AUTH_MODE=none`. Confines unauthenticated file reads (download/preview/view/raw/stat, folder listings and name search) to this subdirectory of `/home/dev`; the folders above it list only the way to it. Empty => reads allowed anywhere under `/home/dev` except hidden (dot) path segments, which are always refused in `none` mode. A value that can't be used never widens access, and the pod warns at startup: **doesn't resolve** under `/home/dev` (`../srv`, or a symlink out of it) => every public read and listing answers 503 (`files_public_root_invalid`); **hidden** (`.demo`, `site/.demo`) => every public read and listing answers 404, home included; **missing** => home lists nothing and everything else answers 404 until the folder exists; **a file** => only that file can be read, home lists just its name, and everything else answers 404 (all three: `files_public_root_unusable`). |
| `PUBLIC_DEMO_ACK` | `false` | Only meaningful with `AUTH_MODE=none` + `READONLY_MODE=true`. Acknowledges that readable PVC files are public in this mode (and that you are serving from a fresh, sanitized PVC), silencing the loud startup warning. **Read-only stops writes, not reads:** a public demo must use a newly created, sanitized PVC — never reuse a private workspace's PVC. |
| `UPLOAD_QUOTA` | `2Gi` | Chart value `files.uploadQuota`. Cap on the managed upload directories (`uploads/` and `.claude-tasks/<task>/attachments/`). Uploads past it get a 507. `0` disables the cap. |
| `UPLOAD_MIN_FREE` | `1Gi` | Chart value `files.minFreeSpace`. Free space every upload must leave on `/home/dev`, wherever it lands. `0` disables the check. |
| `MAX_REQUEST_BODY_BYTES` | `1048576` (1MB) | Maximum allowed request body size in bytes. |
| `STREAM_MAX_SECONDS` | `1800` (30 min) | Maximum duration for SSE stream connections. |
| `WORKSPACE_USER` | `unknown` | Username of the workspace owner (used for display purposes). |
| `POD_NAMESPACE` | `coder` | Kubernetes namespace where the workspace pod runs. |
| `DOCS_DIR` | `/home/dev/.kube-coder/docs` | Directory containing documentation files. |

### AI Assistant Configuration

#### Claude Code (Default)
| Variable | Default | Description |
|----------|---------|-------------|
| `ANTHROPIC_API_KEY` | - | **Required for Claude.** Anthropic API key for Claude Code access. |
| `KC_DEFAULT_ASSISTANT` | `claude` | **Workspace-wide default assistant.** Governs both the Hypervisor chat and the New Build / task-create picker, and sub-agent spawning. Empty/unset → `claude` (vanilla behaviour). Set to an enabled assistant id (e.g. `opencode-zen`) to provision a trial/demo workspace on a free assistant. If the chosen default isn't enabled the server logs a warning and falls back to claude. A user can override it for their own workspace in **Settings → Default agent** (stored on the PVC); clearing that choice returns to this value. `hypervisor.defaultAssistant` (`HYPERVISOR_DEFAULT_ASSISTANT`) remains a back-compat override for the Hypervisor chat only. |

#### OpenCode Zen Integration (free)
| Variable | Default | Description |
|----------|---------|-------------|
| `OPENCODE_API_KEY` | - | OpenCode Zen API key ([opencode.ai/zen](https://opencode.ai/zen)). Lights up the **OpenCode Zen** assistant — a hosted gateway of free coding models (~100 req/day, no credit card). ⚠️ Zen's free models may use submitted data to improve the model; the dashboard surfaces this disclosure. |
| `KC_OPENCODE_ZEN_MODEL` | `deepseek-v4.1-flash-free` | Zen free-model id (e.g. `big-pickle`, `mimo-v2.6-flash-free`). |
| `KC_OPENCODE_ZEN_MODELS` | - | Comma-separated override of the in-chat model switcher's Zen list (default first). |
| `KC_OPENCODE_ZEN_BASE_URL` | `https://opencode.ai/zen/v1` | Zen gateway base URL (OpenAI chat/completions compatible). |

#### OpenRouter Integration
| Variable | Default | Description |
|----------|---------|-------------|
| `OPENROUTER_API_KEY` | - | OpenRouter API key for alternative AI providers. |
| `KC_OPENROUTER_MODEL` | `anthropic/claude-sonnet-4` | Model identifier for OpenRouter (e.g., `anthropic/claude-3-5-sonnet`). |

#### DeepSeek Integration  
| Variable | Default | Description |
|----------|---------|-------------|
| `DEEPSEEK_API_KEY` | - | DeepSeek API key. |
| `KC_DEEPSEEK_MODEL` | `deepseek-chat` | DeepSeek model identifier. |

#### Antigravity (Gemini) Integration
The old `gemini` assistant (Google's `gemini` CLI) was removed; Gemini models run
through **Antigravity** (`agy`). Users normally sign in from **Settings →
Provider API keys** (a Gemini API key or **Sign in with Google**), so none of
these need to be set.

| Variable | Default | Description |
|----------|---------|-------------|
| `GEMINI_API_KEY` | - | Gemini API key for Antigravity (https://aistudio.google.com/apikey). Usually saved in Settings, which stores it with the other provider keys; one in the pod env works too. While a key exists, the server keeps `"modelProvider": "gemini"` in `/home/dev/.gemini/antigravity-cli/settings.json` (agy ignores the key without it, and refuses to start with it but no key), so the key takes precedence over a Google sign-in. |
| `KC_ANTIGRAVITY_MODEL` | first model `agy models` lists, else `gemini-4-neon` | Default model for chats and Builds (`assistant.antigravity.model`). |
| `KC_ANTIGRAVITY_MODELS` | the account's `agy models` listing, else `gemini-4-neon,gemini-4-hydrogen,gemini-4-carbon,gemini-3.8-flash` | Comma-separated list that replaces the chat model picker's choices. |
| `KC_ANTIGRAVITY_EFFORT` | `medium` | Default effort (`assistant.antigravity.effort`). Clamped to the highest effort `agy models` lists for the model, else Neon/Hydrogen up to `xhigh` and Carbon/Flash up to `high`. |
| `KC_GEMINI_DIR` | `/home/dev/.gemini` | Where agy's config lives (settings.json, `config/mcp_config.json`, `config/skills`). For tests only. |

#### LibreFang Integration
LibreFang is **opt-in and off by default** (#754). Set
`assistant.librefang.enabled: true` to turn it on; nothing below is emitted
otherwise, boot does no LibreFang setup, and no assistant picker lists it.

| Variable | Default | Description |
|----------|---------|-------------|
| `KC_LIBREFANG_ENABLED` | unset (off) | `true` enables LibreFang: boot seeds `/home/dev/.librefang` from the image, normalizes its `config.toml` and pre-warms its kernel daemon, and the dashboard/orchestrator offer `librefang` as an assistant (still only when the CLI resolves). Rendered from `assistant.librefang.enabled`. |
| `KC_LIBREFANG_AGENT` | `coder` | LibreFang agent name tasks talk to (`librefang chat <agent>` / `librefang message <agent>`). Only emitted when `KC_LIBREFANG_ENABLED` is on. LibreFang has no key of its own — it reuses whatever provider key is in the environment (`ANTHROPIC_API_KEY`, `OPENROUTER_API_KEY`, …). |

#### Fallback/Generic AI Backend
| Variable | Default | Description |
|----------|---------|-------------|
| `KC_FALLBACK_BASE_URL` | - | Base URL for generic OpenAI-compatible API (e.g., `http://localhost:11434/v1` for Ollama). |
| `KC_FALLBACK_API_KEY` | - | API key for fallback backend. |
| `KC_FALLBACK_MODEL` | `qwen3:32b-q4_K_M` | Model identifier for fallback backend. |
| `KC_FALLBACK_PROVIDER_ID` | - | Provider identifier for fallback backend (display only). |
| `KC_FALLBACK_PROVIDER_NAME` | - | Provider name for fallback backend (display only). |

#### Harness-Specific Overrides
| Variable | Default | Description |
|----------|---------|-------------|
| `KC_HARNESS_MODEL` | - | Model override for harness tasks (takes precedence over `KC_FALLBACK_MODEL`). |
| `KC_HARNESS_BASE_URL` | - | Base URL override for harness tasks. |
| `KC_HARNESS_API_KEY` | - | API key override for harness tasks. |

### Memory System
| Variable | Default | Description |
|----------|---------|-------------|
| `KC_MEMORY_DB` | `/home/dev/.claude-memory/memory.db` | Which SQLite file the memory subsystem opens. Read once at import, so set it *before* launching a process. Meant for schema/migration work and ad-hoc scripts against a throwaway copy (`scripts/memory-db-copy.sh` / `make memory-db-copy`) — leave it unset in every deployment, or that workspace gets a different, empty store. |
| `KC_MEMORY_PREINJECT` | `false` | When `true` or `1`, pre-inject relevant memories into new task prompts (legacy behavior). |
| `KC_TASK_ID` | - | **Automatically set.** Task identifier passed to spawned tmux sessions for memory provenance. |
| `KC_PROGRESS_FILE` | - | **Automatically set** for dashboard Builds: `/home/dev/.claude-tasks/<task_id>/progress.md`. The agent keeps a short plan / done / next note there; **Continue** on a Build a restart stopped hands it to the next agent (#957). |

### Task & Agent Orchestration
| Variable | Default | Description |
|----------|---------|-------------|
| `KC_MAX_SUBAGENTS` | `8` | Maximum number of concurrent subagents. |
| `KC_MAX_SPAWN_DEPTH` | `3` | Maximum agent spawning depth (to prevent infinite recursion). |
| `KC_AGENT_DEPTH` | `0` | **Automatically set.** Current agent depth (incremented for subagents). |
| `KC_USAGE_SCAN_INTERVAL` | `15` | Seconds between token-usage re-scans of a live Build's Claude Code session transcript. Scans are incremental (a resume offset per file), so this is just a floor on how often a polled task re-reads its log. |

### Feed & Mobile Push
| Variable | Default | Description |
|----------|---------|-------------|
| `KC_PUSH_ENABLED` | `true` | Send Expo push notifications for high-signal Feed items (an agent waiting on you, a decision). `false` keeps the Feed but sends nothing. Set from `push.enabled`. |
| `KC_PUSH_MIN_INTERVAL` | `1800` | Seconds before the same alert (same Feed row, e.g. one task flipping back to waiting) may push again. It only pushes again once the row was read or dismissed since the last push; `0` turns the timer off and keeps just that rule. Blank, unparseable or negative means the default. Set from `push.minIntervalSeconds`. |
| `EXPO_ACCESS_TOKEN` | - | Only needed when the Expo project has enhanced push security on. Set from `push.expoAccessToken`. |
| `KC_FEED_DIR` | `/home/dev/.claude-feed` | Where the Feed log and read/dismiss state live. Read once at import. For tests and throwaway runs only — `make python-tests` points it at a temp dir so a test cannot write the live Feed. Leave it unset in every deployment, or that workspace starts with an empty Feed. |
| `KC_PUSH_DIR` | `/home/dev/.claude-push` | Where registered phone tokens and the sent-alert ledger live. Read once at import. For tests and throwaway runs only — `make python-tests` points it at a temp dir so a test cannot page a real phone. Leave it unset in every deployment, or that workspace forgets every registered phone. |
| `KC_USER_SETTINGS_FILE` | `user-settings.json` next to the provider key store | Where the user's own settings are kept (today: the **default agent** chosen in Settings). Derived from `KC_PROVIDER_KEYS_FILE` so test runs that redirect that file redirect this one too. Leave it unset in deployments. |
| `KC_PROVIDER_KEYS_FILE` | `/home/dev/.claude-tasks/provider-keys.json` | Where the keys a user sets in **Settings → Provider keys** are stored (and read from by `hypervisor_session` too). Read once at import. For tests and throwaway runs only — `make python-tests` points it at a temp dir, so a test can neither read the owner's real API keys (the assistant list is gated on them, which made two tests fail on a keyed workspace and pass in CI) nor overwrite them. Leave it unset in every deployment, or that workspace forgets every self-service key. |
| `KC_TRIGGER_RUNS_DIR` | `/home/dev/.claude-triggers/runs` | Where the per-trigger run ledger lives — one append-only, byte-capped JSONL log per webhook / cron / page-watch, read by the **Runs** panel on each trigger row. Read once at import. For tests and throwaway runs only — `make python-tests` points it at a temp dir so a test that fires a trigger cannot append to the owner's real history. Leave it unset in every deployment, or that workspace starts with no trigger history. |
| `KC_CLAUDE_CONFIG_PATH` | `~/.claude.json` | The Claude Code config a Build launch pre-answers first-run dialogs in: folder trust, the API-key prompt, and the auto-mode setup nudge (#762). Read once at import. For tests and throwaway runs only — `make python-tests` points it at a temp file, because every test that launches a Build would otherwise write the developer's real config, and the auto-mode answer there applies to every session. Leave it unset in every deployment, or that workspace's Builds stop on those dialogs again. |

### Isolated worktrees (#701)
| Variable | Default | Description |
|----------|---------|-------------|
| `KC_MAX_WORKTREES` | `20` | Most isolated worktrees on the workspace at once (Builds, sub-agents and ones made with the `worktree` skill all count). At the limit a new isolated Build is refused with a readable reason — after dead, unchanged worktrees have been reclaimed. |
| `KC_WORKTREE_ROOT` | `/home/dev/.worktrees` | Where worktrees live: `<root>/<repo>/<name>/`. |
| `KC_WORKTREE_GC_DAYS` | `7` | A finished Build's worktree whose every commit is on a remote is removed this many days after the Build ended. Dirty or unpushed worktrees are never removed. |
| `KC_WORKTREE_GRACE_S` | `600` | The cleanup never touches a worktree younger than this. |
| `KC_WORKTREE_SWEEP_INTERVAL_S` | `600` | Seconds between cleanup passes (minimum 60). |
| `KC_WORKTREE_SWEEP_KEEP_BRANCHES` | off | `1` keeps even the empty `kc/*` branch of a worktree that changed nothing. |
| `KC_WT_PORT_LO` / `KC_WT_PORT_HI` | `3100` / `3999` | The range a worktree's `$PORT` is leased from (the workspace's own ports are always skipped). |
| `KC_GIT_TIMEOUT` / `KC_GIT_ADD_TIMEOUT` | `15` / `180` | Seconds allowed for one git command, and for `git worktree add` on a large repository. |
| `KC_GIT_REMOVE_TIMEOUT` | `600` | Seconds allowed for deleting one worktree. Other worktree operations wait for it, for up to `KC_WT_LOCK_TIMEOUT`. |
| `KC_WT_LOCK_TIMEOUT` | `60` | Seconds to wait for another worktree operation to finish before answering 503. |
| `KC_WT`, `KC_WT_BRANCH`, `PORT`, `KC_PORT` | — | **Automatically set** inside an isolated Build: its worktree folder, branch and leased port. |

### Always-on keeper (#728)
| Variable | Default | Description |
|----------|---------|-------------|
| `KC_KEEPER_IDLE_MINUTES` | `30` | Minutes every activity signal must stay quiet before `GET /api/keeper/idle` reports the workspace idle, when the keeper asks without `?idle_minutes=`. Read once at import. Set from `keeper.sleep.idleMinutes` (only rendered when `keeper.enabled`); the chart refuses anything below 1. Keep it comfortably longer than the most frequent cron, or the wake cap delays the runs. See [always-on-keeper.md](always-on-keeper.md). |
| `KEEPER_CONTROL_URL` | — | The keeper's control listener, e.g. `http://keeper-<user>-control.<ns>.svc.cluster.local`. Where `keeper_push.py` sends the trigger ids and the hash of the API token. **Unset disables every push**, which is what a workspace with no keeper wants. Set by the chart when `keeper.enabled`. |
| `KEEPER_CONTROL_SECRET` | — | The shared secret those pushes are authenticated with, from the `keeper-<user>-control` Secret (or `keeper.controlSecret.existingSecretName`). Pushes are skipped unless this *and* `KEEPER_CONTROL_URL` are both set. |
| `WORKSPACE_INTERNAL_URL` | `http://ws-<user>.<ns>.svc.cluster.local:6080` | The address the scheduled-trigger CronJobs curl to fire a cron or a page-watch. Baked into each CronJob's command and recorded on it as the annotation `kube-coder.dev/internal-url`, so `CronManager.reconcile_internal_url()` can re-apply the ones whose address went stale at the next boot — on a mismatch only. Step 4b sets it to `http://keeper-<user>-api.<ns>.svc.cluster.local` when `keeper.enabled`, so a schedule that fires into a sleeping workspace is queued, wakes it and is replayed instead of dying on an nginx 503. Left unset without a keeper, which is what the default above is for. |
| `KC_KEEPER_PUSH_ATTEMPTS` | `4` | How many times `keeper_push.py` retries one push before giving up. A lost push is repaired by the next workspace boot, which pushes unconditionally. |

The keeper process itself (the Go binary, not the workspace) reads these; they are set by `keeper-deployment.yaml` and are listed here only so the whole surface is in one place.

| Variable | Default | Description |
|----------|---------|-------------|
| `KEEPER_NAMESPACE` / `KEEPER_DEPLOYMENT` | — | Which Deployment the keeper looks after. Both required. |
| `KEEPER_PAGE` | `/etc/keeper/page/holding.html` | The away page, re-read per request so a ConfigMap edit lands without a restart. |
| `KEEPER_SLEEP_ENABLED` | `false` | Exactly `true` starts the idle loop, which puts the workspace to sleep once it has been idle for `KEEPER_IDLE_MINUTES` (#728 step 5); `keeper sleep` also refuses without it, because without `keeper.sleep.enabled` the chart still sets `replicas` and the next `helm upgrade` would undo the sleep. Read once at start. |
| `KEEPER_IDLE_MINUTES` | `30` | How long the workspace must be quiet before the idle loop puts it to sleep, sent to the workspace as `?idle_minutes=` on every poll. Set from `keeper.sleep.idleMinutes`, and rendered only with `keeper.sleep.enabled`. Below 1 falls back to 30 with a log line rather than sleeping the moment the workspace goes quiet. |
| `KEEPER_USER_HEADER` | — | The header carrying the signed-in user, for the wake log. Set to `X-Auth-Request-User` in oauth2 mode only, where the ingress overwrites it from oauth2-proxy's answer. |
| `KEEPER_STATE_DIR` | — | Where the trigger ids, the token hash and (step 4b) the queue live. **Setting it is what turns the step-4 listeners on**, so a step-4 image on a step-3 chart runs as step 3 rather than crashlooping on an unmounted volume. |
| `KEEPER_CONTROL_SECRET_FILE` | `/etc/keeper/control/secret` | The mounted shared secret, re-read per request so rotating it needs no restart. |
| `KEEPER_WORKSPACE_URL` | `http://<KEEPER_DEPLOYMENT>.<KEEPER_NAMESPACE>.svc.cluster.local:6080` | Where a proxied webhook or cron fire is forwarded (step 4b). The same address `server.py` computes for a CronJob; set explicitly by the chart so a cluster whose DNS suffix is not `cluster.local` has one place to change it. |
| `KEEPER_QUEUE_MAX_ENTRIES` | `256` | How many away requests may wait. Past this the keeper refuses an away request with a visible 503 rather than accepting bytes it has nowhere to keep. From `keeper.queue.maxEntries`. |
| `KEEPER_QUEUE_MAX_BYTES` | `67108864` | And their total size on disk, because many small crons and a few 1 MiB webhooks are different shapes of the same problem. From `keeper.queue.maxBytes`. |
| `KEEPER_QUEUE_TTL_SECONDS` | `3600` | How long a waiting request may still be replayed. `slack` and `stripe` webhooks override this down to 240 s on their own, because both sign a timestamp and both refuse anything older than 5 minutes — replaying one later fails as `bad_signature`, which reads as a wrong secret. From `keeper.queue.ttlSeconds`. |
| `KEEPER_MAX_INFLIGHT` | `4` | Forwards in flight at once; each holds a body in memory, so this and the container's memory limit are one decision. Applied after the request is durable, never before. From `keeper.queue.maxInFlight`. |
| `KEEPER_MAX_WAKES_PER_HOUR` | `0` (the chart sets `10`) | How often an unattended caller — a webhook or a cron — may start this workspace, in a rolling hour. `0` means no cap. An exhausted budget queues the request and answers 202 without waking; it is delivered at the next wake from any cause, including the budget freeing up. Never applies to a signed-in visit or the app's Wake button. Persisted on the state volume, so a crashloop cannot refill it. From `keeper.maxWakesPerHour`. |

### Dashboard & UI
| Variable | Default | Description |
|----------|---------|-------------|
| `DASHBOARD_DIST_DIR` | `/opt/dashboard-dist` | Directory containing compiled dashboard assets. |
| `DISPLAY` | `:99` | X11 display for browser/VNC sessions — the one x11vnc streams to the user's Browser tab. |
| `KC_AGENT_DISPLAY` | `:98` | Second X11 display for agents, with no VNC server attached, so GUI apps launched there stay out of the user's Browser tab and cannot steal their window focus (#716). Exported by `start.sh` and seeded into interactive shells. Set from `browser.agentDisplay`; unset when that or `browser.enabled` is false. Visual separation only — X11 has no seat isolation. |

### devcontainer.json (#594)
| Variable | Default | Description |
|----------|---------|-------------|
| `DEVCONTAINER_ENABLED` | `true` | Read a repo's own `devcontainer.json`. `false` hides the Dev container card and 404s `/api/devcontainer*`. Set from `devcontainer.enabled`. |
| `DEVCONTAINER_AUTO_APPLY` | `true` | Allow the once-per-boot `postStartCommand` pass. Still requires a per-workdir opt-in AND an unchanged config hash. `false` makes every command execution require an explicit click. Set from `devcontainer.autoApplyOnBoot`. |
| `DEVCONTAINER_TIMEOUT` | `900` | Seconds one lifecycle command may run before its whole process group is killed. Set from `devcontainer.commandTimeoutSeconds`. |

## Workspace Controller (`controller.py`)

### Core Configuration
| Variable | Default | Description |
|----------|---------|-------------|
| `CONTROLLER_PORT` | `8080` | HTTP port for the controller API. |
| `WORKSPACE_PREFIX` | `ws-` | Prefix for workspace resource names. |
| `NAMESPACE` | `coder` | Kubernetes namespace where workspaces are deployed. |
| `ADMIN_USERS` | - | Comma-separated list of GitHub usernames with admin access. |
| `CONTROLLER_DEV_TOKEN` | - | Development token for bypassing auth in local dev. |
| `CONTROLLER_DIST_DIR` | `/controller-web` | Directory containing controller web UI assets. |

### Request Limits
| Variable | Default | Description |
|----------|---------|-------------|
| `MAX_REQUEST_BODY_BYTES` | `65536` (64KB) | Maximum request body size for controller API. |
| `KUBECTL_TIMEOUT` | `15` | Timeout in seconds for `kubectl` commands. |

### Monitoring & Metrics
| Variable | Default | Description |
|----------|---------|-------------|
| `PROMETHEUS_URL` | - | Prometheus server URL for metrics collection. |
| `PROM_TIMEOUT` | `8` | Timeout in seconds for Prometheus queries. |

### Cost Estimation
| Variable | Default | Description |
|----------|---------|-------------|
| `COST_CPU_CORE_HOUR` | `0.0082` | Cost per CPU core hour (USD). |
| `COST_MEM_GB_HOUR` | `0.0041` | Cost per GB memory hour (USD). |
| `COST_STORAGE_GB_MONTH` | `0.10` | Cost per GB storage month (USD). |

### Resource Insights
| Variable | Default | Description |
|----------|---------|-------------|
| `INSIGHTS_WINDOW_SECONDS` | `21600` (6h) | Time window for resource utilization insights. |
| `INSIGHTS_IDLE_CPU_CORES` | `0.05` | CPU threshold (cores) below which a pod is considered idle. |

## Harness (`harness.py`)

| Variable | Default | Description |
|----------|---------|-------------|
| `PWD` | - | Current working directory (falls back to `os.getcwd()`). |
| `KC_HARNESS_MODEL` | - | Model override for harness execution. |
| `KC_FALLBACK_MODEL` | - | Fallback model if `KC_HARNESS_MODEL` not set. |
| `KC_HARNESS_BASE_URL` | - | Base URL override for harness. |
| `KC_FALLBACK_BASE_URL` | `http://localhost:11434/v1` | Fallback base URL for OpenAI-compatible API. |
| `KC_HARNESS_API_KEY` | - | API key override for harness. |
| `KC_FALLBACK_API_KEY` | - | Fallback API key. |

## Memory System (`mcp_memory.py`)

| Variable | Default | Description |
|----------|---------|-------------|
| `KC_TASK_ID` | - | **Automatically set.** Current task ID for memory provenance tracking. |

## CLI & Task Environment

### Claude Code Integration
| Variable | Default | Description |
|----------|---------|-------------|
| `CLAUDE_USER_PROMPT` | - | User prompt passed to Claude Code (via `mcp_agent_orchestrator.py`). |

## Setting Environment Variables

### Helm Values Configuration
Add environment variables to your `values.yaml`:

```yaml
env:
  - name: ANTHROPIC_API_KEY
    valueFrom:
      secretKeyRef:
        name: claude-secret
        key: apiKey
  - name: TRUSTED_PROXY
    value: "true"
  - name: KC_OPENROUTER_MODEL
    value: "anthropic/claude-3-5-sonnet"
```

### Secrets Management
For sensitive values (API keys, tokens), use Kubernetes Secrets:

```yaml
# secrets/claude.yaml
apiVersion: v1
kind: Secret
metadata:
  name: claude-secret
type: Opaque
data:
  apiKey: BASE64_ENCODED_API_KEY
```

### Development & Testing
For local development, set variables in your shell:

```bash
export ANTHROPIC_API_KEY="sk-ant-..."
export TRUSTED_PROXY="true"
export READONLY_MODE="false"
python3 charts/workspace/server.py
```

## Security Considerations

1. **`TRUSTED_PROXY`**: Only set to `true` when your ingress proxy properly strips and validates `X-Forwarded-*` and `Remote-User` headers.
2. **`ALLOW_INTERNAL_HOOKS`**: Enable only in single-user/trusted deployments to prevent internal task triggering loops.
3. **API Keys**: Always use Kubernetes Secrets, never hardcode in values files or source code.
4. **`READONLY_MODE`**: Use for demo deployments or when allowing external users to view but not modify workspaces.

## Default Values Reference

Default values are defined in code. To override, set the environment variable to your desired value. Boolean variables accept `true`/`false`, `1`/`0`, `yes`/`no` (case-insensitive).

### Build publishing (#710)

`KC_PUBLISH_DIR` overrides the durable publishing state directory (default: `publishing/` beneath the task store). Keep it on the workspace PVC. Tests must point it at disposable storage.

### Pull request status

`KC_PULL_STATUS_TTL` is how many seconds a pull request's status is kept before GitHub is asked again (default: `15`). `KC_PULL_FRESH_MIN` is the least number of seconds between two reads of one pull request that skip that cache (`?fresh=1`, the Retry button; default: `10`).

`KC_PULL_LIST_TTL` is the same cache for the Pull requests page's list, per repository (default: `30`).

### Usage limits (#1164)

`KC_USAGE_TTL` is how many seconds each provider's usage answer is kept before the provider is asked again (default: `300`). `KC_USAGE_REFRESH_MIN` is the least number of seconds between two reads of one provider when the page asks for a refresh (`?refresh=1`; default: `60`). `KC_USAGE_CLAUDE_CREDS` is the Claude Code credential file it reads the sign-in from (default: `/home/dev/.claude/.credentials.json`); it is only ever read. Codex numbers are read from `$CODEX_HOME/sessions/` (default: `/home/dev/.codex`).
