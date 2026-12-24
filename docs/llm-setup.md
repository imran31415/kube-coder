# LLM setup

How the three assistants are wired up, what each one is for, and how to
configure the GPU droplet for the open-source path.

## The assistants

Each kube-coder workspace exposes a set of assistant options in the
dashboard's New Task dropdown. They all share the same task lifecycle
(tmux session, JSONL output, memory injection, dashboard rendering); they
differ only in which CLI/process runs inside the pane and which model
backs it.

| Id                     | Label             | Backed by                              | Use it for                                          |
| ---------------------- | ----------------- | -------------------------------------- | --------------------------------------------------- |
| `claude`               | Claude Code       | Anthropic API (`claude` CLI in pod)    | Default. Full agentic work.                         |
| `antigravity`          | Antigravity       | Google's `agy` CLI → Gemini 4 Neon     | Google's agent loop on Gemini models.               |
| `opencode-openrouter`  | OpenRouter        | `opencode` CLI → OpenRouter            | Claude-class behaviour without Anthropic billing.   |
| `opencode-deepseek`    | DeepSeek          | `opencode` CLI → DeepSeek API          | OpenCode's agent loop, answered by a DeepSeek model. |
| `deepseek-harness`     | DeepSeek Harness  | `dsh` CLI over ACP → DeepSeek API      | DeepSeek's OWN agent loop. See below.               |
| `kc-harness`           | Opensource GPU    | In-pod Python loop → Ollama (or any OpenAI-compatible endpoint) | Self-hosted open models on a GPU droplet.           |

Claude Code is always available. The others appear in the dropdown when
their CLI or config is present (see each section below). Each user can choose
their own default agent in **Settings**; a new workspace starts on Claude.

## Architecture

```
                Dashboard                  Workspace pod
                ─────────                  ─────────────
   New Task   ──assistant=claude──>  tmux: claude ────────────────> Anthropic API
              ──assistant=openrouter> tmux: opencode --model … ───> OpenRouter
              ──assistant=kc-harness> tmux: python3 harness.py ──> Ollama / vLLM /
                                                                    any OpenAI-
                                                                    compatible :11434
```

Selection is per-task (recorded on the task, survives reload). The
assistant choice is mapped to a shell command by
`ClaudeTaskManager.assistant_command()` in `charts/workspace/server.py`,
and that command is what tmux starts in the new pane.

### Adding a runtime

Every runtime is one entry in **`charts/workspace/runtimes.py`** — the single
declarative catalog (#604). An id exists there and nowhere else: the dashboard
list, the orchestrator's `spawn_agent` enum, the interactive command, the
headless command and the headless-capability flag are all derived from it.

A straightforward CLI needs no code, just argv templates:

```python
'my-runtime': {
    'label': 'My Runtime',
    'model_env': 'KC_MY_MODEL',
    'model_default': 'some-model',
    'skip_permissions_flag': '--yolo',
    'launch_args': ['myrt', SKIP, ['--model', MODEL]],
    'headless_args': ['myrt', 'run', ['--model', MODEL], PROMPT],
},
```

Rules worth knowing before you write one:

- **Capabilities must be truthful.** `headless_args: None` declares "this CLI
  has no one-shot mode" (kc-harness reads stdin) and the orchestrator pastes
  into its REPL instead. It is a deliberate declaration, not a gap — and
  because capability IS the presence of the template, the two cannot drift.
- **Quoting is the renderer's job.** Placeholders (`MODEL`, `PROMPT`, `ARG`)
  are always shell-quoted; literal tokens never are. Don't hand-quote.
- **A nested list is an optional group** — `['--model', MODEL]` disappears
  entirely when no model resolves, rather than leaving a dangling flag.
- **Genuine process choreography stays a hook.** LibreFang's daemon poll is a
  declared `shell_prefix`; Claude's `--session-id` / `--resume` probe is a
  registered `launch_hook`. Register it in the catalog; don't branch inline.

`tests/runtime_command_matrix_test.py` pins the exact command string for every
runtime in every mode, and fails if a catalog entry is added without one.

## Claude Code

Path of least friction. Two auth modes:

- **OAuth** — leave `claude.apiKey` empty in values, run `claude` once in
  the pod and complete the device-code flow. Tokens persist on the PVC.
- **API key** — set `claude.apiKey` in `secrets/<user>/claude.yaml`. Wins
  over OAuth when set.

No further config needed; the `claude` CLI ships in the image.

## OpenRouter

Runs OpenCode inside the pane, pointed at OpenRouter. The dashboard
surfaces it as the `OpenRouter` option only when an OpenRouter key is
configured.

```yaml
# secrets/<user>/assistant.yaml (gitignored)
assistant:
  openrouter:
    apiKey: "sk-or-v1-…"                # https://openrouter.ai/keys
    model: "anthropic/claude-sonnet-4"  # any OpenRouter model slug
```

Wiring:

- Helm renders `OPENROUTER_API_KEY` and `KC_OPENROUTER_MODEL` env vars on
  the pod (see `charts/workspace/templates/deployment.yaml`).
- The entrypoint writes `~/.config/opencode/opencode.json`. OpenCode
  auto-discovers OpenRouter from `OPENROUTER_API_KEY` — we deliberately
  don't emit a stub provider block for it, because any incomplete
  first-class entry alongside a custom provider makes OpenCode's config
  loader silently drop the rest.
- `assistant_command('opencode-openrouter')` returns
  `opencode --model openrouter/<model>`.

## DeepSeek Harness (`dsh`)

DeepSeek's own open-source agent harness
([deepseek-ai/deepseek-harness](https://github.com/deepseek-ai/deepseek-harness)),
pre-installed in the image.

### How it differs from `opencode-deepseek`

They look similar and are not. Both talk to the DeepSeek API with the
same key, but the *agent* is different:

| | `opencode-deepseek` | `deepseek-harness` |
| --- | --- | --- |
| Agent loop | OpenCode's | DeepSeek's own |
| Tool surface | OpenCode's tools | the harness's tools |
| Failure modes | OpenCode's | the harness's |
| Model's role | answers the prompts | the harness is tuned for it |

Neither replaces the other, and enabling the key lists **both**. Pick
per task: reach for the harness when you want the loop the model's
authors built for it, and for `opencode-deepseek` when you want
OpenCode's behaviour with DeepSeek pricing.

### Enabling it

There is **no key of its own** — it reuses the DeepSeek key you already
set for `opencode-deepseek`:

```yaml
# secrets/<user>/assistant.yaml (gitignored)
assistant:
  deepseek:
    apiKey: "sk-…"          # https://platform.deepseek.com — shared by BOTH
  deepseekHarness:
    model: ""               # optional; blank => deepseek-v4-flash
    models: ""              # optional; comma-separated, replaces the switcher list
    effort: ""              # optional; low/medium/high/xhigh/max
```

The entry appears in the picker whenever the `dsh` binary resolves on
PATH. On a workspace image predating the install it is simply absent —
nothing else is affected.

Without `DEEPSEEK_API_KEY`, the entry is still listed, but marked
**"needs API key"** and not startable (#702): the picker shows the
marker, selecting it explains which variable to save and links to
**Settings → Provider API keys**, and Start build / Send stay disabled.
The API refuses it too — `POST /api/claude/tasks` and
`POST /api/hypervisor/threads` answer `400` naming the key rather than
substituting a different agent, and a webhook or cron that names it
falls back to the workspace default exactly as before.

It used to be hidden outright when the key was missing, on the reasoning
that an entry whose every turn fails with `Authentication Fails` is worse
than no entry. The reporting in #702 was that the disappearance is worse
still: the option vanished with nothing on the page saying why, so a
correct install read as a failed one and there was no way to discover
that a key was all it wanted. Listing it keeps the discovery; the launch
gates keep the original guarantee.

Saving the key in Settings makes it usable on the next picker load, with
no redeploy — `ProviderKeysManager` persists it on the PVC and
`available_assistants()` merges stored keys with the pod env.

The same applies to the OpenCode → DeepSeek entry (`opencode-deepseek`),
which shares the key and disappeared alongside it.

### Wiring

- The CLI is installed in the image under its **own Node 24** at
  `/opt/node24`, with a wrapper on PATH. It does not run on the image's
  Node 20 — `dsh@0.3.0-rc.2` requires Node `^24.22.3 || >=26.13.1`. See
  `devlaptop/Dockerfile` before bumping the pin.
- `start.sh` points `~/.dsh` at the PVC. That one directory holds the
  harness's sessions, its auto-initialized profiles and its
  anonymous-user id; on the ephemeral home it would be wiped on every
  restart and session resume would resume nothing.
- Both surfaces go through **ACP**, the Agent Client Protocol
  (`dsh --profile acp`), not the prose-only `--profile headless`. That
  is what gives the Hypervisor real streamed tool cards instead of a
  block of text. `charts/workspace/acp_bridge.py` speaks the protocol
  and re-emits it as line-delimited events.
- Hypervisor chat → `DeepseekHarnessAdapter` in `hypervisor_session.py`,
  which spawns the bridge per turn and resumes the ACP session.
- **MCP tools** are attached per SESSION, not from a config file: ACP's
  `session/new` takes the server list as a request field, which is why
  the harness is absent from `mcp_registry`'s file-based fan-out. All
  three surfaces get the curated `dashboard` + `memory` pair — the same
  two the Hypervisor pins for Claude, and not the full boot-seeded set,
  because ACP *connects* every declared server before publishing the
  session and rolls the session back if any connection fails. One slow
  npx-launched server would be a dead session, not a missing tool.
  Commands are resolved to absolute paths first: the harness rejects a
  relative one outright.
- Builds → `assistant_command('deepseek-harness')` returns the bridge in
  `--serve --format stream-json` mode: one long-lived ACP session fed
  prompt after prompt from the tmux pane. `dsh` ships no REPL we can use
  (its `tui` profile is not among the bundles the npm package installs,
  and `--profile headless` is one-shot prose).

### One behaviour difference worth knowing

**A Build with this assistant does not prompt for tool approval.** For
`claude`/`ante`, a Build you start from the Build tab keeps the CLI's
approval prompts on; only launches nobody watches (the Hypervisor's
tools, signed webhook and cron fires, board runs) use the
skip-permissions flag. ACP's permission
requests arrive as JSON-RPC calls that must be answered *inside* the
turn, and a tmux pane has no way to put that question to you and get an
answer back — an unanswered request stalls the turn forever. The bridge
therefore always approves, on both surfaces. The pod is the sandbox.

### Models and effort

The in-chat model switcher offers `deepseek-v4-flash` (default) and
`deepseek-v4-pro`. The harness also exposes an experimental vision model
which is deliberately not in the default list — set
`assistant.deepseekHarness.models` to curate your own.

Reasoning effort maps the workspace's canonical five stops onto the
harness's own `off`/`low`/`high`/`max`. `high` is the harness's default
and its documented balance point, so canonical `high` maps to it exactly
and canonical `medium` rounds **up** to it rather than down to `low`.
Nothing clamps at the top: `max` is real. `off` is never selected — if
you pick a level, you want reasoning.

## Antigravity (`antigravity`)

Runs Google's Antigravity CLI (`agy`), which is pre-installed in the image
(pinned by version and SHA-512, see `docs/SUPPLY_CHAIN.md`). It is listed
whenever the binary is present. The old `gemini` assistant, which ran
Google's `gemini` CLI, was removed; Gemini models run through Antigravity.

### Signing in

Both ways are in **Settings → Provider API keys**, and both persist on the
PVC:

- **Gemini API key.** Saved as `GEMINI_API_KEY` with the other provider keys
  and added to every agent process's environment. agy only uses a key when its
  `~/.gemini/antigravity-cli/settings.json` also says
  `"modelProvider": "gemini"` — and refuses to start when it says so without
  a key — so the server writes that setting when a key is saved, removes it
  when the key is deleted, and squares the two up at every start.
- **Sign in with Google.** Settings runs `agy acp --login` in the background,
  shows its Google link, and passes the code you paste back to it. agy keeps
  the token under `/home/dev/.gemini`. agy has no command to sign out without
  its terminal UI, so to disconnect: open the terminal, run `agy`, type
  `/logout`.

A saved API key takes precedence over the Google sign-in. A turn without a
working credential fails at once with **Authentication required**.

### Chat

The Hypervisor adapter runs one headless turn per message:

```
agy -p <message> --output-format stream-json --dangerously-skip-permissions \
    --model <model> --effort <level> [--conversation <id>]
```

It reads agy's `init` / `step_update` / `result` events: text arrives as
`text_delta` fragments and is shown per reply, each `tool` step becomes a tool
card, and the `result` event's `usage` is recorded as the turn's tokens (fresh
input is `input_tokens - cache_read_tokens`, since Gemini counts the cached
prefix inside the input). The conversation id from the first turn is passed
back with `--conversation`, so later messages remember earlier ones. stdin is
an empty, closed pipe: signed out, agy then fails immediately instead of
waiting a minute for a pasted code.

### Models and effort

The model picker offers the models the signed-in account actually has, read
from `agy models` (cached for ten minutes). Known models keep the order
`gemini-4-neon`, `gemini-helium`, `gemini-4-hydrogen`, `gemini-4-carbon`,
`gemini-pro-orchestrator-neon`, `gemini-pro-orchestrator`, `claude-opus-5-5`,
`claude-sonnet-5-5`, `gemini-3.8-flash`, and
the first one the account offers is the default. A Google sign-in on some plans
lists only Hydrogen, for example, so Hydrogen becomes the default there. A chat
saved on a model the account no longer offers moves to that default on its next
turn. When agy can't answer (not signed in, or a timeout), the picker shows
that built-in catalog. `assistant.antigravity.model` pins the default, and
`KC_ANTIGRAVITY_MODELS` replaces the list.

Effort defaults to `medium`. agy rejects an effort level its model does not
offer, so the level is lowered to the model's ceiling. That ceiling is the
highest effort `agy models` lists for the model. If agy can't answer, Neon,
Helium, and Hydrogen go up to `xhigh`, Carbon / Claude 5.5 / Flash to `high`,
and Orchestrator models get no `--effort` flag. A model listed with no
effort levels gets no `--effort` flag.

### Tools, MCP servers and skills

- `start.sh` seeds the `dashboard`, `memory` and `agent-orchestrator` MCP
  servers into `/home/dev/.gemini/config/mcp_config.json`, agy's global MCP
  config, so chats, Builds and board workers all get them.
- Servers added in **Settings → MCP servers** are synced there too. agy speaks
  stdio and Streamable HTTP only; an `sse` server is not synced to it.
- Skills are read from and installed into `/home/dev/.gemini/config/skills`
  (and `.agents/skills` in a project), agy's own skill folders.

### Builds and board runs

Builds run the interactive CLI: `agy --model <model> --effort <level>`
(plus `--dangerously-skip-permissions` for unattended runs). Spawned
sub-agents use `agy --dangerously-skip-permissions --model <model> -p <prompt>`.
Token usage is recorded for chats only; a Build's interactive session writes
nothing this workspace reads.

## Opensource GPU (`kc-harness`)

Talks to any OpenAI-compatible endpoint (typically Ollama on a private
GPU droplet) via a narrow in-pod Python tool-call loop. Defined in
`charts/workspace/harness.py`, shipped to the pod via the browser
configmap and executed at `/tmp/browser/harness.py`.

### Why it isn't OpenCode

OpenCode's tool-call protocol assumes the model emits the OpenAI
`tool_calls` JSON field. Small Ollama models (Qwen 8B–32B, Llama 8B,
Qwen3-Coder via Ollama's template) routinely emit XML-wrapped calls
instead:

```
<function=bash>
  <parameter=cmd>ls -la</parameter>
</function>
```

or the Hermes-style

```
<tool_call>{"name":"bash","arguments":{"cmd":"ls -la"}}</tool_call>
```

OpenCode parses neither, treats them as plain text, and the user sees a
*description* of what `ls` would do instead of the output. OpenCode also
advertises ~14 tools with a long system prompt that small models refuse
to use ("I don't have access to execute shell commands"). `kc-harness`
fixes both: a narrow tool surface and a fallback XML parser.

### Five tools, on purpose

| Tool         | Args                              | Notes                                                 |
| ------------ | --------------------------------- | ----------------------------------------------------- |
| `bash`       | `cmd`, optional `timeout`         | Shell command in the workspace cwd. Captures stdout+stderr, caps at 64 KiB. |
| `read_file`  | `path`                            | Returns file contents.                                |
| `write_file` | `path`, `content`                 | Creates or overwrites; mkdir -p the parent.           |
| `list_dir`   | `path` (default `.`)              | One entry per line, prefixed `d`/`-`/`l`.             |
| `edit_file`  | `path`, `find`, `replace`         | Errors if `find` is missing or appears more than once. |

`bash` covers the long tail; the other four exist so a small model can
pick an unambiguous tool instead of misnaming `read` as `command=ls`.

### Tool-call parsing

`run_once()` reads `choices[0].message.tool_calls` first. If the field
is empty but `content` contains XML in either of the formats above,
`parse_xml_tool_calls()` extracts the call and synthesises the canonical
`tool_calls` shape so subsequent `tool`-role messages reference it
correctly. The loop stops as soon as the model produces a turn with no
tool call (final answer) or after `MAX_LOOPS=25`.

### Output protocol

Each turn emits two streams on stdout:

1. **JSONL events** in the dashboard's `formatStreamJsonOutput` shape
   (`{type:"user"|"assistant"|"result", message.content[]}`). These
   populate the Output tab.
2. **ANSI-coloured pretty lines** for the live tmux pane. These never
   start with `{` so the JSONL parser ignores them. They make the Chat
   tab look like a TUI instead of a JSON dump.

The line markers (`* assistant`, `$ <tool>`, `-> <result>`, `... thinking`)
are **ASCII on purpose**, and `acp_bridge.py` uses the same vocabulary for
the DeepSeek Harness. Both panes are xterm.js on the *viewer's* device --
ttyd in the web Build tab, and a WebView over that same ttyd client in the
mobile Task view -- and ttyd is started with no `fontFamily` option, so a
decorative glyph renders as a tofu box on any device whose fonts lack it
(#639 saw `…`, `◇` and `—` fail on iOS). No font installed in the workspace
image can change that, which is why the fix is the vocabulary rather than
the image. Model output is still passed through verbatim, so an answer that
itself contains an emoji or an em dash may still show boxes -- that text is
the model's, not ours.

### Configuration

Same Helm values block as OpenCode's fallback; `kc-harness` is the
consumer.

```yaml
# secrets/<user>/assistant.yaml (gitignored)
assistant:
  fallback:
    baseUrl: "http://<droplet-ip>:11434/v1"  # any OpenAI-compatible URL
    apiKey: ""                                # optional bearer token
    model: "qwen3-coder:30b"                  # the Ollama tag
    providerId: "ollama-droplet"              # cosmetic
    providerName: "Ollama (GPU droplet)"      # cosmetic
```

Env vars rendered on the pod (`charts/workspace/templates/deployment.yaml`):

| Env var                     | Purpose                                                       |
| --------------------------- | ------------------------------------------------------------- |
| `KC_FALLBACK_BASE_URL`      | Endpoint kc-harness POSTs to (`<baseUrl>/chat/completions`).  |
| `KC_FALLBACK_API_KEY`       | Sent as `Authorization: Bearer …` when set.                   |
| `KC_FALLBACK_MODEL`         | Default model. Overridable per-pod by `KC_HARNESS_MODEL`.     |
| `KC_FALLBACK_PROVIDER_ID`   | Dashboard label only.                                         |
| `KC_FALLBACK_PROVIDER_NAME` | Dashboard label only.                                         |

`KC_HARNESS_*` env vars (`KC_HARNESS_BASE_URL`, `KC_HARNESS_MODEL`,
`KC_HARNESS_API_KEY`) win over the `KC_FALLBACK_*` equivalents when set
— useful if you want kc-harness to point at a different model than other
clients sharing the same endpoint.

## GPU droplet setup (the Ollama side)

The droplet runs Ollama on `:11434` bound to `0.0.0.0`. Two systemd
overrides are required for tool-calling to work end to end:

```
sudo mkdir -p /etc/systemd/system/ollama.service.d
printf '[Service]\nEnvironment="OLLAMA_HOST=0.0.0.0:11434"\nEnvironment="OLLAMA_NUM_CTX=32768"\nEnvironment="OLLAMA_KEEP_ALIVE=30m"\n' \
  | sudo tee /etc/systemd/system/ollama.service.d/override.conf
sudo systemctl daemon-reload && sudo systemctl restart ollama
```

- `OLLAMA_HOST=0.0.0.0:11434` — required after fresh installs (default
  is 127.0.0.1).
- `OLLAMA_NUM_CTX=32768` — Ollama's default 2048-token context is smaller
  than OpenCode/kc-harness's system prompt + tool schemas combined; with
  the default, tool definitions get truncated and the model loses access
  to its own tools.
- `OLLAMA_KEEP_ALIVE=30m` — keeps the model resident in VRAM between
  requests so the second prompt doesn't pay another 30–60 s reload.

Pull whatever model you want kc-harness to use:

```
ollama pull qwen3-coder:30b
```

The qwen3-coder family is what kc-harness's XML fallback was designed
around; anything else that can tool-call (qwen3:32b, llama3.1:8b) also
works, but pick a coder-tuned model for code tasks.

## Enabling on a workspace

Both alternate assistants are independent. Set one, the other, or both.

```
# 1. drop credentials in a gitignored secrets file
cp templates/assistant-secrets-template.yaml secrets/<user>/assistant.yaml
$EDITOR secrets/<user>/assistant.yaml

# 2. deploy
make deploy USER=<user>
```

`make deploy` auto-includes every `secrets/<user>/*.yaml` (and for the
private set, `users-private/<user>/secrets/*.yaml`). On pod start, the
entrypoint renders `~/.config/opencode/opencode.json` if either
OpenRouter or fallback creds are present, and the env vars described
above land on the container.

## Per-task selection

### Dashboard

The New Task form shows an assistant dropdown whenever more than one is
available. The selection is recorded on the task and shown on the
Claude Tasks panel so you can see at a glance which assistant ran each.

### HTTP API

```
POST /api/claude/tasks
Authorization: Bearer $TOKEN

{
  "prompt": "Refactor the auth middleware",
  "assistant": "kc-harness"          // or "claude" or "opencode-openrouter"
}
```

Unknown or disabled values fall back to `claude` rather than failing the
request.

### What surfaces to the dashboard

`GET /api/claude/assistants` reports the enabled set:

```json
{
  "default": "claude",
  "assistants": [
    {"id": "claude", "label": "Claude Code", "default": true},
    {"id": "opencode-openrouter", "label": "OpenRouter", "model": "anthropic/claude-sonnet-4"},
    {"id": "kc-harness", "label": "Opensource GPU", "model": "qwen3-coder:30b"}
  ]
}
```

## File map

| File                                                        | Role                                                              |
| ----------------------------------------------------------- | ----------------------------------------------------------------- |
| `charts/workspace/runtimes.py`                              | **The runtime catalog** — one entry per agent CLI; every other list derives from it. |
| `charts/workspace/server.py`                                | `assistant_command()` (renders the catalog), `available_assistants()`, `create_task()`. |
| `charts/workspace/mcp_agent_orchestrator.py`                | `_assistant_command()` — the headless/sub-agent render of the same catalog. |
| `charts/workspace/tests/runtime_command_matrix_test.py`     | Golden exact-string matrix for every runtime × launch mode. |
| `charts/workspace/harness.py`                               | kc-harness implementation (tools, XML parser, REPL).              |
| `charts/workspace/acp_bridge.py`                            | ACP client for `dsh` — protocol → line-delimited events; `--serve` for Builds. |
| `charts/workspace/hypervisor_session.py`                    | `DeepseekHarnessAdapter` (and every other Hypervisor adapter).    |
| `charts/workspace/harness_test.py`                          | Unit tests for parsing / tool execution.                          |
| `charts/workspace/templates/browser-configmap.yaml`         | Packages `harness.py` into the configmap mounted at `/tmp/browser`. |
| `charts/workspace/templates/workspace-entrypoint-configmap.yaml` | Renders `~/.config/opencode/opencode.json` when fallback or openrouter is set. |
| `charts/workspace/templates/deployment.yaml`                | Maps Helm values → `KC_FALLBACK_*` / `OPENROUTER_*` env vars.    |
| `charts/workspace/values.yaml`                              | Defaults; everything empty so the public-repo ships Claude-only. |
| `secrets/<user>/assistant.yaml`                             | Per-user credentials (gitignored).                                |
| `templates/assistant-secrets-template.yaml`                 | Starter for the above.                                            |
