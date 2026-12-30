# Claude Task API

The Claude Task API allows remote services, scripts, and automation tools to programmatically create and manage Claude Code tasks running inside kube-coder workspace pods. Each workspace pod exposes an HTTP API that spawns **interactive** `claude` sessions in isolated tmux sessions, giving callers full access to Claude Code's capabilities -- file editing, code generation, git operations, and more. Users can attach to any running session to approve permissions, provide input, or observe progress.

## Architecture Overview

```
                                          +-----------------------------------+
                                          |  Workspace Pod                    |
  External Service / Script               |  (e.g. imran.dev.archon.cx)       |
  +-----------------------------+         |                                   |
  |  curl / HTTP client         |         |  +-----------------------------+  |
  |  Authorization: Bearer ...  | ------> |  |  Python server (port 6080)  |  |
  +-----------------------------+         |  |  BrowserHandler class       |  |
         |                                |  |  ClaudeTaskManager class    |  |
         |  HTTPS                         |  +-----------------------------+  |
         |                                |       |                           |
         v                                |       | subprocess / tmux         |
  +-----------------------------+         |       v                           |
  |  K8s Ingress (nginx)        |         |  +-----------------------------+  |
  |  /api/claude/* -> pod:6080  |         |  |  tmux session               |  |
  |  (no OAuth2 proxy)          |         |  |  claude (interactive)       |  |
  +-----------------------------+         |  |  user can attach & interact |  |
                                          |  +-----------------------------+  |
                                          |       |                           |
                                          |       | reads/writes              |
                                          |       v                           |
                                          |  /home/dev/ (workspace fs)        |
                                          |  /home/dev/.claude-tasks/         |
                                          +-----------------------------------+
```

**Key components:**

- **Workspace pods** run at `https://{user}.dev.archon.cx`, one per developer.
- **Python server** (`server.py`, port 6080) handles all Claude Task API requests inside the pod.
- **tmux sessions** provide isolated execution environments. Each task runs an interactive `claude` session in its own named tmux session (`claude-{task_id}`).
- **Interactive sessions** allow users to attach via the dashboard or `tmux attach` to approve file writes, provide input, and observe Claude working in real time.
- **Claude Code authentication** supports two methods: OAuth (uses your Claude Pro/Max subscription) or API key (uses pay-per-use API credits). See [Claude Code Authentication](#claude-code-authentication) below.

## Claude Code Authentication

This is how Claude Code itself authenticates with Anthropic (separate from the Task API auth). You must choose one method:

### Method 1: OAuth Login (Claude Pro/Max Subscription)

**Use this when:** You have a Claude Pro or Max subscription and want tasks to run against your subscription with no additional cost per API call.

**How it works:** You do a one-time interactive OAuth login inside the pod. The credentials are stored on the persistent volume (`/home/dev/.claude/`) and survive pod restarts.

**Setup:**

1. Deploy without setting `claude.apiKey` (the default):
   ```bash
   make deploy USER=<name>
   ```

2. Shell into the pod and run Claude to trigger the OAuth flow:
   ```bash
   make shell USER=<name>
   claude
   ```

3. Follow the device-code flow -- open the URL in your browser, paste the code, and log in with your Anthropic account.

4. Done. Credentials persist on the PVC at `/home/dev/.claude/`.

**Trade-offs:**
- No per-call API cost (included in your subscription).
- Subject to subscription rate limits.
- Requires one-time interactive setup per workspace.
- OAuth tokens may expire after extended inactivity (weeks/months) -- re-login with `make shell-{user} && claude` if this happens.

### Method 2: API Key (Pay-Per-Use Credits)

**Use this when:** You want fully automated, zero-touch authentication (e.g., CI/CD pipelines, unattended workspaces) or need higher rate limits than your subscription provides.

**How it works:** An `ANTHROPIC_API_KEY` environment variable is injected into the pod from a Kubernetes Secret. Claude Code detects it automatically -- no interactive login needed.

**Setup:**

1. Get an API key from https://console.anthropic.com/settings/keys

2. Create a gitignored secrets file at `secrets/{user}/claude.yaml`:
   ```yaml
   claude:
     apiKey: "sk-ant-api03-..."
   ```

3. Deploy (secrets files are included automatically if they exist):
   ```bash
   make deploy USER=<name>
   ```

**Trade-offs:**
- Fully automated -- no interactive login required.
- Charges per API call against your Anthropic credit balance.
- API key must be managed securely (never commit to git).
- If `ANTHROPIC_API_KEY` is set, Claude Code always uses it (ignores any OAuth session).

### Precedence

If both methods are configured, **API key takes precedence**. To switch from API key back to OAuth, redeploy without the secrets file so the env var is removed.

## GitHub App Authentication

Workspace pods can authenticate with GitHub using a GitHub App, enabling automatic access to private repositories without SSH keys or personal access tokens.

**How it works:** The pod generates a JWT signed with the App's private key, exchanges it for a short-lived installation access token, and configures git credential helper and `GH_TOKEN`/`GITHUB_TOKEN` environment variables. Tokens are refreshed every 50 minutes automatically.

**Setup:**

1. Create a GitHub App with repository access permissions.

2. Create a gitignored secrets file at `secrets/{user}/github-app.yaml`:
   ```yaml
   github:
     app:
       appId: "1234567"
       installationId: "12345678"
       privateKey: |
         -----BEGIN RSA PRIVATE KEY-----
         ...
         -----END RSA PRIVATE KEY-----
   ```

3. Deploy (secrets files are included automatically if they exist):
   ```bash
   make deploy USER=<name>
   ```

The token refresh daemon runs in its **own `github-app-token` sidecar
container**, not in the `ide` container the agent runs in (issue #558). That
sidecar is the only place `GITHUB_APP_PRIVATE_KEY` is mounted; it writes the
installation token — which expires in an hour — to
`/home/dev/.credentials/.github-token` on the shared PVC. The `ide` container
therefore never sees the signing key, only a short-lived token, so anything
that reads its environment (an `npm` postinstall hook, an agent following an
injected instruction file) steals at most an hour of access rather than the
ability to mint tokens indefinitely.

New shells (including tmux sessions) automatically pick up the token via
`.bashrc` hooks; `git` and the `gh` shim re-read the token file on every
invocation, so long-lived processes survive the hourly rotation.

## Task API Authentication

This is how external services authenticate with the Task API (separate from Claude Code's Anthropic auth above).

### Bearer Token (for scripts and services)

This is the primary method for programmatic access. It bypasses the OAuth2 proxy entirely via a dedicated Kubernetes Ingress rule.

**Step 1: Obtain your token**

Visit the following URL in a browser (you must be logged in via GitHub OAuth):

```
https://{user}.dev.archon.cx/oauth/api/claude/auth/token
```

The response contains your bearer token:

```json
{
  "token": "abc123..."
}
```

The token is stored on disk inside the pod at `/home/dev/.claude-tasks/.api-token` with `0600` permissions. It is generated automatically on first access using `secrets.token_urlsafe(36)`.

**Step 2: Use the token in API calls**

Include the token in the `Authorization` header:

```
Authorization: Bearer {token}
```

**Regenerating a token**

If a token is compromised, regenerate it from a browser session:

```bash
curl -X POST https://{user}.dev.archon.cx/oauth/api/claude/auth/token/regenerate
```

This endpoint requires OAuth2 authentication (browser session with GitHub login). After regeneration, the old token is immediately invalidated.

### OAuth2 Proxy (for browser sessions)

When accessing the API through the `/oauth/api/claude/...` path, requests pass through the OAuth2 proxy. The proxy injects headers (`X-Auth-Request-User`, `X-Auth-Request-Email`) that the server accepts as proof of authentication. This is used by the web dashboard and browser-based tools.

### Ingress Routing Summary

| Path Pattern | Auth Method | Use Case |
|---|---|---|
| `/api/claude/*` | Bearer token only | Scripts, services, CI/CD, automation |
| `/oauth/api/claude/*` | OAuth2 proxy (GitHub login) | Browser-based dashboard access |

## API Reference

All endpoints are served at `https://{user}.dev.archon.cx`. Replace `{user}` with the workspace username (e.g., `imran`).

### Create a Task

**`POST /api/claude/tasks`**

Spawns a new interactive Claude Code session in an isolated tmux session.

**Request:**

```bash
curl -X POST https://{user}.dev.archon.cx/api/claude/tasks \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"prompt": "Create a Python script that prints hello world", "workdir": "/home/dev/myproject"}'
```

| Field | Type | Required | Description |
|---|---|---|---|
| `prompt` | string | Yes | The prompt to send to Claude Code. |
| `workdir` | string | No | Working directory for the task. Defaults to `/home/dev`. |
| `response_url` | string | No | Where to POST the task's terminal state when it reaches `completed` / `error` / `killed` / `terminated`. Must be `http(s)`. See [Completion hooks](#completion-hooks-response_url). |
| `response_secret` | string | No | If set, the completion-hook POST is signed with HMAC-SHA256 in `X-Kube-Coder-Signature-256: sha256=<hex>`. |
| `source` | string | No | Free-form provenance string surfaced on the dashboard (`webhook:<id>`, `cron:<id>`, etc.). Webhook and cron receivers set this automatically. It also sets the `auto_approve` default below. |
| `auto_approve` | boolean | No | Launch the CLI with its skip-permissions flag (`claude --dangerously-skip-permissions`, `ante --yolo`, `codex --dangerously-bypass-approvals-and-sandbox`, which also turns off Codex's sandbox; no effect for CLIs without one). When omitted it is on for sources nobody watches (`hypervisor-tool`, `webhook:*`, `cron:*`, `desktop:*`, `board:*`) and off otherwise. An explicit value wins. |
| `isolate` | boolean | No | `true` runs the task in its own git worktree on its own `kc/<name>` branch with its own `$PORT` ([Isolated worktrees](#isolated-worktrees-701)). `workdir` must be inside a git repository. Only a JSON `true` counts. |
| `base_ref` | string | No | With `isolate`: the branch, tag or commit to start from. Default: the folder's current commit. |
| `worktree_slug` | string | No | With `isolate`: continue in the named worktree (e.g. `issue-701`) instead of a fresh one. Refused with `409 busy` while another live task uses it. |
| `origin_thread_id` | string | No | The chat thread that dispatched this task (#929). The dashboard MCP's `create_task` sends it from inside a chat turn (`KC_HYPERVISOR_THREAD_ID`); nothing else does. Must be a thread id (`[A-Za-z0-9_-]`, at most 64 characters), else `400` with `code: bad_thread_id`. Stored in `task.json`. While that thread has a live `task` watcher on the task, the task's alerts come from the chat instead; see [Who notifies when a chat-dispatched task finishes](#who-notifies-when-a-chat-dispatched-task-finishes-929). |

**Response (201 Created):**

```json
{
  "task_id": "1707000000-a1b2c3d4",
  "session_id": "550e8400-e29b-41d4-a716-446655440000",
  "prompt": "Create a Python script that prints hello world",
  "workdir": "/home/dev/myproject",
  "status": "running",
  "created_at": 1707000000.123,
  "tmux_session": "claude-1707000000-a1b2c3d4"
}
```

| Field | Description |
|---|---|
| `task_id` | Unique identifier for the task (`{unix_timestamp}-{random_hex}`). |
| `session_id` | UUID for the session. |
| `status` | Task status: `running`, `waiting-for-input`, `parked`, `completed`, `error`, `killed`, or `terminated`. See [Statuses](#statuses). |
| `tmux_session` | Name of the tmux session running the task. Attach to this to interact with Claude. |

---

### List All Tasks

**`GET /api/claude/tasks`**

Returns a summary of all tasks, sorted by creation time (newest first).

**Request:**

```bash
curl https://{user}.dev.archon.cx/api/claude/tasks \
  -H "Authorization: Bearer $TOKEN"
```

**Response (200 OK):**

```json
{
  "tasks": [
    {
      "task_id": "1707000000-a1b2c3d4",
      "prompt": "Create a Python script that prints hello world",
      "status": "completed",
      "created_at": 1707000000.123
    },
    {
      "task_id": "1706999000-e5f6a7b8",
      "prompt": "Fix the bug in server.py where...",
      "status": "running",
      "created_at": 1706999000.456
    }
  ]
}
```

Note: The `prompt` field is truncated to 120 characters in list responses.

---

### Get Task Detail

**`GET /api/claude/tasks/{task_id}`**

Returns full task metadata plus recent terminal output captured from the live tmux pane.

**Request:**

```bash
curl https://{user}.dev.archon.cx/api/claude/tasks/$TASK_ID \
  -H "Authorization: Bearer $TOKEN"
```

**Response (200 OK):**

```json
{
  "task_id": "1707000000-a1b2c3d4",
  "session_id": "550e8400-e29b-41d4-a716-446655440000",
  "prompt": "Create a Python script that prints hello world",
  "workdir": "/home/dev/myproject",
  "status": "completed",
  "created_at": 1707000000.123,
  "finished_at": 1707000045.678,
  "tmux_session": "claude-1707000000-a1b2c3d4",
  "recent_output": "...",
  "usage": {
    "input": 2,
    "cache_read": 20628,
    "cache_write": 7911,
    "output": 4,
    "legacy_input_combined": 0,
    "priceable_total": 28545,
    "total": 28545,
    "records": 1,
    "by_model": {
      "claude-opus-5": {
        "input": 2, "cache_read": 20628, "cache_write": 7911,
        "output": 4, "records": 1
      }
    },
    "schema": 2,
    "source": "claude_transcript",
    "coverage": "measured",
    "transcript_found": true,
    "warnings": [],
    "updated_at": 1707000045
  }
}
```

The `recent_output` field contains the last 50 lines captured from the tmux pane (for running sessions) or is empty (for completed sessions where the tmux session has ended).

#### Token usage

`usage` reports the task's token spend, read from Claude Code's on-disk session
transcript (the task is launched with a pinned `--session-id`, so the transcript
is located deterministically). It also appears on each row of the task **list**
response.

The four token classes are kept **separate** because they bill at very different
rates: `input` is fresh (uncached) input, `cache_read` is prompt-cache hits,
`cache_write` is cache creation, and `output` is generated tokens. `records`
counts API responses, not transcript lines — one response is written to the JSONL
as several lines that all repeat the same usage, so counting lines would
overstate spend.

`coverage` says how much to trust a zero:

| `coverage` | Meaning |
|---|---|
| `measured` | Instrumented and read — a `0` here means it really spent nothing. |
| `not_instrumented` | The assistant reports no usage at all (everything except Claude Code, plus `kind: "terminal"` rows). A `0` is *unknown*, not zero. |
| `no_session_id` | A Claude Build with no pinned session id (created before this was recorded), so its transcript can't be identified. Deliberately **not** guessed from the newest log in the directory — that would attribute another session's spend. |

`legacy_input_combined` holds tokens recorded before the classes were split
apart, when the three input classes were summed into one figure. They count
toward `total` but not toward `priceable_total`, because their class mix can't be
recovered. `schema` versions this object.

Aggregate figures across all tasks and chat threads — including the same
class split, per-model breakdown and coverage counts — are on `/metrics` under
`product.tokens`, and on `/metrics/prometheus` as `kubecoder_agent_tokens`
(labelled by `scope`, `model` and `class`) alongside `kubecoder_agent_runs`,
which carries the same coverage counts. See
[`docs/prometheus-metrics.md`](prometheus-metrics.md).

---

### Get Task Output

**`GET /api/claude/tasks/{task_id}/output`**

Returns terminal output captured from the tmux pane. For live sessions, this is the current pane content. For ended sessions, falls back to the output log file.

**Request (full output):**

```bash
curl https://{user}.dev.archon.cx/api/claude/tasks/$TASK_ID/output \
  -H "Authorization: Bearer $TOKEN"
```

**Request (last N lines):**

```bash
curl "https://{user}.dev.archon.cx/api/claude/tasks/$TASK_ID/output?tail=20" \
  -H "Authorization: Bearer $TOKEN"
```

| Parameter | Type | Required | Description |
|---|---|---|---|
| `tail` | integer | No | Return only the last N lines of output. |

**Response (200 OK):**

```
Content-Type: text/plain

[terminal output from the claude session]
```

---

### Get the Memories a Task Used

**`GET /api/claude/tasks/{task_id}/memory`**

Every memory the task was given at start, looked up, saved or saw in search
results, one entry per memory, sorted by how it was used (#955). This is what
the Build page's **Memories** row shows. How each `via` is recorded and which
ones count as use is in
[persistent-memory](persistent-memory.md#how-memory-use-is-tracked).

**Response (200 OK):**

```json
{
  "memories": [
    {"namespace": "project.kc", "key": "auth_flow", "via": "recall",
     "uses": {"recall": 2, "search_hit": 1}, "last_at": 1796577106.2, "deleted": false}
  ],
  "total": 1
}
```

`via` is the main way it was used: `inject`, `recall`, `write`, `search_hit`,
or `read` for an access recorded before this tracking existed. `uses` counts
every way. Errors: `404` `{"error": "This build no longer exists.", "code":
"not_found"}`; `500` `{"error": "Couldn't load memories.", "code": "internal"}`.

---

### Send Follow-up Message

**`POST /api/claude/tasks/{task_id}/message`**

Sends a follow-up prompt into a running interactive Claude session by pasting it into the tmux pane and pressing Enter until the input box empties.

**Request:**

```bash
curl -X POST https://{user}.dev.archon.cx/api/claude/tasks/$TASK_ID/message \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"prompt": "Now add unit tests for that script"}'
```

| Field | Type | Required | Description |
|---|---|---|---|
| `prompt` | string | Yes | The follow-up prompt to send. |
| `submit` | boolean | No | Default `true`. `false` pastes the text into the input box without pressing Enter. |
| `idempotency_key` | string | No | Up to 200 characters. While a delivery with this key is in flight, or was delivered in the last `KC_FOLLOWUP_DEDUPE_WINDOW` seconds (default 900), or ended `unknown` / `interrupted`, a repeat **sends nothing** and answers with that delivery and `"deduplicated": true`. A key whose delivery ended `left_unsent` or `not_delivered` can be sent again: the box is emptied before the next paste. |
| `wait` | boolean | No | Default `true`: the response comes back when the delivery has finished. `false`: answers `202` right away with a `delivery` in state `pending`, and the paste runs on in the background. Read the outcome from [`GET .../deliveries/{delivery_id}`](#read-a-follow-up-delivery). |

**Behavior:**

- The follow-up text is pasted into the running interactive Claude session as a bracketed paste (`tmux paste-buffer -p`). Without `-p`, Claude Code 2.1.325 submits the first line of a multi-line prompt on its own (#927).
- Every follow-up gets a **delivery record** on the task, in `deliveries[]` (the last 20). One delivery runs per task at a time. A second message sent while one is still being pasted gets `409` and is **not** pasted, because two pastes into the same box are how copies stack up.
- A delivery can take more than a minute on a slow TUI: the paste may take up to `KC_PASTE_APPEAR_TIMEOUT` (45 s) to show up, then come up to three paste attempts and the Enter retries. `delivery_budget_s` in the response is the server's worst case, worked out from those same settings. A client that waits less than that should send `"wait": false` and poll, rather than give up while the paste is still running (#927).
- A `parked` task (its idle session was closed, see [Idle sessions](#idle-sessions-idle-session-reaper)) is **resumed** first, and the text is delivered once the session is back up (delivery state `resumed`). This counts as a new busy task, so it can answer `429` when the cap is full. `"submit": false` (paste only) is refused for a parked task.
- If the tmux session has ended, an error is returned.

**Delivery states.** Each one says what the task's input box was left holding:

| `state` | Meaning |
|---|---|
| `pending` | Being delivered right now. Do not send it again. |
| `delivered` | Submitted. The prompt is also appended to `followups[]`, with its `delivery_id`. |
| `pasted` | `submit: false`: in the input box, as requested. |
| `resumed` | The task was parked and has been resumed with this message as its prompt. |
| `left_unsent` | The prompt **is in the input box, unsent**, because Enter never submitted it. Nothing was sent. |
| `not_delivered` | The input box does not hold it and nothing was sent, so it is safe to send again. |
| `unknown` | Delivery failed and the input box could not be read. Look at the task before you send it again. |
| `interrupted` | It was `pending` when the dashboard server restarted. Whether it was submitted is unknown. |

A delivery record is `{id, state, reason, submit, started_at, finished_at, prompt_chars, prompt_sha256, key?}`. It never stores the prompt itself. `followups[]` already has the prompts that were sent.

**Response (200 OK, `wait: true`):** the task, plus the delivery:

```json
{
  "task_id": "1707000000-a1b2c3d4",
  "session_id": "550e8400-e29b-41d4-a716-446655440000",
  "status": "running",
  "followups": [
    {
      "prompt": "Now add unit tests for that script",
      "sent_at": 1707000100.789,
      "delivery_id": "dlv-3f9a1c2b7e4d"
    }
  ],
  "delivery": {"id": "dlv-3f9a1c2b7e4d", "state": "delivered", "reason": "submitted", "...": "..."},
  "delivery_budget_s": 105.7
}
```

**Response (202 Accepted):** for `wait: false`, or for a `pending` duplicate. It has the same shape, and `delivery.state` is `pending`.

**Errors:**

| Status | Body | When |
|---|---|---|
| `404` | `{"error": "Session is no longer running"}` | The task is gone, finished, or its tmux session has ended. Nothing was attempted. |
| `409` | `{"error", "delivery"}`, with `delivery.state` `pending` | Another follow-up to this task is still being delivered. Nothing was pasted. |
| `409` | `{"error", "delivery"}`, with `delivery.state` `left_unsent` / `not_delivered` / `unknown` | The delivery ran and did not deliver. `error` is a sentence that says what the box was left holding. |
| `429` | `{"error", "delivery"}` | A parked task could not resume because the task cap is full. |

---

### Read a Follow-up Delivery

**`GET /api/claude/tasks/{task_id}/deliveries/{delivery_id}`**

Returns `{task_id, task_status, delivery}` for one delivery from `POST .../message` (`404` if there is no such delivery). Poll this after a `wait: false` send until `delivery.state` is no longer `pending`. The `send_task_message` MCP tool does exactly that. It sends `wait: false` with an idempotency key made from the task id and the message. It waits up to the server's `delivery_budget_s` (capped by `KC_DASHBOARD_MCP_FOLLOWUP_WAIT`, default 240 s) and reports the final state. Calling it again with the same message never pastes a second copy. `allow_repeat: true` sends an identical message again on purpose.

---

### Prepare Terminal Attach

**`POST /api/claude/tasks/{task_id}/prepare-terminal`**

Prepares the terminal for one-click attach from the dashboard. Writes a marker file that the terminal wrapper script reads on the next terminal connection.

**Request:**

```bash
curl -X POST https://{user}.dev.archon.cx/api/claude/tasks/$TASK_ID/prepare-terminal \
  -H "Authorization: Bearer $TOKEN"
```

**Response (200 OK):**

```json
{
  "ok": true,
  "session": "claude-1707000000-a1b2c3d4"
}
```

---

### Resume a Parked Task

**`POST /api/claude/tasks/{task_id}/resume`**

Reopens the session of a `parked` task (#928). The task keeps its id, folder,
worktree, `tmux_session` name and environment; Claude Code is relaunched with
`--resume` on the session it was parked with, so its whole conversation is
still there. The body is optional: `{"prompt": "..."}` is delivered once the
session is up and recorded in `followups`.

```bash
curl -X POST https://{user}.dev.archon.cx/api/claude/tasks/$TASK_ID/resume \
  -H "Authorization: Bearer $TOKEN"
```

Returns the task, now `running`, with a `resumes` entry recording when it was
parked and why. The session is started before the status changes, so a failed
launch leaves the task `parked` and still resumable.

| Status | `code` | Meaning |
|---|---|---|
| `404` | | No such task. |
| `409` | `not_parked`, `busy` | The task is not parked, or a resume of it is already in flight. |
| `422` | `not_resumable` | Not a Claude Code task with a recorded session. |
| `429` | `at_capacity` | The busy-task cap is full (see [Concurrency](#concurrency)). |
| `500` | `launch_failed` | tmux refused the session. |

---

### Continue a Terminated Task

**`POST /api/claude/tasks/{task_id}/continue`**

Picks up a Build that a pod restart stopped (`terminated`, #957). The old
Build stays `terminated`, which is a terminal status. A **new** Build starts in the
same folder: the same worktree, branch and commits for an isolated Build. Its
prompt carries:

- the original task (kept as `original_prompt`, so a second Continue never nests prompts);
- the last messages sent to the old Build;
- the old Build's progress note (`$KC_PROGRESS_FILE`);
- the folder's branch, recent commits and uncommitted files.

It is always a fresh agent, never `claude --resume`. A resumed session would
record no session of its own, so its tokens, tool trace and outcome would go
unrecorded. The old Build's webhook (`response_url`) is not carried over,
because it was already told `terminated`.

No body. Returns `201` with the new task. The two Builds are linked:
`continued_by` on the old one, `continued_from` on the new one. The new
Build is named "<old title> (continued)". `GET /api/claude/tasks/{task_id}` and
the Mission Control card report `can_continue`, which is the only rule clients
use to show the button.

Errors are `{"error", "code"}`, where `error` is one short sentence meant to
be shown as is:

| Status | `code` | Meaning |
|---|---|---|
| `404` | `not_found` | No such task. |
| `409` | `not_terminated` | Only a `terminated` Build can be continued. |
| `409` | `already_continued` | Continued before; `task_id` names the continuation. |
| `409` | `busy`, `folder_in_use` | A Continue of it is in flight, or another live Build holds its worktree. |
| `422` | `not_supported` | A board item (its run re-dispatches it), a terminal session or an orchestrator sub-agent. |
| `422` | `folder_missing` | Its folder (or the repo its worktree came from) no longer exists. |
| `422` | `agent_not_ready` | Its agent CLI needs an API key first. |
| `429` | `at_capacity`, `worktree_cap` | The busy-task cap or `KC_MAX_WORKTREES` is full. |
| `500` | `launch_failed` | The new Build did not start; `task_id` names it when one was created. |

---

### Kill a Task

**`DELETE /api/claude/tasks/{task_id}`**

Kills the tmux session associated with a running task.

**Request:**

```bash
curl -X DELETE https://{user}.dev.archon.cx/api/claude/tasks/$TASK_ID \
  -H "Authorization: Bearer $TOKEN"
```

**Response (200 OK):**

```json
{
  "task_id": "1707000000-a1b2c3d4",
  "status": "killed",
  "killed_at": 1707000200.123,
  "finished_at": 1707000200.123
}
```

Deleting a task that has already finished returns it unchanged, with the status it finished in, and still answers 200.

---

### Get Bearer Token (OAuth2 only)

**`GET /oauth/api/claude/auth/token`**

Returns the current bearer token. This endpoint requires an OAuth2 browser session; it cannot be called with a bearer token.

---

### Regenerate Bearer Token (OAuth2 only)

**`POST /oauth/api/claude/auth/token/regenerate`**

Generates a new bearer token, invalidating the previous one. Requires OAuth2 browser session.

---

### Who notifies when a chat-dispatched task finishes (#929)

Every task posts a Feed row when it parks or stops. A parked task posts
**"Task waiting on you"** (`waiting`), which goes to push, the desktop alert
and the Needs-you badge. A task that ends posts a history row (`Task
finished` / `failed` / …), which never alerts.

A task a chat dispatched is different, because the chat already reports it
back. `create_task` in a chat records `origin_thread_id` and arms a `task`
watcher on the new task. A second `watch` on the same task (kind and target)
returns that watcher instead of adding one. While the watcher is live
(`armed` or `fired`):

| When | What the Feed gets |
|---|---|
| The task parks (`waiting-for-input`) | Nothing. No waiting row, so no push and no desktop alert. |
| Its idle session is closed (`parked`, #928) | The "Idle session closed" row, never `waiting` (even when it was parked on a question) and with the chat as its first link. The chat's watcher fires on `parked` and reports the question. |
| The task ends | The usual history row, with the chat as its first link. |
| The chat's reply to the watcher's message is complete | One row from `system:hypervisor`: `waiting`, titled `<chat title>: <first line of the task prompt>`, body = the first 300 characters of the reply, links chat then task. It is one row per chat (`thread:<id>:watch-reply`), so tasks finishing close together share one row and one push, under the usual repeat rules (#685). |
| You send the next message in that chat | That row is marked read. |

The decision uses `task.json` and the thread's `watchers.json` only. When
ownership can't be shown, the task gets today's rows back, for the state it is
in at that moment (for `parked`, the parked row, `waiting` again if it was
parked on a question). That happens when the watcher timed out or was cancelled
(including by stopping the turn that armed it), when the thread was deleted,
when the reply turn errored, was stopped, said nothing or was lost to a
restart, or when there was never a watcher. Tasks from the Build tab,
webhooks, crons, Board runs and sub-agents have no `origin_thread_id` and
never change.

### Linked work: what one chat started (#1157)

`GET /api/hypervisor/threads/{thread_id}/linked` lists everything a chat
started that is still worth knowing about. The chat's **Linked work** section
(web) and its header badge (phone) read it.

It reads recorded state only: `task.json`, Factory run records, the Build's
publish state and the thread's `watchers.json`. It makes no GitHub call, runs
no tmux command and uses no model, so a client can poll it every 5 to 10
seconds while the chat is open. Same auth as the other thread routes (Bearer
or OAuth); `401` without it, `404` for an unknown thread or an id that is not
`[A-Za-z0-9_-]{1,64}`.

```json
{
  "thread_id": "th-1",
  "counts": {"waiting": 1, "running": 2, "done": 3},
  "items": [
    {"kind": "build", "id": "build:1798-ab12", "task_id": "1798-ab12",
     "title": "Add a /healthz endpoint", "status": "waiting-for-input",
     "phase": "waiting", "failed": false, "assistant": "claude", "model": "opus",
     "branch": "kc/healthz", "worktree": "/home/dev/.worktrees/repo/healthz",
     "pr": {"number": 42, "url": "https://github.com/o/r/pull/42", "repo": "o/r"},
     "watched": true, "linked_by": "origin",
     "created_at": 1798401248.0, "ended_at": null, "waiting_reason": ""},
    {"kind": "factory_run", "id": "factory_run:run-…", "run_id": "run-…",
     "board_id": "acme-jira", "board_name": "Acme — Support", "title": "Refund not received",
     "status": "running", "phase": "running", "counts": {"working": 1},
     "items": [{"id": "812", "key": "SUP-812", "title": "…", "state": "working", "task_id": "…", "pr": null}],
     "pr": null, "watched": true, "linked_by": "origin", "created_at": 0, "ended_at": null},
    {"kind": "watcher", "id": "watcher:w1798-a1b2c3", "watcher_id": "w1798-a1b2c3",
     "watcher_kind": "command", "title": "CI goes green", "target": "gh pr checks 42",
     "note": "CI goes green", "state": "delivered", "phase": "done", "failed": false,
     "outcome": "command exited 0", "timed_out": false, "created_at": 0, "expires_at": 0, "fired_at": 0,
     "ended_at": 0, "delivered_turn": true}
  ]
}
```

| Kind | Linked when | Notes |
|---|---|---|
| `build` | its `task.json` has `origin_thread_id` = this thread (`linked_by: origin`), or this thread holds a `task` watcher on it (`linked_by: watcher`) | A parked Build (`status: parked`) is not live: its `ended_at` is `parked_at`. The `task` watcher folds into the row as `watched` (live while the watcher is `armed` or `fired`), never a row of its own. A watcher on a task that no longer exists is dropped. `pr` comes from the Build's Push & Open PR state, so a PR opened some other way is not shown. |
| `factory_run` | its run record has `origin_thread_id` = this thread, or this thread holds a `board_run` watcher on it | `title` is the item's title for a one-item run, `"N items"` otherwise. At most 10 `items`. `pr` is the first item's PR. |
| `watcher` | every other watcher in `watchers.json` (`command`, `file`, `port`) | `state` is `armed`, `fired`, `delivered`, `timeout` or `cancelled`. `timed_out` is true for a watcher that ran out of time: the runner keeps `timeout` only until the notice goes out and then stores `delivered`, with `fired_at` at or past the deadline, so read `timed_out`, not `state`. `delivered_turn` is true when it posted a message into the chat (a `port` watcher posts a preview instead). |

`phase` is `waiting` (a Build on `waiting-for-input`, or an `interrupted`
Factory run), `running` (a running Build or run, a watcher still `armed` or
`fired`) or `done`. `counts` tallies it. `ended_at` is null while an item is
live. Items come newest first, except that a waiting Build comes before
everything else. The list stops at 200 items.

### Isolated worktrees (#701)

A task created with `"isolate": true` runs in `/home/dev/.worktrees/<repo>/<name>/`
on branch `kc/<name>`, with `KC_WT`, `KC_WT_BRANCH` and `PORT` set in its session.
Its detail (`GET /api/claude/tasks/{id}`) carries a `worktree` object; the list
carries a short `worktree` summary (branch, port, whether it was removed, and
the last recorded change counts). Tasks without isolation have neither.

| Method | Path | What it does |
|---|---|---|
| `GET` | `/api/claude/tasks/{id}/worktree[?fresh=1]` | Branch, base, what changed since the base (committed and not), the push command, and whether it can be removed (`remove_blocked`: `''`, `live`, `dirty`, `repo_missing`, `removed`). |
| `GET` | `/api/claude/tasks/{id}/worktree/diff?file=<path>` | One changed file's diff against the base. Only files the status lists (`400 not_changed` otherwise). |
| `DELETE` | `/api/claude/tasks/{id}/worktree[?force=1]` | Remove the folder. `409 live` while the task runs (even with force), `409 dirty` for uncommitted changes unless `force=1`. **The branch is always kept.** |
| `GET` | `/api/worktrees` | Every worktree on the workspace, with its owner's state and why the cleanup kept it. |
| `DELETE` | `/api/worktrees/{repo}/{name}[?force=1]` | Remove one by name — for worktrees whose task is gone or that were made by hand. |
| `POST` | `/api/worktrees/sweep` | Run the cleanup now. `{"dry_run": true}` reports without removing. |

Refusals when creating an isolated task come back before anything is created,
as `{error, code}`:

| Status | `code` | Meaning |
|---|---|---|
| `400` | `not_git`, `empty_repo`, `home_is_repo`, `outside_home`, `not_dir`, `bad_ref`, `unknown_ref`, `bad_slug` | This folder / ref cannot be isolated. |
| `429` | `worktree_cap`, `no_port` | The workspace is at `KC_MAX_WORKTREES` or out of ports. |
| `409` | `busy`, `branch_in_use`, `path_conflict` | Something else holds the worktree or branch. |
| `503` | `lock_timeout` | Another worktree operation is still running. |

### Error Responses

All endpoints return errors as JSON with an appropriate HTTP status code:

| Status | Meaning |
|---|---|
| `400` | Bad request (missing or invalid `prompt`, malformed JSON, a folder that cannot be isolated). |
| `401` | Unauthorized (missing or invalid bearer token, missing OAuth2 headers). |
| `404` | Task not found. |
| `409` | Conflict (an isolated worktree that is busy, running, or has uncommitted changes; a follow-up that is still being delivered, or one that was not delivered; see [Send Follow-up Message](#send-follow-up-message)). |
| `429` | At a limit (`KC_MAX_TASKS`, `KC_MAX_WORKTREES`). A `KC_MAX_TASKS` refusal has `code: "at_capacity"` and reports `busy`, `idle` and `max_tasks` separately. |
| `500` | Internal server error. |

## Dashboard

The workspace dashboard SPA (root URL of your workspace) has a
**Build** tab that fronts this API. From there you can:

- Create tasks, watch live tmux output, send follow-up messages, and stop tasks.
- Filter by status (running / past / errored) and reopen any prior task — state
  is persisted under `~/.claude-tasks/`.
- Attach a real terminal to the underlying tmux session in one click.
- Pick which assistant (Claude / OpenRouter / kc-harness) runs the task.

See [Tasks — Concepts](/docs/tasks-concepts) for the lifecycle and
[Tasks — Assistants](/docs/tasks-assistants) for the assistant picker.

## Using the `/remote-task` Skill

If you're working in the kube-coder repository with Claude Code, you can use the `/remote-task` skill to manage tasks without leaving your terminal:

```bash
# Launch a new task
/remote-task analyze the codebase and create a CLAUDE.md

# Check status of all tasks
/remote-task status

# View output of a specific task
/remote-task output <TASK_ID>

# Attach to a running task
/remote-task attach <TASK_ID>

# Kill a task
/remote-task kill <TASK_ID>
```

The skill handles port-forwarding, token retrieval, and API calls automatically.

## Deployment and Setup

### Prerequisites

- A running kube-coder workspace deployed via Helm.
- OAuth2 authentication enabled (`ingress.auth.type: oauth2` in the user's values file).
- Claude Code authentication configured via **either** OAuth login (subscription) or API key. See [Claude Code Authentication](#claude-code-authentication).

### Ingress Configuration

The file `charts/workspace/templates/ingress-claude-api.yaml` creates a dedicated Kubernetes Ingress for the Claude Task API:

- **Path:** `/api/claude/(.*)`
- **No OAuth2 proxy:** This Ingress does not include OAuth2 annotations, allowing bearer token authentication directly.
- **Long timeouts:** `proxy-read-timeout` and `proxy-send-timeout` are set to 3600 seconds to support long-running tasks.
- **No buffering:** `proxy-buffering: off` for streaming support.

### Files Involved

| File | Purpose |
|---|---|
| `charts/workspace/server.py` | Python HTTP server with `ClaudeTaskManager` class. Handles all API endpoints. |
| `charts/workspace/web/` | Vite + Preact SPA — the dashboard you load at `/`. |
| `charts/workspace/templates/deployment.yaml` | Pod spec with entrypoint, env vars, and volume mounts. |
| `charts/workspace/templates/terminal-entry-configmap.yaml` | Wrapper script for ttyd enabling one-click tmux attach. |
| `charts/workspace/templates/github-app-secret.yaml` | Kubernetes Secret for GitHub App credentials. |
| `charts/workspace/templates/github-app-token-refresh.yaml` | ConfigMap with the Python script for GitHub App token refresh. Runs `--daemon` in the `github-app-token` sidecar (the only holder of the private key) and `--request` / `--configure-git` in the `ide` container. |
| `charts/workspace/templates/claude-secret.yaml` | Kubernetes Secret for `ANTHROPIC_API_KEY`. |
| `charts/workspace/templates/ingress-claude-api.yaml` | Ingress for external API access (bypasses OAuth2). |
| `charts/workspace/templates/ingress-oauth2.yaml` | Ingress for browser-based access (includes OAuth2 proxy). |
| `charts/workspace/values.yaml` | Default Helm values. |
| `deployments/{user}/values.yaml` | Per-user Helm values. |
| `secrets/{user}/claude.yaml` | Gitignored file containing the Anthropic API key. |
| `secrets/{user}/github-app.yaml` | Gitignored file containing GitHub App credentials. |
| `.claude/skills/remote-task/SKILL.md` | Claude Code skill for managing remote tasks. |

## Integration Guide

### Calling from Another Service

Any service that has the bearer token can create and manage Claude tasks via standard HTTP requests.

**1. Store the token**

Retrieve the token once from the browser endpoint and store it as a secret in your service.

**2. Create a task**

```python
import requests

BASE_URL = "https://imran.dev.archon.cx"
TOKEN = "your-bearer-token"

headers = {
    "Authorization": f"Bearer {TOKEN}",
    "Content-Type": "application/json",
}

response = requests.post(
    f"{BASE_URL}/api/claude/tasks",
    headers=headers,
    json={
        "prompt": "Refactor the authentication module to use JWT tokens",
        "workdir": "/home/dev/myproject",
    },
)
task = response.json()
task_id = task["task_id"]
print(f"Task created: {task_id}, status: {task['status']}")
```

**3. Poll for completion**

```python
import time

while True:
    response = requests.get(
        f"{BASE_URL}/api/claude/tasks/{task_id}",
        headers=headers,
    )
    task = response.json()
    status = task["status"]
    print(f"Status: {status}")

    if status in ("completed", "error", "killed", "terminated"):
        break

    time.sleep(10)
```

**4. Send a follow-up**

```python
response = requests.post(
    f"{BASE_URL}/api/claude/tasks/{task_id}/message",
    headers=headers,
    json={"prompt": "Now write tests for the changes you made"},
)
```

### Bash Script Example

```bash
#!/bin/bash
set -euo pipefail

HOST="https://imran.dev.archon.cx"
TOKEN="${CLAUDE_API_TOKEN}"

# Create a task
TASK_ID=$(curl -s -X POST "$HOST/api/claude/tasks" \
  -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"prompt": "List all TODO comments in the codebase"}' \
  | jq -r '.task_id')

echo "Task created: $TASK_ID"

# Poll until done
while true; do
  STATUS=$(curl -s "$HOST/api/claude/tasks/$TASK_ID" \
    -H "Authorization: Bearer $TOKEN" \
    | jq -r '.status')
  echo "Status: $STATUS"
  [ "$STATUS" != "running" ] && break
  sleep 5
done

# Get output
curl -s "$HOST/api/claude/tasks/$TASK_ID/output" \
  -H "Authorization: Bearer $TOKEN"
```

### Attaching to a Running Task

Since tasks run as interactive Claude sessions, you can attach to them to approve permissions or provide input:

**From the dashboard:**
Click the "Attach" button on any running task card. This opens a new terminal tab auto-attached to the tmux session.

**Via kubectl:**
```bash
kubectl exec -it -n coder <pod-name> -c ide -- tmux attach-session -t claude-<task_id>
```

**Via the workspace terminal:**
```bash
tmux attach-session -t claude-<task_id>
```

### What Claude Has Access To

When a task runs inside the workspace pod, Claude Code has access to:

- The full workspace filesystem under `/home/dev/`.
- Git repositories cloned in the workspace.
- All installed CLI tools (node, python, git, docker, etc.).
- Network access from within the pod.
- The ability to read and write files, run commands, and create commits (with user approval when attached).

### Task Lifecycle

```
POST /tasks  -->  status: "running"
                       |
                       |  (interactive claude session in tmux)
                       |
                       +---> user attaches, interacts, approves permissions
                       |
                       v
              tmux session ends (claude exits)
                       |
                       +---> status: "completed"
                       |
  DELETE /tasks/{id}  -+---> explicitly killed -->  status: "killed"
                       |
  pod restarts        -+---> session wiped mid-run -> status: "terminated"

  waiting-for-input past its idle TTL
                       +---> session closed, task kept -> status: "parked"
                                  |
  POST /message or /resume  <-----+  (same session, relaunched with --resume)
```

Status reconciliation happens automatically: when any API call queries a task whose tmux session has ended, the server settles its status.

#### Statuses

| Status | Meaning |
|---|---|
| `running` | The tmux session is alive and the pane is changing. |
| `waiting-for-input` | Alive but quiescent — finished a turn, or sitting at a prompt. `waiting_reason` says which, see [Why a task is waiting](#why-a-task-is-waiting). |
| `completed` | The CLI exited. This is the only "the work is done" status. |
| `error` | The CLI exited non-zero (sub-agent tasks, which record an exit code), **or** the prompt never reached the agent and the [undelivered-prompt reaper](#undelivered-prompts-prompt-reaper) gave up on it (`error` carries the reason, `prompt_undelivered_reaped_at` is set). |
| `killed` | `DELETE /tasks/{id}` — somebody stopped it on purpose. |
| `parked` | The [idle-session reaper](#idle-sessions-idle-session-reaper) closed its session after it sat `waiting-for-input` past its TTL. **Neither a result nor a failure**: `task.json` and the transcript are kept, and a message or `POST /resume` reopens it. Also sets `parked_at`, `parked_reason` (the `waiting_reason` it was parked on) and `parked_idle_s`. Not live (it holds no slot and has no session to attach to) and not terminal (it fires no completion hook, and its worktree is kept). |
| `terminated` | **The pod restarted and wiped the tmux session before the task finished** (#792). Also sets `terminated_at` and `termination_reason: "pod_restart"`, and the completion hook carries both. |

`terminated` exists because a dead tmux session is ambiguous: the CLI may have
exited, or the pod may have gone down and taken every session with it. Each
task records the pod boot that launched it (`boot_id`), so a task found dead by
a *different* boot is reported as wiped rather than finished. Orchestrators
should treat it as "this work did not happen" — see
[Surviving pod restarts](#surviving-pod-restarts).

The inference is conservative in one direction on purpose: when the boot is
unknowable (an older task.json with no stamp, an unreadable `/tmp`), the status
falls back to `completed`. A false `terminated` would make an orchestrator redo
work that was actually finished.

#### Why a task is waiting

While `status` is `waiting-for-input`, list and detail responses and `task.json`
carry `waiting_reason`. The field is absent in every other status. The status
string itself never changes, so a client that ignores this field behaves as it
always has.

| `waiting_reason` | Meaning |
|---|---|
| `trust_dialog` | Parked on Claude Code's folder-trust dialog (`stalled_at_trust_dialog`). |
| `undelivered` | The first prompt never reached the agent (`prompt_delivered: false`). |
| `question` | A prompt the agent is blocked on was detected on screen (`parse_screen_prompt`). |
| `idle` | None of the above: the turn ended and no question was detected. |

Reasons apply in that order, first match wins. `question`, `trust_dialog` and
`undelivered` need a person.

**`idle` does not mean done.** Detection only recognises Claude Code's numbered
menus and `(y/n)` markers, so an agent that asks something in plain prose, or
any prompt another assistant draws differently, reads as `idle`. Treat it as "no
question detected". An absent reason on a waiting task (not reconciled yet)
should be treated as needing a person.

The value is recorded when the task enters waiting and re-checked on each
reconcile against the screen already captured for it, so a trust stall or
delivery result recorded after entry updates it without a status change. That
update publishes no `task.status` event; clients see it on their next fetch.
Notifications are unaffected: every `waiting-for-input` entry still notifies,
whatever the reason.

`GET /api/missioncontrol/queue` carries the same value as `waiting_reason` on
waiting Build and sub-agent cards, and `pulse.needs_you` is the subset of
`pulse.waiting` whose reason is not `idle`.

### Undelivered prompts (prompt reaper)

A task whose first prompt never reached the agent (`prompt_delivered: false`)
sits at `waiting-for-input` forever: it cannot finish, so it can never free its
slot, and enough of them make every `POST /tasks` a `429` (#813). The server
runs a background reaper that, for each task that is **idle at
`waiting-for-input` with `prompt_delivered: false`**:

1. re-delivers the prompt, up to `KC_PROMPT_REAP_RETRIES` times, spaced
   `KC_PROMPT_REAP_RETRY_GAP_S` apart (a successful re-delivery sets
   `prompt_delivered: true` and `prompt_redelivered_at`);
2. after the last attempt fails, sets `status: "error"`, kills the tmux session
   (freeing the slot), and fires the `response_url` hook once.

It decides only from `task.json`, never from what is on the screen — an empty
composer shows greyed suggestion text that looks like typed content. A task
with no `prompt_delivered` field (delivery still in flight, or created by an
older server) is never touched, nor is one that delivered its prompt and then
finished its work, nor one that has accepted a `POST /tasks/{id}/message`
follow-up (someone is driving it).

| Variable | Default | Meaning |
|---|---|---|
| `KC_PROMPT_REAPER` | `1` | `0` / `false` / `off` / `no` disables the reaper. |
| `KC_PROMPT_REAPER_INTERVAL_S` | `30` | Seconds between passes (min 5). |
| `KC_PROMPT_REAP_GRACE_S` | `120` | Idle time before the reaper acts. |
| `KC_PROMPT_REAP_RETRIES` | `3` | Re-delivery attempts before failing the task. |
| `KC_PROMPT_REAP_RETRY_GAP_S` | `60` | Minimum seconds between attempts. |

### Idle sessions (idle-session reaper)

A task that finished its turn parks on `waiting-for-input` with its REPL — about
450 MB — still open, often for hours (#928). It no longer counts against
`KC_MAX_TASKS`, but it still holds memory. A background reaper closes such a
session once it has been idle past its TTL and marks the task `parked`:

| `waiting_reason` | TTL | Variable |
|---|---|---|
| `idle` | 30 min | `KC_IDLE_SESSION_TTL_S` (default `1800`) |
| `question` | 6 h | `KC_IDLE_QUESTION_TTL_S` (default `21600`) |
| `trust_dialog`, `undelivered` | never | Settled by the [prompt reaper](#undelivered-prompts-prompt-reaper). |

`0` turns that half off; both `0` turns the reaper off. A question is closed too,
only later: it survives in the transcript and is still there on resume. A
parked question stays in the Feed as waiting on you.

"Idle since" is the latest of `last_activity_at` (when the screen last changed),
the last follow-up's `sent_at` and `resumed_at`. The decision comes from
`task.json` only, never from the screen. Two further checks can only keep a
session open, never close one:

- **Unsaved work.** If the task's folder is in a git repository with
  uncommitted or untracked changes, or a checked-out commit that no remote has
  (a repository with no remote counts), it is kept. So is any folder git cannot
  answer for.
- **Someone attached.** A session with a tmux client attached (the dashboard's
  Session tab, an SSH `tmux attach`) is kept.

Never parked: non-Claude assistants and Claude tasks without a recorded
session id (closing them would lose their context for good), terminal tasks,
and board-bound Builds (a board run's worker context cannot be re-issued).

Parking writes the status before it kills the session, publishes a
`task.status` event, posts a Feed item and snapshots the worktree. Resuming
relaunches the same session in place; see [Resume a Parked Task](#resume-a-parked-task).

| Variable | Default | Meaning |
|---|---|---|
| `KC_IDLE_SESSION_TTL_S` | `1800` | Idle seconds before a `waiting_reason: idle` session is closed. `0` = never. |
| `KC_IDLE_QUESTION_TTL_S` | `21600` | The same for `waiting_reason: question`. `0` = never. |
| `KC_IDLE_REAPER_INTERVAL_S` | `60` | Seconds between passes (min 10). |

### Surviving pod restarts

Pods restart — resource pressure, node recycling, maintenance. A task is one
prompt run to completion, so a restart before its final push loses everything
it had not committed, and its report never arrives. The habits that matter,
learned the hard way over a 20-agent run (#792):

**Tell every task to commit and push the moment its code compiles**, long
before it has evidence or a finished PR. A pushed branch survives a restart; a
worktree may not. This is the single highest-value instruction you can put in a
task prompt:

```
Commit and push your branch as soon as your change compiles — before you
validate, gather evidence or open a PR. Push early, push often.
```

**Never have a task background a long job and then wait for it.** The session
ends when the prompt ends, which kills the job. Foreground `timeout N …` is the
only reliable shape.

**Poll for `terminated` and relaunch, rather than trusting a clean sweep.** If
every live task goes terminal in the same minute, that is a restart, not a
batch of successes:

```bash
curl -s -H "Authorization: Bearer $TOKEN" localhost:6080/api/claude/tasks \
  | jq -r '.tasks[] | select(.status == "terminated") | .task_id'
```

For each one, commit whatever its worktree holds as an explicitly-labelled
unvalidated checkpoint, push it, then launch a short "finish line" task
(rebase, validate once, open the PR) against that branch. That recovers most
of the work; a restart is cheap to survive and expensive to mistake for
success.

### Concurrency

Multiple tasks can run simultaneously; each runs in its own tmux session. They
share the pod's CPU, memory and Claude authentication, so `POST /tasks` (and a
resume) is refused with `429` once `KC_MAX_TASKS` tasks are **busy** (#98).

Only busy tasks count (#928): a session whose `task.json` status is
`waiting-for-input` (or already terminal) holds no slot, so finished work left
open never blocks a new task. A session with no readable `task.json` counts as
busy. Idle sessions are bounded by the [idle-session
reaper](#idle-sessions-idle-session-reaper) instead.

```json
{"error": "concurrent task limit reached (12/12 busy, 5 idle not counted); wait for a task to finish or raise KC_MAX_TASKS",
 "code": "at_capacity", "busy": 12, "idle": 5, "max_tasks": 12}
```

| Variable | Default | Meaning |
|---|---|---|
| `KC_MAX_TASKS` | from memory | Busy tasks allowed at once. Set it to a positive integer to override the memory-derived default. |
| `KC_TASK_MEMORY_MB` | `512` | Memory budgeted per busy task when deriving the default. |

The default follows the container's memory limit (cgroup v2 `memory.max`, or
v1 `memory.limit_in_bytes`), because the cap is a memory guard first: 2 GiB is
kept back for the dashboard, VS Code and the browser, then one busy task per
`KC_TASK_MEMORY_MB`, clamped to 4–20. With no readable limit it is 15.

| Memory limit | Default `KC_MAX_TASKS` |
|---|---|
| 4 GiB | 4 |
| 8 GiB | 12 |
| 16 GiB or more | 20 |
| none / unreadable | 15 |

The server logs the value it chose, and where it came from, at startup
(`[tasks] KC_MAX_TASKS=…`).

Sub-agents spawned through the orchestrator MCP have their own cap,
`KC_MAX_SUBAGENTS`.

## Troubleshooting

### Common Issues

**401 Unauthorized**

- Verify your bearer token is correct: `curl https://{host}/oauth/api/claude/auth/token` (from browser).
- Check that the token file exists inside the pod: `cat /home/dev/.claude-tasks/.api-token`.
- If the token was regenerated, update it in all services that use it.

**Task stays in "running" but nothing is happening**

- Attach to the tmux session to see what Claude is doing: `tmux attach -t claude-{task_id}`.
- Claude may be waiting for permission approval -- attach and approve or deny.
- Verify Claude Code is authenticated:
  - **API key method:** `echo $ANTHROPIC_API_KEY` (should not be empty).
  - **OAuth method:** `claude` should start without a login prompt. If it prompts for login, the OAuth token has expired -- re-authenticate.
- Check if Claude Code is installed: `which claude`.

**Task immediately shows "error" status**

- The tmux session failed to start. Check the `error` field in the task response.
- Common cause: a tmux session with the same name already exists.

**"prompt is required" error**

- Ensure you are sending `Content-Type: application/json` and the body contains a `prompt` field.
- The prompt must be a non-empty string after trimming whitespace.

**Can't clone private repos**

- Verify GitHub App credentials are configured: check for `GITHUB_APP_ID` env var in the pod.
- Run the token refresh manually: `python3 /github-app/github-app-token.py --once`.
  This still works from a workspace shell after a permissions change, but it no
  longer mints locally — the `ide` container has no private key. It drops a
  request on the PVC, the `github-app-token` sidecar mints, and the command
  blocks until it acks (or reports a timeout). If it times out, read the
  sidecar's log: `kubectl logs <pod> -n <ns> -c github-app-token`.
- Check that the GitHub App has the correct repository permissions.

**OAuth token expired**

- Shell into the pod and re-authenticate: `make shell-{user}` then run `claude`.
- Complete the device-code flow in your browser.
- Credentials are saved on the PVC and persist until they expire again.

### Inspecting Tasks Inside the Pod

```bash
# SSH or exec into the pod
kubectl exec -it $(kubectl get pod -n coder -l app=ws-{user} -o name) -n coder -- bash

# List all tasks
ls -la /home/dev/.claude-tasks/

# Check a specific task's metadata
cat /home/dev/.claude-tasks/{task_id}/task.json | jq .

# List active tmux sessions
tmux list-sessions

# Attach to a running task's tmux session
tmux attach -t claude-{task_id}

# Check the bearer token
cat /home/dev/.claude-tasks/.api-token
```

### Server Logs

The Python server (`server.py`) runs in the foreground inside the pod. Its logs are part of the container's stdout. If the server crashes, the monitoring loop in the deployment's entrypoint script restarts it automatically every 30 seconds.

```bash
kubectl logs $(kubectl get pod -n coder -l app=ws-{user} -o name) -n coder -c ide
```

## Completion hooks (`response_url`)

When `response_url` is supplied on task creation, the server POSTs the task's
terminal state to that URL once it transitions out of `running`. The body is JSON
(`termination_reason` is `"pod_restart"` when `status` is `terminated`, and
`null` otherwise):

```json
{
  "task_id": "1707000000-a1b2c3d4",
  "status": "completed",
  "prompt": "...",
  "workdir": "/home/dev/myproject",
  "source": "webhook:gh-pr",
  "created_at": 1707000000.123,
  "finished_at": 1707000045.678,
  "termination_reason": null,
  "output": "<last 200 lines of tmux pane>"
}
```

If `response_secret` was set, the request carries an HMAC-SHA256 digest of the
body in `X-Kube-Coder-Signature-256: sha256=<hex>` — verify it the same way
you'd verify a GitHub webhook.

**Delivery semantics**: at-most-once. `hook_fired_at` is set under the
task-meta lock before firing, so a second reconcile won't re-send. Network
failures are logged to the pod's stderr but not retried — if you need
at-least-once delivery, queue at your side.

**URL constraints**: scheme must be `http` or `https`; other schemes
(`file://`, `gopher://`, `ftp://`, `javascript:`) are rejected at create time.

## Webhooks API

Inbound HTTP triggers that spawn a Claude task. Full end-user walkthrough is in the
[Triggers section of README.md](../README.md#triggers-webhooks--crons--completion-hooks);
this is the API reference.

### Create

**`POST /oauth/api/webhooks`** (OAuth or bearer)

```json
{
  "id": "github-pr-review",
  "prompt_template": "Review {{ payload.pull_request.html_url }}",
  "workdir": "/home/dev/myproject",
  "interpolate_mode": "interpolate",
  "provider": "github",
  "response_url": "https://...",
  "response_secret": "..."
}
```

| Field | Required | Notes |
|---|---|---|
| `id` | yes | `[a-zA-Z0-9_-]{1,64}` |
| `prompt_template` | yes | Supports `{{ payload.path.to.field }}` |
| `interpolate_mode` | no | `attach` (default, safe) or `interpolate` |
| `provider` | no | `generic` (default), `github`, `slack`, `stripe` |
| `signature_header` | no | Per-provider default if omitted |
| `signature_algo` | no | `sha256` (default) or `sha1` (generic/github only) |
| `hmac_secret` | no | Auto-minted on create if absent; returned **once** as `hmac_secret_once` |
| `workdir` | no | Defaults to `/home/dev` |
| `response_url` / `response_secret` | no | Forwarded to the spawned task |

### Other endpoints

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/oauth/api/webhooks` | List (secrets stripped) |
| `GET` | `/oauth/api/webhooks/{id}` | Get one |
| `DELETE` | `/oauth/api/webhooks/{id}` | Delete |
| `POST` | `/oauth/api/webhooks/{id}/test` | Fire as if a real call arrived; bypasses HMAC. Body: `{"payload": {...}}` |
| `POST` | `/api/webhooks/{id}` | **Inbound receiver** — HMAC-authed, no OAuth. Per-provider signature scheme. |
| `GET` | `/oauth/api/webhooks/{id}/runs` | Run history, newest first. `?limit=` (default 50, max 200) `&offset=` |
| `GET` | `/oauth/api/crons/{id}/runs` | Same, for a cron |
| `GET` | `/oauth/api/page-watches/{id}/runs` | Same, for a page watch |

The receiver returns:
- `202` with `{task_id, webhook_id, status}` on success
- `404` for both unknown id and bad signature (identical response to avoid id-enumeration)
- `409` for a replay (identical signed body within the 5-minute window)
- `413` for payloads >1 MiB

Every one of those outcomes — including the deliberately vague `404` — is
recorded in the webhook's run ledger, which is the only place that
distinguishes "bad signature" from "unknown id". A `runs` response is
`{runs, total, limit, offset}`; each entry carries `ts`, `type`,
`trigger_id`, `outcome` (`spawned` / `skipped` / `rejected` / `error`), and,
where they apply, `reason`, `task_id`, `error`, `source_ip`,
`forwarded_for`, `signature_verified`, `provider` and `manual`. Payloads and
rendered prompts are deliberately absent — follow `task_id` for those. The
ledger is byte-capped per trigger, so `total` counts what is still on disk
rather than every fire since the beginning.

**Permissions.** Nobody watches a webhook task's terminal, so a signed fire
and a fire from the Test button launch the CLI with its skip-permissions flag
(see `auto_approve` above); otherwise a permission prompt would stall the task
forever. An unsigned webhook (`KC_ALLOW_UNSIGNED_WEBHOOKS=1` with no
`hmac_secret`) keeps the prompts, because anyone who can reach its URL can fire
it. A signature proves who sent the call, not that its payload is safe: text in
a PR or issue body still reaches an agent that will not ask before acting, so
only point a webhook at senders whose content you trust.

### Provider signature reference

| Provider | Header(s) read | Signed string |
|---|---|---|
| `generic` / `github` | `X-Hub-Signature-256` (or custom) | `body` |
| `slack` | `X-Slack-Signature`, `X-Slack-Request-Timestamp` | `v0:<ts>:<body>` |
| `stripe` | `Stripe-Signature` (parses `t=` + `v1=…`) | `<ts>.<body>` |

Slack and Stripe also require the timestamp to be within ±5 minutes of the
pod clock.

## Crons API

Scheduled triggers backed by a Kubernetes `CronJob` named
`cron-<user>-<id>`. Each cron has a `fire_token`, stored under the key
`cron-<user>-<id>` in the workspace's one trigger-token Secret
(`ws-<user>-trigger-tokens`, shared with page watches) and mounted from there
into the cron-fire pod; the receiver checks it constant-time. That Secret
and the user's own `ws-<user>-secrets` are the only ones the workspace's
ServiceAccount can read (see SECURITY.md).

### Create

**`POST /oauth/api/crons`** (OAuth or bearer)

```json
{
  "id": "daily-status",
  "schedule": "0 9 * * 1-5",
  "timezone": "America/Los_Angeles",
  "prompt_template": "Summarize yesterdays git activity",
  "workdir": "/home/dev",
  "payload": {"team": "platform"},
  "interpolate_mode": "attach",
  "response_url": "https://hooks.slack.com/..."
}
```

| Field | Required | Notes |
|---|---|---|
| `id` | yes | `[a-z0-9-]{1,40}` (k8s name constraint) |
| `schedule` | yes | 5-field cron (`0 9 * * *`) or `@daily`/`@hourly`/etc. Strictly validated (`[0-9*/,-]+` per field) before YAML-templating into the CronJob. |
| `timezone` | no | IANA name; strictly validated (`[A-Za-z0-9_/+\-]+`). Default `UTC`. |
| `prompt_template` | yes | Same templating as webhooks |
| `payload` | no | Static JSON object/array; populates `{{ payload.x.y }}` in the template |
| `interpolate_mode` | no | `attach` or `interpolate` |
| `suspended` | no | Create suspended (default false) |
| `response_url` / `response_secret` | no | Forwarded to the spawned task |

The auto-minted `fire_token` is **not** returned in the response; you'd only
need it directly if hand-editing the CronJob.

A cron-fired task launches the CLI with its skip-permissions flag (see
`auto_approve` above): it runs on your schedule, authenticated by its
`fire_token`, and nobody is watching its terminal to answer a prompt.

### Other endpoints

| Method | Endpoint | Description |
|---|---|---|
| `GET` | `/oauth/api/crons` | List with k8s status (`k8s_suspended`, `k8s_last_schedule_time`, `k8s_active`) |
| `GET` | `/oauth/api/crons/{id}` | Get one + k8s status |
| `DELETE` | `/oauth/api/crons/{id}` | Delete config and CronJob, and drop its token from the trigger-token Secret |
| `POST` | `/oauth/api/crons/{id}/suspend` | `spec.suspend: true` on the CronJob |
| `POST` | `/oauth/api/crons/{id}/resume` | `spec.suspend: false` |
| `POST` | `/oauth/api/crons/{id}/run` | `kubectl create job --from=cronjob/...` — fires once immediately |
| `POST` | `/oauth/api/crons/{id}/rotate-token` | Mint new `fire_token`, write it to the trigger-token Secret; returns it once as `fire_token_once` |
| `POST` | `/api/triggers/cron-fire/{id}` | **Internal receiver** — called by the cron pod's curl. Bearer = `fire_token`. |


## Completed Build publishing (#710)

All routes require task API authentication. Mutations also enforce read-only mode.

| Method and suffix under `/api/claude/tasks/{id}/publish` | Contract |
| --- | --- |
| `GET /` | Eligibility, preparation, saved draft, operation and verified PR. No model call. |
| `POST /prepare` | Optional `{destination: {remote, base_repo, base_branch}}`; asynchronous snapshot and description generation; returns 202. |
| `GET /diff?preparation_id=?&file=?` | Diff from the immutable prepared tree; includes a truncation flag. |
| `POST /draft` or `PATCH /draft` | `{preparation_id, draft_revision, title, body, draft}`; optimistic revision check; returns new revision. |
| `POST /` | `{preparation_id, fingerprint, draft_revision, idempotency_key}`; durable enqueue; returns 202. |
| `POST /{operation_id}/retry` | Resume the recorded operation; reconcile external effects first. |

Errors include `code` and readable `error`. A 409 can mean stale review, concurrent draft edit, changed owner, live writer, divergence or recovery required. No publishing endpoint force-pushes, merges, or authorizes unreviewed changes. A failed operation that already owns a commit must be recovered before creating another operation. After a failure before commit creation, a refreshed review may replace it.

See [Push & Open PR](in-app/build-publishing.md) for the user flow and limitations.

## Pull request status

`GET /api/pulls/{owner}/{repo}/{number}` returns one pull request the way every client shows it: its state, one label, the check counts, each check, the review state and whether GitHub allows the merge. It requires task API authentication. The unauthenticated demo mode is refused, because the read uses the workspace's GitHub login.

| Field | Meaning |
| --- | --- |
| `state`, `draft` | `open`, `closed` or `merged`. |
| `label`, `label_text` | One of `merged`, `closed`, `draft`, `conflicts`, `checks_failing`, `checks_unknown`, `running`, `review_needed`, `blocked`, `checking`, `ready`, `no_checks`, and its words. The first that applies wins, in that order. `checks_unknown` means not every check could be read: GitHub refused part of the answer (for example a token without the Checks permission), or there are more checks than one page (`truncated`). A check nobody saw may have failed, so clients must treat `checks_unknown` like any other label that is not `ready` or `no_checks` and ask before merging. `checking` means GitHub has not worked out yet whether it can merge (`merge.can_merge` is `null`); it is never `ready`. |
| `summary` | Check counts in words, for example `5 passed, 1 failed`. Empty when there are no checks. |
| `note` | The one thing in the way of merging, or empty. |
| `checks` | `passed`, `failed`, `running`, `skipped`, `total`, `truncated`, and `items` (`id`, `name`, `state`, `url`), failed first. A check's `url` is set by whoever reports the check, so it is passed on only when it is an absolute `http://` or `https://` address; anything else is `null`. |
| `review` | `approved`, `changes_requested`, `required` or `none`. |
| `merge` | `can_merge` is GitHub's own answer (`null` while GitHub is still working it out), with `reason` and `text`. A failed check that is not required does not stop a merge. |
| `stale`, `error` | When GitHub cannot be reached, the last good answer is sent again with `stale: true` and an `error` of `{code, message, action}`. `error` is also set, with `checks_denied`, when the pull request could be read but its checks could not. |

The answer is cached for 15 seconds per pull request (`KC_PULL_STATUS_TTL`); `?fresh=1` skips the cache, at most once every 10 seconds per pull request (`KC_PULL_FRESH_MIN`). A failure is `{error, code, action}`: `404 not_found`, `400 invalid`, and `502` for anything on GitHub's side (`auth_required`, `permission_denied`, `rate_limited`, `github_unavailable`). GitHub trouble is never sent as 401, which clients read as an expired KubeCoder session.

`not_found` is final: the repository was read and has no such pull request, so clients stop polling. A repository that does not resolve at all is `permission_denied`, not `not_found`, because GitHub answers a repository the login cannot see exactly like one that does not exist; clients keep polling (with a backoff) and offer to open it on GitHub.

The token behind these reads also publishes Builds and reads GitHub Issues boards, so a failure is remembered. After `rate_limited`, `github_unavailable` or `permission_denied`, GitHub is not asked again about that pull request until a backoff has passed: the `Retry-After` or rate-limit reset GitHub sent (at most 15 minutes), otherwise 60 seconds for a rate limit, 30 for an outage and 60 for a refusal, doubling while failures repeat (at most 5 minutes). Meanwhile every poll, `?fresh=1` included, gets the last good answer marked `stale`, or the same failure when there is none.

### Pull request list

`GET /api/pulls` returns the open pull requests for the Pull requests page, already labelled and grouped. `?scope=ours` (the default) lists the ones a Build or a Factory item opened. `?scope=all` lists every open pull request of those repositories and of the repositories the projects point at. Any other scope is `400 invalid`.

| Field | Meaning |
| --- | --- |
| `groups` | In display order: `needs_you`, `running`, `ready`, `draft`, each with `id`, `title` and `pulls`. A group with nothing in it is left out. A pull request whose checks could not all be read (`checks_unknown`) is under `needs_you`, and one GitHub is still `checking` under `running`; neither is ever under `ready`. |
| `groups[].pulls[]` | The same fields as one pull request, with check counts but no `checks.items`, plus `origin`. |
| `origin` | Where KubeCoder opened it: `{kind: "build", task_id, title}` or `{kind: "factory", board_id, item_id, title}`. `null` for a pull request KubeCoder did not open. `task_id` is empty when that Build was deleted. |
| `total`, `more` | How many are listed, and how many further open ones GitHub has that are not. Under `all` a repository lists its 20 most recently updated. Under `ours` a pull request already stored as merged or closed is not read; the rest are read newest first, 20 a request, until 20 open ones are found or 3 requests were made, and `more` counts only the ones not read, which may still be open. |
| `repos`, `more_by_repo` | The repositories that answered, and `more` for each of them. At most 8 are read. |
| `stale`, `error` | As for one pull request. When one repository cannot be read, the others are still listed and `error` says why, naming the repository when GitHub refused it. A repository that only a project points at and that GitHub does not show to this login is skipped without an error: the project may be on another git host. |

The list costs one GitHub request per repository and is cached for 30 seconds per repository (`KC_PULL_LIST_TTL`). `?fresh=1` and the backoff after a failure work per repository, exactly as for one pull request.

### Inside one pull request

Three reads under `/api/pulls/{owner}/{repo}/{number}`, each one GitHub request, cached for 30 seconds (`KC_PULL_LIST_TTL`), with `?fresh=1` and the backoff after a failure as for one pull request. They only read.

| Path | Returns |
| --- | --- |
| `GET .../checks/{id}/log` | Why a check failed: `step` (the command of the step that failed, or `""`) and `excerpt`, at most about 100 lines. `id` is the check's `id` from the pull request's `checks.items`. The excerpt is the lines where the test runner names what failed, not the end of the log, which is clean-up noise. |
| `GET .../files` | `files`, each with `path`, `status` (GitHub's word: `added`, `modified`, `removed`, `renamed`), `additions`, `deletions`, `patch` and `patch_cut`; and `truncated` when more than 100 files changed. A diff is cut at 400 lines. A binary or very large file has an empty `patch`. |
| `GET .../comments` | `description` (plain text), `description_html` and `description_truncated`, `comments` oldest first (`author`, `text`, `html`, `truncated`, `note`, `at`, `url`), and `more` for older ones that were not read. A review's verdict is in `note` (`Approved`, `Asked for changes`). A review with only comments on lines of code is left out. `description` and `text` are plain text with long gaps closed; `description_html` and `html` are GitHub's own rendering of the same words. Each is cut at 60,000 characters for the description and 20,000 for a comment; `description_truncated` / `truncated` is `true` when the end was left out, and the whole text is then only on GitHub. Anyone may have written it: sanitise the HTML before showing it. |

### Fix with agent

`GET /api/pulls/{owner}/{repo}/{number}/fix` answers who can fix the failing checks and what to tell them. It only reads: the caller sends `message` through the route the target already has, so that route's own checks apply.

```json
{
  "target": {"kind": "build", "task_id": "20261223-101500-ab12"},
  "reason": "",
  "message": "Fix the failing checks on pull request #42: Add dark mode\n\nFailing: unit tests\n..."
}
```

| `target.kind` | Other fields | Send `message` with |
| --- | --- | --- |
| `factory` | `board_id`, `item_id` | `POST /api/boards/{board_id}/staged/{item_id}/send-back` as `note`, with a new `approval_id` |
| `build` | `task_id` | `POST /api/claude/tasks/{task_id}/message` as `prompt` |
| `new_build` | `workdir`, `isolate`, `worktree_slug` (for display) | `POST /api/pulls/{owner}/{repo}/{number}/fix/build` with `{"message": "..."}` |

`target` is `null` when there is nowhere to send it, and `reason` is one short line saying why: no check is failing, the pull request was not opened here, its Factory card is still being worked on or was already decided, its Build or folder is gone, or its Build had no worktree of its own. `message` names the failed checks and quotes the end of the first one's log excerpt inside a code fence, labelled as untrusted CI output; control characters, escape sequences and invisible Unicode are taken out first. A log that cannot be read leaves the quote out.

`POST .../fix/build` starts the new Build. Only `message` comes from the request. The target is worked out again on the server, and the folder (the same worktree), assistant, model, effort, project and parent come from the Build that opened the pull request. The new Build publishes against the pull request's base branch, so publishing updates that pull request instead of opening a second one. It takes the same lock as Continue: while a Continue or another fix of that Build is starting, the answer is `409 busy`. `201 {"task_id": "..."}` on success. `409 fix_unavailable`, with `reason`'s wording as `error`, when the target is no longer a new Build (for example the first Send already started one); other refusals are Continue's (`429 at_capacity`, `409 folder_in_use`, `422 agent_not_ready`, `500 launch_failed`).

### Run checks again and merge

The only two routes under `/api/pulls` that change anything on GitHub. Both are refused on a read-only workspace, and both answer `{"pull": {...}}`: the pull request as GitHub has it after the change (`null` when the change went through and only that read failed).

| Path | Body | Does |
| --- | --- | --- |
| `POST .../rerun` | none | Starts the failed jobs again in every GitHub Actions run that has a failed check. Every run is tried, and the answer adds `started` and `total`: when GitHub refuses some runs but not all, `started` is less than `total`. `409 rerun_unavailable` when no failed check belongs to GitHub Actions; `409 rerun_refused` or `502 action_denied` when GitHub started none. |
| `POST .../merge` | `{"head_sha": "...", "method": "squash"}` | Merges with `squash`, `merge` or `rebase`. `head_sha` is the pull request's `head_sha` as last read: if the head has moved the answer is `409 stale` and nothing is merged. |

Both are refused with `403 not_workspace_repo` unless the repository is one a project points at or KubeCoder opened the pull request. Failures use the same `{error, code, action}` shape: `409 draft` (a draft is never marked ready to merge it), `409 pr_closed`, `409 merge_conflict` (GitHub refused, for example a required check), `502 action_denied` (the GitHub login may not do it), `403 human_required` (the workspace asks for a signed-in person before a merge, as it does for a Factory merge, and the caller is not one).

A check with no log on GitHub (a job that never started, not a GitHub Actions job, or an expired log), or whose log GitHub refuses to this login, answers with GitHub's own failure notes on the check as `excerpt` and `step` `''`; with no notes either it is `404 log_unavailable` (or the refusal). The step shown is the one with the last `##[error]` before post-job clean-up, so a step allowed to fail earlier is not mistaken for the one that failed the job. A log over 8 MiB is `404 log_too_long`: its end, where the failure is, would be the part left out. The log is downloaded from the link GitHub hands out, without the workspace's token.

## Usage limits

`GET /api/usage-limits` answers the Usage page (#1164): how much of each provider account's limit is used, and when it resets. It requires task API authentication; the unauthenticated read-only demo gets made-up numbers, and no credential is read or provider asked. Nothing in the answer is a token or a key.

```bash
curl -H "Authorization: Bearer $TOKEN" localhost:6080/api/usage-limits
curl -H "Authorization: Bearer $TOKEN" 'localhost:6080/api/usage-limits?refresh=1'
```

The answer is `{providers, checked_at, refresh_in, spend_days}`. `providers` has one entry for each of `claude`, `anthropic_api`, `codex`, `openrouter`, `deepseek` and `gemini`, always in that order; clients sort them for display.

| Field | Meaning |
| --- | --- |
| `provider`, `label` | Which account, and its name for display. |
| `state` | `ok`; `not_connected` (no sign-in or key here); `unsupported` (connected, but the provider has no usage API for this kind of account); `stale` (a sign-in that must be renewed first, which KubeCoder never does itself, or Codex numbers from before every window reset); `error` (the provider did not answer, was busy, or refused); `pending` (another request is reading this provider right now and there is no earlier answer; the next read has one). |
| `plan` | The plan, when the provider says (`Max 5x`, `Plus`, `Pay as you go`), else `null`. |
| `windows[]` | `name` (`5-hour`, `Weekly`, `Key limit`, …), `scope` (`all models`, `Opus`, …), `used_percent` (may exceed 100; `null` when not reported), `resets_at` (ISO 8601 or `null`), `window_minutes`, `locked` (the provider says agents on the account are stopped), `note` (why there is no number, for example `No active session`). |
| `balances[]` | For credit providers: `label`, `kind` (`remaining`: `amount` left of `limit`; `used`: `amount` spent of `limit`), `amount`, `limit`, `currency`. |
| `own_spend` | KubeCoder's own estimate for the Builds and chats it ran on this account in the last `days` days: `{usd, tokens, days}`. `null` when it measured nothing. |
| `source`, `as_of` | Where the numbers came from: `provider`, `last_run` (Codex's own record of its last run, taken at `as_of`) or `kubecoder`. |
| `message` | One short fixed sentence for the card. Never the provider's own text. |
| `locked` | Some window is full or locked. |
| `in_use` | An assistant on this account ran a Build or chat in the last `spend_days` days. Always `false` when not connected. Claude (and LibreFang) runs count on one card only: `anthropic_api` when `ANTHROPIC_API_KEY` is set, else `claude`. |
| `console_url` | The provider's own usage page. |
| `checked_at` | When this provider was last asked. |

Where each provider's numbers come from:

| Provider | Source |
| --- | --- |
| `claude` | `GET https://api.anthropic.com/api/oauth/usage` with the Claude Code sign-in from `/home/dev/.claude/.credentials.json` (`KC_USAGE_CLAUDE_CREDS`). The endpoint is undocumented, so only `five_hour`, `seven_day`, `seven_day_opus`, `seven_day_sonnet` and `extra_usage` are read; every other key is ignored, and a missing or renamed field is "not reported", never an error. An expired access token is `stale` and nothing is sent. |
| `codex` | The `rate_limits` of the last `token_count` event in the newest rollout files under `$CODEX_HOME/sessions/` (default `/home/dev/.codex`). No request is made. |
| `openrouter` | `GET https://openrouter.ai/api/v1/key` and `GET /api/v1/credits` with `OPENROUTER_API_KEY`. |
| `deepseek` | `GET https://api.deepseek.com/user/balance` with `DEEPSEEK_API_KEY`. |
| `anthropic_api`, `gemini` | No usage API: `unsupported` when `ANTHROPIC_API_KEY` or `GEMINI_API_KEY` is set. |

Keys come from **Settings → Provider keys**, else the pod environment. Each provider's answer is cached for 5 minutes (`KC_USAGE_TTL`), a failure for 1 minute, or longer when the provider sent `Retry-After` (at most 15 minutes). `?refresh=1` re-reads only the providers asked at least a minute ago (`KC_USAGE_REFRESH_MIN`); `refresh_in` says how many seconds until a refresh would re-read any. Each request times out after 5 seconds, and the providers are read side by side against one shared deadline of 15 seconds: a provider still reading past it is answered with its last entry, or as `error`, without holding up the rest. A request that arrives while another is reading the same provider gets that provider's last entry, or `pending`, at once. The route always answers 200 once authenticated: a missing credential file is `not_connected`, never a 500.
