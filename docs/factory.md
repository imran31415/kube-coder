# kube-coder Software Factory (`/factory`, `/board`)

**Turn external issues into verified Pull Requests — with human-on-the-loop approval from desktop, mobile, or WhatsApp.**

kube-coder Software Factory builds directly on the battle-tested Board Processor engine ([`docs/boards.md`](boards.md), Phases 1–7) and closes the full code assembly line:

```
External Issue (GitHub / Jira / Zendesk)
  │  manual · cron · signed webhook (action: board_run)
  ▼
Isolated Worktree Station
  │  parallel Builds · own kc/<slug> branch · own $PORT · CAS leases · hash dedupe
  ▼
Deterministic Verification Gate (#1030)
  │  .kc/checks.yaml / project checks · auto-retry on failure · timeouts never pass
  ▼
PR Delivery (#1031)
  │  build_publish pushes kc/<slug> · opens linked PR · records head_sha + checks
  ▼
Human-on-the-Loop Review (Desktop · Mobile Push · WhatsApp)
  │  1-tap Approve & Merge PR (guarded by content_hash + head_sha + approval_id)
  │  or Send Back with 3-tier context-preserving --resume in the same worktree
  ▼
Factory Throughput Telemetry (#1032)
     In flight · Shipped (PRs) · 1st-pass check rate · Approval rate
```

> **Surface-only rebrand, zero breaking changes.** Internal routes (`/api/boards/*`), backend modules (`charts/workspace/boards/`), deep links (`/board?board=...&review=...`), and non-code ticket queues (e.g. Zendesk) remain 100% intact. `/factory` and `/factory/<board>/runs/<run>` alias directly to the Factory surface.

---

## One page, two views

The Factory page shows either the whole workspace or one source. The list on
its left switches between them, so there is one menu entry, **Factory**.

| View | Path | What it shows |
|---|---|---|
| Workspace overview | `/mission` | Every agent: builds, chats and sub-agents, by state |
| A source | `/board` (alias `/factory`) | One tracker's items, runs and review queue |

- Each entry of the list carries the number of things waiting on you there, so
  the view you are not looking at can still call for you.
- A Build the Factory started is labelled **FACTORY** on the workspace
  overview. Click the label to open its source.
- Every older link keeps working: the path decides the view.
- On a workspace where the Factory is not available, the workspace overview is
  a page of its own, the menu entry reads **Overview**, and links to the
  Factory open it.

## What ships in Software Factory v1

### 1. Deterministic Verification Gate (`verify: true`, #1030)
For any repository-backed run (`workdir` set), kube-coder runs the project's confirmed checks from [`check_registry.py`](../charts/workspace/check_registry.py) (`.kc/checks.yaml` or confirmed `ProjectsManager` checks — never unconfirmed guesses) inside each item's worktree after the agent reports:

- **Auto-retry on failure:** When a required check fails or times out, the server keeps the item's lease, feeds the bounded failure output back into the item's Build via `send_followup`, and re-verifies up to `max_check_retries` (default `2`, range `0..5`).
- **Honest timeouts:** `timed_out` is never treated as `passed`.
- **No silent `completed`:** If retries are exhausted, propose-mode items are routed to Review as `needs_review` with structured check failure evidence; autonomous-mode items fail loudly.
- **First-pass check rate:** Every final verification appends a `verified` event (`first_pass: true|false`) to the board's append-only decision ledger. Repos without confirmed checks resolve to `state: "none"` and pass through without distorting metrics.
- **PR receipt (skill, #1080):** agent-opened PRs carry the same evidence as a five-line block at the top of the PR body, pinned to one commit. See [pr-receipt.md](pr-receipt.md). The server-side version for Factory PRs is the follow-up.

### 2. PR Delivery & One-Tap Merge (`deliver: "pr" | "pr_draft"`, #1031)
For isolated repository runs (`workdir` + `isolate: true`), setting `deliver` to `"pr"` or `"pr_draft"` wires the existing durable publisher ([`build_publish.py`](../charts/workspace/build_publish.py)):

- After verification passes, `Publisher.publish_factory_pr` pushes `kc/<slug>` and opens/updates a GitHub PR linked to the source issue (`Refs #<key>`).
- The Review card (desktop web + iOS/Android mobile) renders verification check status, the pull request's live status (one label, GitHub's check counts and **Open on GitHub ↗**), diff link, and **Approve & Merge PR**. When the pull request is not ready, Merge asks first and says why.
- Until the run has checked an item and opened its PR, the card shows **Running checks** or **Opening PR** instead of the buttons, and the server refuses approve, reject and send-back (`409 still_checking`) from every client, WhatsApp included. The "needs your review" notification is sent only once that is done. Items that get no checks or PR (`blocked`, `needs_rescoping`, boards without a repository) can be decided as soon as the agent reports.
- **Four safety guards on merge:**
  1. `content_hash` echo (card matches disk)
  2. Live ticket re-fetch (ticket has not moved on the vendor)
  3. `pr_head_sha` match (PR head commit has not changed since review; mismatch returns `409`)
  4. Client-minted `approval_id` replay protection (safe over flaky mobile connections)
- **Automatic source-issue closure on merge (#1083):** Once the PR merges and any staged tracker writes succeed, the server calls the board connector's `set_status` action to close the source item — strictly *after* the merge, never before, and never on non-PR approvals or replayed `approval_id` requests:
  - **GitHub Issues:** automatically sends `{"state": "closed", "state_reason": "completed"}`.
  - **Zendesk:** automatically sends `{"status": "solved"}`.
  - **Jira & custom connectors:** configure `review.close_params` on the board (for example `{"status": "Done"}`) to name which `set_status` params represent "done".
  - **Opting out:** set `review.close_on_merge: false` on the board, or pass `close_on_merge: false` when starting a run.
- **Honest partial & missing-action handling:**
  - If PR merge fails, staged tracker writes and `set_status` are skipped (the source issue stays open) and the record becomes `partial`.
  - If PR merge and staged writes succeed, but `set_status` fails, the record stays `partial` with `pr.merged = true` preserved and the close error surfaced on the Review card.
  - If the connector has no `set_status` action (or Jira has no `review.close_params`), the PR still merges cleanly and the Review card reports that the source issue was not closed.

### 3. Factory UX, Throughput Header & Repo Fast-Path (#1032)
- **Web & mobile navigation** present **Factory** (`/factory` and `/board` both resolve).
- **Throughput strip** above the workspace shows **In flight**, **Shipped (PRs)**, **1st-pass checks**, and **Approval rate** from local state + append-only ledger (zero vendor API calls; rates are omitted rather than faked as `0%` when denominators are zero).
- **Connect to Factory fast-path:** Selecting a workspace Git repository while connecting a board pre-wires isolated worktrees, project checks, and PR delivery so you can launch a Factory run in one click.

---

## 60-Second Launch Demo Script

Use a disposable GitHub repository with a `.kc/checks.yaml` (e.g., `make test` or `pytest`):

1. **Connect (10s):** Open **Factory** (`/factory`) → **+ Connect a source** → pick **GitHub Issues** → enter `owner` & `repo` → pick the workspace repository in **Workspace repository (Software Factory preset)** → **Connect and fetch** → **Open Factory & Run**.
2. **Automate with a webhook (10s):** On **Triggers**, add a signed GitHub webhook with `action: board_run`, matching `issues` labeled `factory`, paired with a nightly cron on the same filter.
3. **Trigger work (10s):** Label a real GitHub issue `factory`. The webhook dispatches an isolated worktree Build (`kc/b-...`).
4. **Watch verification + PR delivery (15s):** In **Runs**, watch the item execute, run `.kc/checks.yaml` deterministically (fixing and re-running automatically if a check fails), and open a linked GitHub PR.
5. **1-Tap Approve & Merge from mobile or desktop (15s):** A push notification arrives when the PR is ready. Open the Review card, inspect the green check badge and **View changes / Open PR**, and tap **Approve & Merge PR** — merging the PR and posting the closing update on the issue in one atomic, replay-safe action.

---

## Deep Engineering Reference

For full details on the declarative connector schema, pagination `complete` semantics, three-tier rate limiting, SSRF pinning (`safe_http`), compare-and-set leases, processed-hash dedupe, and mobile offline queues, see [`docs/boards.md`](boards.md).
