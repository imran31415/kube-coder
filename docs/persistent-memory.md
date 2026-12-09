# Persistent Memory

Every kube-coder workspace ships with a **persistent memory subsystem** —
a SQLite-backed key/value (plus graph + history) store that is shared
between the dashboard's Memory tab and Claude Code via an MCP server.

Memory survives across tasks, browser tabs, and pod restarts. Users can
say things like *"remember I prefer Go"* and ask later *"what language
do I prefer?"* — Claude reads the entry back without you re-supplying it.

---

## How it works

```
┌─────────────────────┐     ┌────────────────────┐
│ Dashboard (browser) │     │ Claude Code (tmux) │
│ Memory tab          │     │ memory_* MCP tools │
└────────┬────────────┘     └────────┬───────────┘
         │ HTTPS                     │ stdio JSON-RPC
         ▼                           ▼
┌─────────────────────┐     ┌────────────────────┐
│ server.py           │     │ mcp_memory.py      │
│ /api/memory*        │     │ (per-claude spawn) │
└────────┬────────────┘     └────────┬───────────┘
         └────────────┬──────────────┘
                      ▼
          /home/dev/.claude-memory/memory.db
                  (SQLite WAL, PVC)
```

Two entry points, **one SQLite file**. WAL mode + `BEGIN IMMEDIATE`
retries keep concurrent writes safe.

### Key components

| Path | What it is |
|---|---|
| `/home/dev/.claude-memory/memory.db` | The SQLite store. WAL-mode, future-proofed schema. Live shared state — point schema/migration work at a copy with `$KC_MEMORY_DB` (see [Working on a copy](#working-on-a-copy-schema--migration-work)). |
| `/home/dev/.claude-memory/mcp_memory.py` | Stdio MCP server invoked by `claude` per-session. |
| `/home/dev/.claude-memory/memory_inject_hook.py` | A `UserPromptSubmit` hook script that *can* prepend a `<workspace_memories>` block. It ships but is **not wired into `settings.json` by default** — memory is on-demand via MCP (see "How Claude reads memory" below). |
| `/home/dev/.claude-memory/memory/` | Python package the MCP server imports (mirrors `/tmp/browser/memory/`). |
| `~/.claude.json` | Has `mcpServers.memory` (plus `playwright`, `sequential-thinking`) registered by the entrypoint. |
| `~/.claude/settings.json` | MCP/hook config. The legacy `UserPromptSubmit` memory-hook entry is **removed on every boot** (`seed_claude_config.py`), so by default there is no per-prompt memory hook. |
| `/api/memory*` on port 6080 | HTTP surface used by the dashboard. |

### Default MCP servers seeded

Every workspace pod boots with these MCP servers pre-registered in
`~/.claude.json`:

| Name | Purpose | Transport |
|---|---|---|
| `memory` | This document. SQLite-backed persistent K/V + graph + history. | stdio (`python3 mcp_memory.py`) |
| `playwright` | Full browser automation (click, type, screenshot, eval). Uses Firefox (already in the image). First use auto-downloads browsers into `~/.cache/ms-playwright`. | stdio (`npx -y @playwright/mcp@latest`) |
| `sequential-thinking` | Scratchpad `think` tool for explicit chain-of-thought during complex tasks. | stdio (`npx -y @modelcontextprotocol/server-sequential-thinking`) |

To add more, edit `~/.claude.json` directly inside the workspace — the
seeder only manages the keys above and leaves your additions alone.

### Schema (Phase 1)

- `memories` — `(namespace, key)` → `value`, plus `kind`, `tags`,
  `importance`, `confidence`, `source`, timestamps, soft-delete flag.
- `memory_history` — every write/delete keeps an immutable revision row.
- `memory_refs` — the access trace: which Build, chat or person used a
  memory, how (`via`), and when. Kept 90 days; see
  [How memory use is tracked](#how-memory-use-is-tracked).
- `relations` — graph edges between memories (Phase 3 surfaces them).
- `memories_fts` — FTS5 virtual table for keyword search.
- `embeddings` / `vec_memories` / `embeddings_pending` — semantic-search
  tables. A background worker drains `embeddings_pending` into the
  `vec_memories` vec0 table whenever an embedding provider is configured;
  with `provider: none` they stay empty (FTS5-only). `embeddings_pending`
  holds one row per memory needing (re-)embedding, not one per write, so it
  stays bounded by the memory count even on the common workspace where no
  provider is set and nothing ever drains it. That bound is enforced when
  enqueueing rather than by a `UNIQUE` constraint, deliberately: a
  constraint would make an image rollback break every memory update, since
  older code inserts unconditionally.

Migrations run idempotently on every server boot.

Migrations must also be **rollback-compatible**: a workspace can be rolled
back to an older image at any time, and there is no down-migration, so older
code will run against the newer schema. Adding tables, defaulted columns and
non-unique indexes is free; adding a `UNIQUE` index, a `NOT NULL` column with
no default, or a `CHECK` constraint is a one-way door. The rule, the two
non-obvious traps and the test harness that proves it
(`tests/rollback_compat.py`) are in
[CONTRIBUTING.md → Schema migrations must be rollback-compatible](../CONTRIBUTING.md#schema-migrations-must-be-rollback-compatible).

### Enabling semantic (vector) search

By default search is FTS5 keyword-only. To turn on Phase-2 hybrid
vector search, set an embedding provider + API key. Supply the key via a
**gitignored per-user overlay** (e.g. `secrets/<user>/memory.yaml`) — never
a public values file:

```yaml
memory:
  embeddings:
    provider: voyage          # none | voyage | openai
    model: voyage-3           # optional; blank → provider default
    apiKey: "pa-xxxxxxxx"      # Voyage/OpenAI key
    # baseUrl: http://proxy/v1  # openai-compatible endpoint (optional)
    # existingSecretName: ...   # or reference a pre-made Secret (key: embedding-api-key)
```

The chart stores the key in Secret `memory-secrets-<user>` and injects it
into the pod as `VOYAGE_API_KEY` / `OPENAI_API_KEY` (the same Secret-backed
pattern as the assistant keys — never plaintext in the pod spec). On boot the
`memory-embed-worker` thread drains the `embeddings_pending` queue (every
`KC_EMBED_INTERVAL` seconds, default 30) into `vec_memories`, and `search()`
fuses keyword (FTS5) + semantic (vector KNN) hits via reciprocal-rank fusion.
With `provider: none` (the default) nothing changes — FTS5 only. The
`/api/memory/stats` response exposes `embedding_worker` (drain progress) and
`vectors` (provider/model/active) for the dashboard. Embedding vectors must be
1024-dim to match the `vec_memories FLOAT[1024]` column (`KC_EMBED_DIM`).

### Memory kinds

| Kind | Use for | Retention |
|---|---|---|
| `preference` | Stable user prefs ("I prefer Go") | Never decayed |
| `semantic`   | Facts ("project foo uses postgres") | Decays slowly when unused (Phase 3) |
| `procedural` | How-tos ("to deploy run `make deploy USER=<name>`") | Decays slowly |
| `episodic`   | Events ("deployed v1.8.0 on 2026-05-10") | TTL-able; consolidated into semantic (Phase 3) |

---

## Using it

### From the dashboard

Open the **Memory** rail tab. You can:

- **List / search** all entries (grouped by namespace).
- **Create** an entry: `New` → fill `namespace`, `key`, optional `tags`, `value`.
- **Edit** a value in the Value tab → click `Save`.
- **History** tab shows every revision with op (create / update / delete /
  consolidate) and who made it.
- **Used by** tab shows which Builds and chats used this entry and how
  (given at start, looked up, saved, in N searches), plus how often it
  was opened in the dashboard. Builds and chats that still exist are links.
- The meta line's **used N times** counts only real use: an agent looking
  it up or being handed it. Opening it here doesn't count.
- **Delete** soft-deletes (the row stays in history; cannot be recovered
  through the UI but `sqlite3` still shows the tombstone).

### From Claude (in any task)

Claude Code instances spawned by the workspace pick up the memory MCP
server automatically. Trigger phrases the model is taught to handle:

| You say | Claude does |
|---|---|
| "remember I prefer Go" | `memory_remember(namespace='user.preferences', key='language', value='Go', kind='preference')` |
| "what did I say about databases?" | `memory_search(q='databases')` |
| "forget my favorite editor" | `memory_forget(namespace='user.preferences', key='editor')` (after confirming) |

Available tools: `memory_remember`, `memory_feedback`, `memory_update`,
`memory_recall`, `memory_search`, `memory_list`, `memory_link`,
`memory_neighbors`, `memory_unlink`, `memory_forget`, `memory_stats`.

### How Claude reads memory

By default memory is **on-demand**: Claude pulls it through the memory
MCP tools (`memory_search`, `memory_recall`, `memory_neighbors`,
`memory_list`) when a prompt calls for it. There is no implicit
per-prompt injection in the default configuration.

Optional **task-creation pre-injection** is available but **off by
default**. Set `KC_MEMORY_PREINJECT=1` and, when a Claude task is created
via the dashboard's `New` button or `POST /api/claude/tasks`, the server
picks the top-K (default 8) most relevant memories for the prompt and
prefixes the pasted prompt with a `<workspace_memories>` block. With it
off (the default), tasks carry `memory_injected: []`. The per-task
"Don't inject memories" toggle force-disables it regardless.

> The legacy **per-prompt `UserPromptSubmit` hook** (`memory_inject_hook.py`)
> that prepended a block to *every* interactive prompt is **disabled** —
> `seed_claude_config.py` strips that entry from `~/.claude/settings.json`
> on every boot. The script still ships for anyone who wants to wire it up
> manually, but the supported default is on-demand MCP access.

Claude treats the injected block as authoritative prior context; per
CLAUDE.md it must call `memory_search` before saying "I don't know"
about anything that might be remembered.

To **opt out for a specific task**:

- **Dashboard**: tick *"Don't inject memories"* in the new-task form.
- **API**: pass `"disable_memory_injection": true` in the request body.

A Build's Info tab has a **Memories** row: every memory the Build was
given at start, looked up or saved during the run (search hits behind
"Show N from searches"), each linking to it on the Memory tab. A chat's
**Activity** panel shows the same under "Memories used".

### HTTP API (also usable from `curl`)

All endpoints require a bearer token (`/home/dev/.claude-tasks/.api-token`)
or OAuth2 proxy headers.

```bash
TOK=$(cat /home/dev/.claude-tasks/.api-token)

# Upsert
curl -X POST localhost:6080/api/memory \
  -H "Authorization: Bearer $TOK" -H "Content-Type: application/json" \
  -d '{"namespace":"user","key":"editor","value":"neovim","tags":"workflow"}'

# Get one
curl localhost:6080/api/memory/user/editor -H "Authorization: Bearer $TOK"

# History
curl localhost:6080/api/memory/user/editor/history -H "Authorization: Bearer $TOK"

# Soft-delete
curl -X DELETE localhost:6080/api/memory/user/editor -H "Authorization: Bearer $TOK"

# Stats
curl localhost:6080/api/memory/stats -H "Authorization: Bearer $TOK"
```

Full endpoint table:

| Method | Path | Notes |
|---|---|---|
| GET    | `/api/memory`                              | `?namespace=&kind=&q=&limit=&needs_review=1` (the last: only memories flagged stale or wrong) |
| POST   | `/api/memory`                              | Upsert with `{namespace,key,value,kind?,tags?,importance?,supersedes?}`; `supersedes: {namespace,key}` retires that memory and links it, in one transaction |
| POST   | `/api/memory/{ns}/{key}/review`            | `{action:'resolve'}`: a person confirms a flagged memory ("Looks right"); clears the flag, restores full trust |
| GET    | `/api/memory/{ns}/{key}`                   | Single row |
| DELETE | `/api/memory/{ns}/{key}`                   | Soft-delete |
| GET    | `/api/memory/{ns}/{key}/history`           | Revisions |
| GET    | `/api/memory/{ns}/{key}/refs`              | Access trace: raw `refs` rows (newest 100) and `by_ref`, one labelled entry per Build, chat or client |
| GET    | `/api/claude/tasks/{id}/memory`            | Memories one Build used, and how: `{memories: [{namespace,key,via,uses,last_at,deleted}], total}` |
| GET    | `/api/hypervisor/threads/{id}/memory`      | The same for one chat |
| GET    | `/api/memory/{ns}/{key}/neighbors?depth=`  | Graph walk |
| POST   | `/api/memory/{ns}/{key}/relations`         | Link two memories |
| DELETE | `/api/memory/{ns}/{key}/relations/{id}`    | Remove relation |
| GET    | `/api/memory/stats`                        | Counts + DB size |
| GET    | `/api/memory/export`                       | JSON dump of live memories + relations (backup/portability) |
| POST   | `/api/memory/_import`                      | Load an export. Body `{memories,relations,mode?:'merge'\|'skip'}` |
| POST   | `/api/memory/_purge`                       | Hard-delete soft-deleted and expired rows + VACUUM. Body `{older_than_days?}` |
| POST   | `/api/memory/_consolidate`                 | Phase 3 — currently a stub |

All mutating endpoints (POST/DELETE) are refused with `403 readonly` when
`READONLY_MODE=true` (the public demo deploy).

### Lifecycle ops (#107)

Soft-delete only tombstones a row (kept in history), and a memory past its
`expires_at` is hidden from every read but stays on disk. To reclaim space,
`POST /api/memory/_purge` hard-deletes both — child rows
(history, refs, embeddings, relations, vectors) cascade — then `VACUUM`s and
reports `bytes_reclaimed` and `purged_expired`. Pass `{"older_than_days": 30}`
to keep rows deleted or expired in the last 30 days. An **optional periodic
sweep** runs this automatically when
`KC_MEMORY_GC_DAYS` is set (>0); it's off by default and runs every
`KC_MEMORY_GC_INTERVAL_H` hours (default 12).

`GET /api/memory/export` → `POST /api/memory/_import` round-trips a corpus
faithfully (memories + graph relations, the latter keyed by `(namespace,key)`
so they remap into a fresh DB) — useful for backup or moving memories between
workspaces.

---

## Provenance (who wrote what)

Every memory row records a `source`:

- `dashboard:<email>` — written by the Memory tab.
- `task:<task_id>` — written by a Build via the memory MCP.
- `thread:<thread_id>` — written by a chat via the memory MCP.
- `api:<fp>` — written via bearer-token HTTP (where `fp` is a token fingerprint).
- `mcp:unknown` — written via the memory MCP from a session that is neither
  a Build nor a chat (e.g. `claude` started by hand in a terminal).

The same value lands in `memory_history.updated_by` for every revision.

### How memory use is tracked

Every access is a row in `memory_refs`: who (`ref_kind` + `ref_id`: a
`task`, a `thread`, the `dashboard`, or an `api` client), when, and how
(`via`):

| `via` | When | Moves ranking |
|---|---|---|
| `inject` | A Build was handed it up front (`KC_MEMORY_PREINJECT`), or a CTO chat got it in its project brief | yes |
| `recall` | An agent fetched it by name (`memory_recall`) | yes |
| `write` | An agent or a person saved it | no |
| `feedback` | An agent rated it with `memory_feedback` (see below) | no; the rating moves `confidence` instead |
| `search_hit` | It was in the top 5 of an agent's search, with its rank and a hash of the query (never the text) | no |
| `view` | Someone opened it in the dashboard | no |

"Moves ranking" means the access bumps `access_count` (the "used N times"
count and the "Most-recalled memory" metric) and `last_accessed_at`, which
search ranking reads as recency. A search listing a memory is not a use,
and browsing must never change what agents are shown.

- **Who is calling:** the memory MCP reads `KC_TASK_ID` (Builds) or
  `KC_HYPERVISOR_THREAD_ID` (chats). Over HTTP, an agent's search
  (`GET /api/memory?q=`, the dashboard MCP's `search_memory`) is recorded
  only with a valid bearer token plus the Build or chat it runs in
  (`X-KC-Task-Id`, or the chat's runner context), and only if that Build or
  chat exists. The dashboard and the phone never send `q`.
- **Retention:** rows older than 90 days are pruned daily, except that a
  Build or chat with any activity in the last 90 days keeps its whole
  trace. There is no per-memory cap.
- **Not traced:** `memory_list`, `memory_neighbors`, the dashboard MCP's
  `list_memory` and `get_project_brief`, and the (disabled) inject hook.
- **History:** rows from before this tracking have no `via` and show as
  "Used before tracing"; `access_count` values from then include dashboard
  views and search hits.
- **Other assistants:** Claude Code passes its environment to the MCP
  servers it starts. Codex passes only a short allow-list (`HOME`, `PATH`,
  …), so at boot `start.sh` runs `codex_mcp_env.py`, which adds the ids to
  the memory and dashboard servers' `env_vars` in
  `/home/dev/.codex/config.toml`. Other assistants are not verified; an
  access whose Build or chat can't be told shows as an unknown session.

---

## Keeping memory accurate (#956)

A wrong memory is worse than none: the agent acts on it as fact. Four
deterministic checks (no LLM) keep the store honest.

**Rating (`memory_feedback`).** An agent rates a memory it used:

| Verdict | `confidence` | Review flag |
|---|---|---|
| `helpful` | +0.1 | unchanged |
| `stale` | −0.25 | raised, with the agent's note |
| `wrong` | −0.5 | raised, with the agent's note |

`confidence` is clamped to 0..1 and **multiplies the search score**, so one
`wrong` halves a memory's rank and two take it to zero (it is then never
injected). The flag lives on the row (`review_verdict`, `review_note`,
`review_at`, `review_by`); the latest report wins, and each rating is also a
`feedback` row in the access trace. A rating is not an edit: no new version,
no change to `updated_at`.

The flag clears, and `confidence` returns to 1.0, when the memory gets new
content (a rewrite, or an edit that changes the value) or a person presses
**Looks right** (`POST /api/memory/{ns}/{key}/review`). A metadata-only edit,
or another agent's `helpful`, leaves it in place.

**Missing files (`stale_refs`).** On every read, `memory/stale_refs.py`
checks the paths a memory names: absolute `/home/dev/...` paths as written,
and repo-relative ones (`src/app.py`) against the agent's working folder,
only when the path's first folder exists there (so a memory about another
repo is not flagged). Rows naming files that are gone carry
`stale_refs: [...]`; `memory_recall` adds a `warning`, and an injected
block says "(warning: names missing files: ...)". At most 10 paths per memory
are checked, and a path that cannot be checked counts as present. The
dashboard checks absolute paths only: it has no working folder.

**Replacing (`supersedes`).** `memory_remember(..., supersedes={namespace,
key})` (or `POST /api/memory` with the same field) writes the new memory,
links it to the old one with a `supersedes` relation and soft-deletes the old
one, in one transaction. Recalling the old one then fails with "(replaced by
ns/key)", and the new one's Relations tab reads "Replaces ...". `supersedes`
is an object, not `"ns.key"`, because both parts may contain dots.

**Known failures.** Recurring environment failures are memories under
`project.<project-id>.failures` (one project) or `user.failures` (every
project), tagged `failure`, with three lines: `Symptom:`, `Cause:`, `Fix:`.
Every project brief lists them under **Known failures** (by their symptom),
right after the decision log, and a failed Build's Mission Control drawer
offers **Save as known failure**, which opens a pre-filled form.

In the Memory tab, **Needs review (N)** filters to memories flagged by an
agent or naming missing files (flagged ones are fetched however old they
are), and the memory's page says who reported it and why.

---

## Working on a copy (schema + migration work)

`memory.db` is **live shared state**: the dashboard's Memory tab, the MCP
server and every concurrent agent write it. A git worktree isolates your
branch, not the PVC — so schema changes, migration dry-runs and ad-hoc
scripts must never open the live file read-write. One botched migration
left a workspace where new memories saved but every *update* failed with
`UNIQUE constraint failed: embeddings_pending.memory_id`, and nothing
surfaced it until something important didn't save (#599).

Take a throwaway copy first. The source is opened read-only and duplicated
with SQLite's online backup API, so it is safe while the server is writing —
unlike `cp`, which can tear a WAL database:

```bash
export KC_MEMORY_DB="$(scripts/memory-db-copy.sh)"
# or, with an explicit destination:
scripts/memory-db-copy.sh /tmp/scratch/memory.db
# from a repo checkout: make memory-db-copy [DEST=/tmp/scratch/memory.db]
```

`memory/store.py` resolves `$KC_MEMORY_DB` **once at import**, so export it
before you start the process (server, MCP server, test, or script) — every
module then agrees on the same file. Unset it and everything falls back to
`/home/dev/.claude-memory/memory.db`; that default is what every deployed
workspace uses and is never set in the chart.

Normal use — reading and writing memories through the MCP tools or
`/api/memory*` — needs none of this. The rule is about the file underneath.

---

## Clearing or resetting

The data lives at `/home/dev/.claude-memory/memory.db` (plus
`memory.db-wal` / `memory.db-shm`) on the workspace PVC. Resetting means
removing those files; the next time the server (or an MCP spawn) opens
the DB, it recreates the schema from scratch.

> ⚠️ Deletion is **permanent** — there is no built-in undo. If you have
> entries you care about, copy the DB first.

### Option 1 — Soft-delete a single entry (preferred)

From the dashboard's Memory tab, select the row and click `Delete`. Or:

```bash
TOK=$(cat /home/dev/.claude-tasks/.api-token)
curl -X DELETE localhost:6080/api/memory/<namespace>/<key> \
  -H "Authorization: Bearer $TOK"
```

The row is tombstoned but its history is preserved.

### Option 2 — Backup before wiping

```bash
ts=$(date +%Y%m%d-%H%M%S)
mkdir -p /home/dev/.claude-memory/backups
sqlite3 /home/dev/.claude-memory/memory.db \
  ".backup /home/dev/.claude-memory/backups/memory-$ts.db"
ls -lh /home/dev/.claude-memory/backups/
```

### Option 3 — Full reset (drops everything)

Run inside the workspace pod (open a terminal from the dashboard):

```bash
# Stop any in-progress memory writes — server keeps running, MCP processes
# spawn per Claude session and pick up the fresh DB on their next start.
rm -f /home/dev/.claude-memory/memory.db \
      /home/dev/.claude-memory/memory.db-wal \
      /home/dev/.claude-memory/memory.db-shm

# Restart the dashboard API server so it re-runs migrations:
pkill -HUP -f "python3 server.py"
# (the supervision loop in the entrypoint will respawn it within 30s)
```

The DB is recreated empty on the next access. Existing tasks keep
running; subsequent memory tool calls just see an empty store.

### Option 4 — Wipe everything from kubectl (no pod shell needed)

```bash
POD=$(kubectl get pod -n coder -l app=ws-<user> -o name | head -1)
kubectl exec -n coder $POD -c ide -- bash -c '
  rm -f /home/dev/.claude-memory/memory.db* &&
  pkill -HUP -f "python3 server.py" || true
'
```

### Option 5 — Targeted wipe via SQL

```bash
sqlite3 /home/dev/.claude-memory/memory.db \
  "DELETE FROM memories WHERE namespace LIKE 'project.foo.%';"
# FTS5 and history rows cascade via foreign keys.
```

### Restoring from a backup

```bash
pkill -f "python3 server.py"
cp /home/dev/.claude-memory/backups/memory-<timestamp>.db \
   /home/dev/.claude-memory/memory.db
# The supervision loop respawns the server within 30s.
```

---

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| Dashboard Memory tab shows "backend not enabled" | Server didn't initialize memory; check pod logs for `[memory]` lines | Restart server: `pkill -HUP -f "python3 server.py"` |
| Claude never calls the memory tools | `~/.claude.json` lacks the `mcpServers.memory` entry | Re-run `python3 /browser-config/seed_claude_config.py` |
| MCP server crashes | Bad SQLite write or import failure | Check `kubectl logs` (the MCP writes to stderr); fix DB or roll back image |
| Pre-injection not happening | `memory_injected: []` because pre-injection is **off by default**, no entries matched, or you ticked "Don't inject memories" | Set `KC_MEMORY_PREINJECT=1` (then a more topical prompt / untick the checkbox); otherwise rely on Claude's on-demand MCP lookups |
| Concurrent-write errors | Extreme parallel write load | Already retried up to 3× with backoff; if persistent, file an issue |

---

## Claude's native auto-memory (auto-sync)

Claude Code (the CLI) maintains its **own** file-based memory system
under `~/.claude/projects/<projectId>/memory/*.md` — that's how it
remembers things like "user prefers Go" or "this repo uses Postgres"
between sessions, independently of our SQLite store.

kube-coder runs a **background sync** (every 60 s) that reads those
files and upserts each one as a memory entry in SQLite, so they appear
in the dashboard alongside dashboard- and MCP-authored entries.

| Property | Value |
|---|---|
| Namespace | `claude.<projectId>` (the project-id slug from the path) |
| Key | The markdown filename without `.md` |
| Kind | Mapped from frontmatter `type`: user/feedback → `preference`, project → `semantic`, reference → `procedural` |
| Tags | `auto-imported,claude-memory,mtime:<unix-ts>` |
| Source | `claude-auto:<absolute-path>` |
| Importance | `0.6` (slightly above default, since Claude wrote it deliberately) |

The dashboard row gets a small **`auto`** badge so you can spot
imported entries at a glance. The Memory rail header shows a
**`sync`** button (manual trigger) and a one-line status indicator
(*"claude-auto sync · 12 seconds ago · 3 files · 1 changed"*).

**Properties:**

- **One-way** (files → SQLite). Editing the SQLite copy from the
  dashboard does **not** rewrite Claude's source file. If you want a
  permanent change, edit the markdown directly inside the workspace.
- **Idempotent.** Files unchanged since the last sync are skipped via
  the `mtime:<ts>` tag fingerprint.
- **Self-healing.** When a source file is removed, the imported entry
  is soft-deleted with `op='delete'` and `updated_by='claude-auto:removed'`,
  so full history is preserved.
- **Scan roots.** The syncer scans `/home/dev/.claude` and
  `/home/ubuntu/.claude` because the workspace runs services under
  varying users. Skip basenames: `MEMORY.md`, `CLAUDE.md`.

**Manual trigger:**

```bash
TOK=$(cat /home/dev/.claude-tasks/.api-token)
curl -X POST localhost:6080/api/memory/_sync_claude -H "Authorization: Bearer $TOK"
# → {"status":"ok","result":{"scanned":N,"changed":M,"pruned":K}}
```

The same trigger is wired to the **sync** button in the dashboard's
Memory rail header.

**To disable auto-sync** (e.g. you want Claude's native memory to stay
out of the dashboard): comment out the `ClaudeMemorySyncer.start(…)`
call in `server.py` and redeploy. (A `values.yaml` toggle is on the
Phase 3 list.)

---

## Roadmap

Shipped: SQLite + WAL, FTS5 search, history, refs, graph relations,
dashboard graph view, MCP tools, opt-in pre-injection, claude-auto sync,
Phase-2 semantic recall (background embedding worker + hybrid FTS+vector
RRF ranking), and lifecycle ops — GC/VACUUM purge, `memory_unlink`, and
JSON export/import (#107).

Next: background consolidation (dedupe + decay), nightly backups,
encryption-at-rest for `secret`-tagged entries, dashboard UI for
unlink/export/import.
