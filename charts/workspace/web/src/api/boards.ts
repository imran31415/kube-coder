import { apiGet, apiPost, apiPut, apiDelete } from './client';

/**
 * Typed client for the Board Processor API (#588/#589) — external trackers
 * (Jira, GitHub, Linear, Zendesk) reached through a declarative connector.
 *
 * The server stays deterministic: it fetches, normalizes, stores and serves.
 * No connector ever carries a secret — it names one (`credential_ref`) and the
 * server resolves it at request time — so nothing here needs redacting.
 */

/** The closed normalized status set. Deliberately tiny: a four-value enum
 *  survives arbitrary vendor workflows because it is never the only copy of
 *  the truth — `raw` always carries the vendor's own value. */
export type BoardStatus = 'OPEN' | 'IN_PROGRESS' | 'ON_HOLD' | 'CLOSED';
export type BoardPriority = 'URGENT' | 'HIGH' | 'NORMAL' | 'LOW';

/** An enum'd field. `normalized` is null when the connector's mapping does not
 *  cover this vendor value — it passes through as raw rather than being
 *  coerced into a bucket it does not belong in. */
export interface NormalizedField<T> {
  normalized: T | null;
  raw: string | null;
}

export interface BoardParty {
  id?: string;
  name?: string;
  email?: string;
}

export interface BoardItem {
  /** Stable GLOBAL identity — idempotency markers key on this. */
  id: string;
  /** Human / URL reference (GitLab's iid, GitHub's number, Jira's key). */
  key: string;
  /** What action URLs interpolate. Distinct from id AND key on purpose. */
  ref: Record<string, unknown>;
  title: string;
  body: string;
  status: NormalizedField<BoardStatus>;
  priority: NormalizedField<BoardPriority>;
  assignee: BoardParty;
  /** The external customer who filed it — first-class, not a custom field. */
  contact: BoardParty;
  collection: BoardParty;
  tags: string[];
  /** Deep link, so a reviewer can see the ticket natively before approving. */
  url: string;
  created_at: string;
  updated_at: string;
  /** The FULL vendor object, always retained. */
  raw: Record<string, unknown>;
}

export interface BoardCredentialStatus {
  ref: string;
  set: boolean;
  detail: string;
}

export interface Board {
  id: string;
  vendor: string;
  display_name: string;
  base_url: string;
  credential_ref: string;
  credential_set: boolean;
  /** Decisions waiting on a person. Only on the list; null when the workspace
   *  could not read it, absent on an older server. */
  open_reviews?: number | null;
  credential?: BoardCredentialStatus;
  actions_allowed?: string[];
  actions?: Record<string, unknown>;
  created_at?: number;
  updated_at?: number;
}

/**
 * Every listing carries `complete`. Absent pagination metadata NEVER means
 * complete: Jira silently truncates an over-large JQL result and GitLab omits
 * its pagination headers entirely under keyset pagination, so a full page with
 * no next-page signal is reported as incomplete rather than guessed at.
 */
export interface BoardItemsResult {
  items: BoardItem[];
  complete: boolean;
  truncation_reason: string;
  pages_fetched: number;
}

export interface BoardTestFetchResult extends BoardItemsResult {
  raw_count: number;
  map_errors: string[];
  truncated_for_display: boolean;
}

export interface BoardActionResult {
  ok: boolean;
  action: string;
  steps: { step: number; method: string; url: string; status: number }[];
  skipped?: string;
  error?: string;
  evidence?: Record<string, unknown>;
}

/**
 * A stored board credential, as the UI is allowed to see it: a name, a format,
 * and the last four characters. There is deliberately no endpoint that reads a
 * value back — the server resolves the reference at request time and hands the
 * value straight to an outbound Authorization header.
 */
export interface BoardCredential {
  name: string;
  format: 'token' | 'basic';
  /** Jira Cloud's Basic auth is `email:api_token`; this is the email half. */
  username: string;
  /** Last four characters — enough to tell two tokens apart, not to use one. */
  hint: string;
  created_at: number;
  updated_at: number;
}

/** Per-item progress inside a run. */
export type RunItemState =
  | 'pending' | 'claimed' | 'working' | 'done' | 'failed' | 'skipped';

export type DeliverMode = 'branch' | 'pr_draft' | 'pr';

export interface VerificationCheckEntry {
  name: string;
  kind: string;
  required: boolean;
  status: string;
  exit_code?: number | null;
  timed_out?: boolean;
  duration_ms?: number;
  tail?: string;
}

export interface VerificationSummary {
  state: 'passed' | 'failed' | 'timed_out' | 'none';
  source: string;
  attempt: number;
  max_retries: number;
  first_pass: boolean | null;
  ran_at?: number;
  results: VerificationCheckEntry[];
  blocking_failures?: VerificationCheckEntry[];
  error?: string;
}

export interface BoardPrInfo {
  number: number | null;
  url: string;
  repo: string;
  state: string;
  draft: boolean;
  head_sha: string;
  merged: boolean;
  merge_sha?: string;
  merge_error?: string;
  ci_state?: string;
  mergeable_state?: string;
}

export interface BoardRunItem {
  id: string;
  key: string;
  title: string;
  url: string;
  content_hash: string;
  state: RunItemState;
  lease_owner: string;
  task_id: string;
  disposition: string | null;
  reason: string;
  error: string;
  writes_used: number;
  updated_at: number;
  check_retries?: number;
  verification?: VerificationSummary | null;
  pr?: BoardPrInfo | null;
  /** This item's own worktree, when its run isolates (#701). */
  worktree?: { slug: string; branch: string; path: string };
  /** An idle Build of the same item that was ended so this one could reuse
   *  its worktree. */
  superseded_task_id?: string;
}

export interface BoardRunSummary {
  origin_request_id?: string | null;
  origin_thread_id?: string | null;
  id: string;
  board_id: string;
  mode: 'propose' | 'autonomous';
  /** What started it. `cron`/`webhook` runs also carry `trigger` (#709). */
  origin?: 'manual' | 'send_back' | 'cron' | 'webhook' | 'chat';
  trigger?: { type: 'cron' | 'webhook'; id: string } | null;
  status: 'running' | 'done' | 'stopped' | 'interrupted';
  concurrency: number;
  /** What was asked for. Differs from `concurrency` when the pod was busy. */
  requested_concurrency: number;
  /** Why they differ, in words — never left for the user to infer. */
  clamp_reason: string;
  created_at: number;
  updated_at: number;
  finished_at: number | null;
  error: string;
  /** False when the board's listing itself was truncated: "we worked every
   *  open ticket" and "every one we could see" are different claims. */
  listing_complete: boolean;
  truncation_reason: string;
  /** The repository the agents work in (#701); '' for a tracker-only run. */
  workdir?: string;
  /** Every item in its own worktree on its own branch. */
  isolate?: boolean;
  base_ref?: string;
  /** Software Factory stages (#1030, #1031). */
  verify?: boolean;
  max_check_retries?: number;
  deliver?: DeliverMode;
  /** `shared_tree`: several agents at once in ONE checkout. */
  warnings?: string[];
  /** Items left out because no worktree was free, in words. */
  worktree_clamp_reason?: string;
  worktree_skipped?: number;
  total: number;
  counts: Record<RunItemState, number>;
  done: number;
  failed: number;
  skipped: number;
}

export interface BoardRun extends BoardRunSummary {
  select: Record<string, unknown>;
  stop_on: Record<string, number>;
  stop_requested: boolean;
  consecutive_failures: number;
  skipped_already_processed?: number;
  items: Record<string, BoardRunItem>;
}

// ── review ─────────────────────────────────────────────────────────────────

export type Disposition =
  | 'completed' | 'needs_review' | 'needs_rescoping' | 'blocked' | 'rejected'
  | 'failed';

export interface StagedAction {
  id: string;
  action: string;
  params: Record<string, unknown>;
  /** What the reviewer reads — rendered verbatim, never as markup. */
  preview: string;
  writes: number;
  state: 'pending' | 'done' | 'failed' | 'discarded';
  edited?: boolean;
  result?: Record<string, unknown> | null;
}

/** The Build that worked a review item, when it ran in its own worktree (#701):
 *  enough for the card to show the branch and link to the diff. */
export interface ReviewWorktree {
  task_id: string;
  branch: string | null;
  port: number | null;
  path: string | null;
  removed: boolean;
  stat: {
    files_changed: number;
    insertions: number;
    deletions: number;
    ahead: number | null;
    dirty: number;
    untracked: number;
  } | null;
}

export type ReviewDelivery = 'agent' | 'checks' | 'pr';

export interface ItemCloseResult {
  attempted: boolean;
  closed: boolean;
  action?: string;
  params?: Record<string, unknown>;
  skipped_reason?: string;
  error?: string;
  message?: string;
}

export interface StagedRecord {
  board_id: string;
  item_id: string;
  item_key: string;
  item_title: string;
  item_url: string;
  /** The hash at staging time. Echoed back on approve — an approver holding a
   *  stale card cannot approve the newer thing that replaced it. */
  content_hash: string;
  run_id: string;
  /** The Build that worked the item. */
  task_id?: string;
  /** Present when that Build ran in an isolated worktree (#701). */
  worktree?: ReviewWorktree;
  /** Server-verified deterministic checks (#1030). */
  verification?: VerificationSummary | null;
  /** Linked Pull Request opened by Factory delivery (#1031). */
  pr?: BoardPrInfo | null;
  /** What the run still owes this item before it can be decided (#1058):
   *  the agent's report, the project checks, or the PR. The server refuses
   *  every decision until it is null. */
  delivery?: ReviewDelivery | null;
  state: 'pending' | 'approved' | 'rejected' | 'sent_back' | 'partial';
  disposition: Disposition | null;
  reason: string;
  evidence: Record<string, unknown>;
  actions: StagedAction[];
  pending_actions: StagedAction[];
  open: boolean;
  decided_by: string;
  result: Record<string, unknown> | null;
  created_at: number;
  updated_at: number;
}

export interface ReviewGroup {
  disposition: string;
  count: number;
  /** Cards in this group still waiting on a decision. Absent from servers
   *  that predate #704. */
  open?: number;
  items: StagedRecord[];
}

export const getBoardReview = (boardId: string, openOnly = false) =>
  apiGet<{ groups: ReviewGroup[]; total: number; open: number }>(
    `/api/boards/${encodeURIComponent(boardId)}/review${openOnly ? '?open=1' : ''}`,
  );

const staged = (boardId: string, itemId: string, verb: string) =>
  `/api/boards/${encodeURIComponent(boardId)}/staged/${encodeURIComponent(itemId)}/${verb}`;

/**
 * Fire the staged writes.
 *
 * `content_hash` is the one the card was drawn from and `approval_id` is
 * minted by the client. Together they make approval safe to retry over a
 * dropped connection: the server consumes the id once and returns the stored
 * result to every replay, so the customer never gets two comments.
 */
export const approveStagedActions = (
  boardId: string,
  itemId: string,
  body: {
    content_hash: string;
    approval_id: string;
    merge_pr?: boolean;
    pr_head_sha?: string;
    merge_method?: 'squash' | 'merge' | 'rebase';
  },
) => apiPost<{ replayed: boolean; result: Record<string, unknown> }>(
  staged(boardId, itemId, 'approve'), body);

export const rejectStagedActions = (
  boardId: string,
  itemId: string,
  body: { approval_id: string; reason?: string },
) => apiPost<{ replayed: boolean }>(staged(boardId, itemId, 'reject'), body);

/** How much of the earlier agent's context a sent-back item got back. */
export type ResumeTier = 'followup' | 'session' | 'fresh';

export interface ResumeOutcome {
  dispatched: boolean;
  run_id?: string;
  detail: string;
}

/**
 * Send an item back with a question (#588 Phase 6).
 *
 * `note` is REQUIRED by the server, and rightly so: the agent is about to work
 * this again and the note is the only thing telling it what to change. The
 * response says whether it was re-dispatched and how much context survived —
 * never assume it did.
 */
export const sendBackStagedActions = (
  boardId: string,
  itemId: string,
  body: { approval_id: string; note: string },
) => apiPost<{ replayed: boolean; resume?: ResumeOutcome }>(
  staged(boardId, itemId, 'send-back'), body);

/** Edit is the escape hatch between approve-as-written and reject. It is NOT
 *  itself a decision — the item stays open and still has to be approved. */
export const editStagedAction = (
  boardId: string,
  itemId: string,
  body: { action_id: string; params: Record<string, unknown> },
) => apiPost<StagedRecord>(staged(boardId, itemId, 'edit'), body);

/** A named, already-validated `select` (#588 Phase 7). Stored cleaned, so a
 *  saved strategy can never be one the run route would reject. */
export type BoardSelect = Record<string, unknown>;

export interface StrategiesResult {
  strategies: Record<string, BoardSelect>;
  orders: string[];
}

export interface StrategyPreview {
  select: BoardSelect;
  matched: number;
  would_work: number;
  skipped_already_processed: number;
  held_by_another_run: number;
  listing_complete: boolean;
  truncation_reason: string;
  sample: {
    id: string;
    key: string;
    title: string;
    status: string | null;
    priority: string | null;
  }[];
}

export interface BoardMetrics {
  board_id: string;
  dispositions: Record<string, number>;
  decisions: Record<string, number>;
  decided: number;
  approved: number;
  /** NULL when nothing has been decided. Not zero — a board nobody has
   *  reviewed and a board where everything was rejected are different facts,
   *  and rendering both as 0% would say the wrong one. */
  approval_rate: number | null;
  edited_before_approval: number;
  open: number;
  /** Software Factory throughput KPIs (#1030-#1032). */
  in_flight?: number;
  shipped?: number;
  verified_total?: number;
  verified_first_pass?: number;
  first_pass_check_rate?: number | null;
  check_pass_rate?: number | null;
  prs_opened?: number;
  prs_merged?: number;
}

export const listBoardStrategies = (boardId: string) =>
  apiGet<StrategiesResult>(`/api/boards/${encodeURIComponent(boardId)}/strategies`);

export const saveBoardStrategy = (
  boardId: string,
  body: { name: string; select: BoardSelect },
) => apiPost<{ strategies: Record<string, BoardSelect> }>(
  `/api/boards/${encodeURIComponent(boardId)}/strategies`, body);

export const deleteBoardStrategy = (boardId: string, name: string) =>
  apiDelete<{ strategies: Record<string, BoardSelect> }>(
    `/api/boards/${encodeURIComponent(boardId)}/strategies/${encodeURIComponent(name)}`);

/** What a run with this selection WOULD work — before spending N agents to
 *  find out. Runs the same `select_items` a real run runs. */
export const previewBoardStrategy = (boardId: string, select: BoardSelect) =>
  apiPost<StrategyPreview>(
    `/api/boards/${encodeURIComponent(boardId)}/strategies/preview`, { select });

export const getBoardMetrics = (boardId: string) =>
  apiGet<BoardMetrics>(`/api/boards/${encodeURIComponent(boardId)}/metrics`);

export interface StartRunBody {
  mode?: 'propose' | 'autonomous';
  concurrency?: number;
  select?: Record<string, unknown>;
  stop_on?: Record<string, number>;
  /** A git checkout the agents work in (#701). Omit for a tracker-only run. */
  workdir?: string;
  /** Give every item its own worktree on its own branch. */
  isolate?: boolean;
  base_ref?: string;
  /** Run confirmed project checks deterministically in each item's worktree (#1030). */
  verify?: boolean;
  max_check_retries?: number;
  /** Push & open a PR from each verified item branch (#1031). */
  deliver?: DeliverMode;
}

export const listBoards = () =>
  apiGet<{ boards: Board[]; handoff_enabled?: boolean }>('/api/boards');

export const getBoard = (id: string) =>
  apiGet<Board>(`/api/boards/${encodeURIComponent(id)}`);

export const getBoardItems = (id: string) =>
  apiGet<BoardItemsResult>(`/api/boards/${encodeURIComponent(id)}/items`);

export const createBoard = (connector: Record<string, unknown>) =>
  apiPost<Board>('/api/boards', connector);

export const updateBoard = (id: string, connector: Record<string, unknown>) =>
  apiPut<Board>(`/api/boards/${encodeURIComponent(id)}`, connector);

export const deleteBoard = (id: string) =>
  apiDelete<{ ok: boolean }>(`/api/boards/${encodeURIComponent(id)}`);

/** The verification oracle: runs the SAME engine production uses, so a
 *  connector that passes here has demonstrably worked rather than been
 *  asserted to work. */
export const testFetchBoard = (id: string, maxPages?: number) =>
  apiPost<BoardTestFetchResult>(
    `/api/boards/${encodeURIComponent(id)}/test-fetch`,
    maxPages ? { max_pages: maxPages } : {},
  );

// ── templates ──────────────────────────────────────────────────────────────

/** One blank in a template, and enough to render a field for it. `token` is
 *  the literal ALL-CAPS text sitting in the connector; the server substitutes
 *  it — never the browser, because these land inside URL paths and Jira's JQL
 *  string, where a stray space is a valid query against a different board. */
export interface TemplatePlaceholder {
  token: string;
  label: string;
  help: string;
  example: string;
}

/** What the operator must paste, or null when the workspace already brokers
 *  it (GitHub). Comes from the server so the form and the connector's own
 *  `auth` block cannot drift into asking for the wrong shape. */
export interface TemplateCredential {
  name: string;
  format: 'token' | 'basic';
  username_label: string;
  secret_label: string;
  help: string;
}

export interface BoardTemplate {
  id: string;
  display_name: string;
  vendor: string;
  actions: string[];
  needs: string[];
  placeholders: TemplatePlaceholder[];
  credential: TemplateCredential | null;
  /** Always false. A template has demonstrated nothing; only test-fetch has. */
  verified: boolean;
  note: string;
}

export const listBoardTemplates = () =>
  apiGet<{ templates: BoardTemplate[] }>('/api/boards/templates');

/** Template + answers → a connector, unsaved. Deliberately separate from
 *  create so what gets persisted is the same validated payload any other
 *  author would POST. */
export const fillBoardTemplate = (
  templateId: string,
  body: { values: Record<string, string>; id?: string; display_name?: string },
) =>
  apiPost<{ connector: Record<string, unknown>; verified: boolean }>(
    `/api/boards/templates/${encodeURIComponent(templateId)}/fill`,
    body,
  );

// ── credentials ────────────────────────────────────────────────────────────

export const listBoardCredentials = () =>
  apiGet<{ credentials: BoardCredential[] }>('/api/boards/credentials');

/** Save one. An empty `secret` on an existing name keeps the stored value, so
 *  a username can be corrected without re-typing a token the UI never showed. */
export const saveBoardCredential = (
  name: string,
  body: { secret?: string; format?: 'token' | 'basic'; username?: string },
) =>
  apiPut<{ credentials: BoardCredential[] }>(
    `/api/boards/credentials/${encodeURIComponent(name)}`,
    body,
  );

export const deleteBoardCredential = (name: string) =>
  apiDelete<{ ok: boolean }>(
    `/api/boards/credentials/${encodeURIComponent(name)}`,
  );

// ── runs ───────────────────────────────────────────────────────────────────

export const listBoardRuns = (boardId: string) =>
  apiGet<{ runs: BoardRunSummary[] }>(
    `/api/boards/${encodeURIComponent(boardId)}/runs`,
  );

export const getBoardRun = (boardId: string, runId: string) =>
  apiGet<BoardRun>(
    `/api/boards/${encodeURIComponent(boardId)}/runs/${encodeURIComponent(runId)}`,
  );

export const startBoardRun = (boardId: string, body: StartRunBody) =>
  apiPost<BoardRun>(`/api/boards/${encodeURIComponent(boardId)}/runs`, body);

/** Stops CLAIMING; items already dispatched finish. Killing a build mid-write
 *  leaves a half-applied multi-step action, which is worse than one extra
 *  comment. */
export const stopBoardRun = (boardId: string, runId: string) =>
  apiPost<{ ok: boolean; detail: string }>(
    `/api/boards/${encodeURIComponent(boardId)}/runs/${encodeURIComponent(runId)}/stop`,
    {},
  );

/** Why a run's concurrency is lower than what was asked for, or ''. */
/** "started by nightly-ai" for a trigger-started run; '' otherwise. */
export function startedByLabel(run: Pick<BoardRunSummary, 'trigger'>): string {
  return run.trigger?.id ? `started by ${run.trigger.id}` : '';
}

export function clampLabel(run: {
  concurrency: number;
  requested_concurrency: number;
  clamp_reason: string;
}): string {
  if (!run.clamp_reason || run.concurrency >= run.requested_concurrency) return '';
  return run.clamp_reason;
}

/** Human-readable reason a listing stopped short, for the UI banner. */
export function truncationLabel(result: {
  complete: boolean;
  truncation_reason: string;
}): string {
  if (result.complete) return '';
  switch (result.truncation_reason) {
    case 'full_page_no_pagination_metadata':
      return 'The source returned a full page with no next-page signal, so there may be more items we could not see.';
    case 'max_pages':
      return 'Stopped at the page limit — this source has more items than were read.';
    case 'cursor_expired':
      return 'The source’s pagination cursor expired mid-read, so this list is partial.';
    case 'items_path_not_found':
      return 'The connector’s items_path did not match the response shape.';
    default:
      if (result.truncation_reason.startsWith('http_')) {
        return `The source returned ${result.truncation_reason.replace('http_', 'HTTP ')}.`;
      }
      return 'This list may be incomplete.';
  }
}

// ── labels for the states a human actually watches ─────────────────────────
//
// Run-item states and dispositions are wire enums, and the UI had been
// rendering them raw: a reviewer read `needs_rescoping` and a run table said
// `claimed` with no hint that it meant "a worker has it but has not started".
// They are spelled out here, once, so the Runs table, the review queue and the
// mobile card list cannot drift into three different vocabularies.

/** Where a run item is, in words. */
export function runItemStateLabel(state: RunItemState): string {
  switch (state) {
    case 'pending': return 'queued';
    case 'claimed': return 'starting';
    case 'working': return 'working';
    case 'done': return 'done';
    case 'failed': return 'failed';
    case 'skipped': return 'skipped';
    default: return state;
  }
}

/**
 * Sort weight for a run item: what is happening now, then what is about to,
 * then what is settled.
 *
 * The table had rendered in map-insertion order, which interleaves finished
 * items between running ones — so "what is happening right now" had to be
 * found by reading every row. Live work sorts to the top because that is the
 * only part of the table that changes while you watch it.
 */
export function runItemOrder(state: RunItemState): number {
  switch (state) {
    case 'working': return 0;
    case 'claimed': return 1;
    case 'pending': return 2;
    case 'failed': return 3;
    case 'done': return 4;
    case 'skipped': return 5;
    default: return 6;
  }
}

/** True while the item is still moving — drives the spinner and the live count. */
export function isRunItemLive(state: RunItemState): boolean {
  return state === 'working' || state === 'claimed' || state === 'pending';
}

/**
 * Is this run actually working anything right now? (#712)
 *
 * `status === 'running'` alone is not enough, and the difference is
 * load-bearing: a run whose items have all settled keeps that status until
 * something finalises it, and one whose process died keeps it until the boot
 * sweep calls it `interrupted`. Treating either as in-flight would grey out
 * Start run forever on a board the server would happily run. Mirrors
 * `boards.runs.is_live` on the server, which is what actually refuses.
 */
export function isLiveRun(run: {
  status: string;
  counts?: Partial<Record<RunItemState, number>>;
}): boolean {
  if (run.status !== 'running') return false;
  // No tally to judge by (an older payload, a partial record) — trust the
  // status. Guessing "finished" from missing data would stop the progress
  // poll on a run that is genuinely working.
  if (!run.counts) return true;
  const counts = run.counts;
  return (['working', 'claimed', 'pending'] as RunItemState[]).some(
    (state) => (counts[state] ?? 0) > 0,
  );
}

/** A disposition as prose, never the raw enum. */
export function dispositionLabel(d: string | null | undefined): string {
  if (!d) return '';
  switch (d) {
    case 'completed': return 'completed';
    case 'needs_review': return 'needs review';
    case 'needs_rescoping': return 'needs rescoping';
    case 'blocked': return 'blocked';
    case 'rejected': return 'rejected';
    case 'failed': return 'failed';
    default: return d.replace(/_/g, ' ');
  }
}

/**
 * Evidence values come back as arbitrary JSON, and a non-scalar one had been
 * going through `String(value)` — which renders an object as the notorious
 * `[object Object]` chip. Anything that is not a scalar is shown as compact
 * JSON instead, because an unreadable chip is worse than a long one.
 */
export function evidenceValueLabel(value: unknown): string {
  if (value === null || value === undefined) return '—';
  if (typeof value === 'string') return value;
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  if (Array.isArray(value)) return value.map((v) => evidenceValueLabel(v)).join(', ');
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}

/** "4s", "2m 10s", "1h 3m" — elapsed, at the precision a watcher cares about. */
export function elapsedLabel(fromSeconds: number, nowMs: number = Date.now()): string {
  if (!fromSeconds) return '';
  const secs = Math.max(0, Math.round(nowMs / 1000 - fromSeconds));
  if (secs < 60) return `${secs}s`;
  const mins = Math.floor(secs / 60);
  if (mins < 60) return `${mins}m ${secs % 60}s`;
  return `${Math.floor(mins / 60)}h ${mins % 60}m`;
}
