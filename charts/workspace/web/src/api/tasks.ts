import { apiGet, apiPost, apiDelete, authPrefix } from './client';
import { coerceTaskSummary, coerceTaskDetail, safeArray } from './shape';
import type { ActivityEntry, ActivityCounts } from './hypervisor';
import type { PrivilegedOp, TraceSummary } from './mission';
import { coerceMemoryTrace } from './memory';
import { prefersTouchVnc, VNC_TOUCH_PATH } from '../config/vncViewer';
import { routeHref } from '../store/router';
import type { ProviderAuth } from '../util/providerAuth';

/**
 * `terminated` (#792) is NOT a flavour of completed: the pod restarted and
 * killed the task's tmux session, so the agent never finished and never
 * reported. The server only ever writes it when the boot that launched the
 * task is not the boot that found it dead. Continue (#957) picks the work up
 * in a new Build.
 */
export type TaskStatus = 'running' | 'completed' | 'killed' | 'error' | 'terminated' | 'unknown' | 'waiting-for-input' | 'parked';

/**
 * Why a `waiting-for-input` task is parked. `idle` means no question was
 * detected, never that the work is done: detection is a screen heuristic.
 */
export type WaitingReason = 'question' | 'trust_dialog' | 'undelivered' | 'idle';

/** Short pill text per reason. Never "done" or "finished" — see WaitingReason. */
export const WAITING_REASON_LABEL: Record<WaitingReason, string> = {
  question: 'question',
  trust_dialog: 'trust dialog',
  undelivered: 'prompt unsent',
  idle: 'idle',
};
export type TaskKind = 'claude' | 'terminal' | string;

export interface MemoryInjection {
  namespace: string;
  key: string;
}

export interface TaskSummary {
  task_id: string;
  name: string | null;
  prompt: string;
  status: TaskStatus;
  created_at: number | null;
  finished_at: number | null;
  source: string | null;
  kind: TaskKind;
  /** Set when this task was spawned by another agent (agent-orchestrator). */
  parent_task_id?: string | null;
  /** Optional — bare terminal tasks (kind=='terminal') omit memory fields. */
  memory_injected?: MemoryInjection[];
  memory_injection_disabled?: boolean;
  /** Set when task is waiting for human input */
  waiting_for_input?: boolean;
  /** Last prompt or question that triggered waiting state */
  last_input_prompt?: string;
  /** Unix seconds the rendered screen last changed (drives idle/stale UI). */
  last_activity_at?: number | null;
  /**
   * Did the launch prompt actually reach the composer? `null` while the
   * delivery thread is still in flight. False with zero progress is the
   * "launched but never started" tell (#800) — on the LIST, because
   * `waiting-for-input` is also the status of a task that finished.
   */
  prompt_delivered?: boolean | null;
  /** Parked on Claude Code's folder-trust dialog rather than idle (#800). */
  stalled_at_trust_dialog?: boolean;
  /** Present only while `status` is `waiting-for-input`. */
  waiting_reason?: WaitingReason;
  /** Its provider refused it for want of a sign-in (#1142): which provider,
   *  why, where it is fixed. Masked: never the CLI's text. */
  auth_required?: ProviderAuth;
  /** Present only for a Build launched in an isolated worktree (#701). */
  worktree?: WorktreeBrief;
  /** Present only while `status` is `parked` (#928): when the idle-session
   *  reaper closed it, and the waiting reason it was parked on. */
  parked_at?: number;
  parked_reason?: WaitingReason;
  /** Whether the Build was launched with skip-permissions (#950). */
  auto_approve?: boolean;
  /** Deterministic tool/action trace summary (#950). */
  trace?: TraceSummary | null;
  /** High-risk operations detected in the Build's transcript (#950). */
  privileged_ops?: PrivilegedOp[];
}

export interface TaskActivity {
  task_id: string;
  timeline: ActivityEntry[];
  counts: ActivityCounts;
  trace: TraceSummary | null;
  auto_approve: boolean;
  privileged_ops: PrivilegedOp[];
}

/**
 * What an isolated Build changed, as recorded in task.json when it stopped or
 * when its Changes tab was last opened — lists never run git (#701).
 */
export interface WorktreeStat {
  files_changed: number;
  insertions: number;
  deletions: number;
  ahead: number | null;
  dirty: number;
  untracked: number;
  branch: string;
  at: number;
}

/** The list-safe summary of an isolated Build's worktree (#701). */
export interface WorktreeBrief {
  branch: string | null;
  port: number | null;
  path: string | null;
  removed: boolean;
  stat: WorktreeStat | null;
  /** On the Build detail only: where a retry puts the new Build, as the
   *  server's continue does (#1142). */
  slug?: string;
  source_workdir?: string;
}

/**
 * A waiting task is "stale" once it's been idle this long — escalated in the
 * UI from a gentle "your turn" amber to a stronger "needs attention" cue.
 */
export const STALE_AFTER_SECONDS = 20 * 60;

/** Seconds the task's screen has been idle, or null if unknown. */
export function idleSeconds(t: TaskSummary): number | null {
  if (typeof t.last_activity_at !== 'number') return null;
  return Math.max(0, Math.floor(Date.now() / 1000 - t.last_activity_at));
}

/**
 * True when a person should look at this waiting task. An unknown reason counts
 * (older server, or not reconciled yet): only a positive `idle` steps down.
 */
export function needsUser(t: Pick<TaskSummary, 'status' | 'waiting_reason' | 'auth_required'>): boolean {
  // A Build its provider refused (#1142) reads idle on screen, but it needs
  // the user to sign in before it can do anything.
  return t.status === 'waiting-for-input' && (t.waiting_reason !== 'idle' || !!t.auth_required);
}

/**
 * True when a task waiting on a person has been idle past the stale threshold.
 * An `idle` task is excluded: long silence is its normal state, not an alarm.
 */
export function isStaleWaiting(t: TaskSummary): boolean {
  if (!needsUser(t)) return false;
  const s = idleSeconds(t);
  return s !== null && s >= STALE_AFTER_SECONDS;
}

/** Short idle-duration label like "3m" / "1h" / "2d", or '' if unknown. */
export function idleLabel(t: TaskSummary): string {
  const s = idleSeconds(t);
  if (s === null) return '';
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m`;
  if (s < 86400) return `${Math.floor(s / 3600)}h`;
  return `${Math.floor(s / 86400)}d`;
}

export interface HookDelivery {
  state: 'delivered' | 'failed';
  attempts: number;
  status?: number;
  delivered_at?: number;
  last_error?: string;
  last_attempt_at?: number;
}

/** One tappable choice the backend parsed off the live TUI screen. `index` is
 *  the digit to send for a numbered permission menu (1, 2, 3…) or 'y'/'n' for a
 *  yes/no prompt — send it verbatim to select that option. */
export interface PromptOption {
  index: number | string;
  label: string;
}

/** A structured interactive prompt the backend detected on the task's screen
 *  (server.py parse_screen_prompt, issue #204). When present, the Send-message
 *  composer renders one quick-reply button per option so approving a tool call
 *  is one tap instead of typing into the raw terminal. */
export interface PendingPrompt {
  kind: 'choice' | 'yesno';
  question?: string | null;
  options: PromptOption[];
}

export interface TaskDetail extends TaskSummary {
  workdir?: string;
  overlaps?: BuildOverlaps | null;
  entropy_audit?: EntropyAudit | null;
  session_id?: string;
  tmux_session?: string;
  assistant?: string;
  recent_output?: string;
  // Structured interactive prompt on the live screen, or null when none — drives
  // the Send-message tab's quick-reply buttons (issue #204).
  pending_prompt?: PendingPrompt | null;
  // Completion-hook (response_url) delivery state, when a hook was attempted.
  hook_delivery?: HookDelivery;
  /** #957: the server's verdict on showing Continue. Never re-derived here. */
  can_continue?: boolean;
  /** The Build this one continues (#957). */
  continued_from?: string;
  /** The Build that continued this one after a restart (#957). */
  continued_by?: string;
  /** On a continuation (#957): the task as asked. `prompt` is the generated
   *  one the agent got, so show this one to people. */
  original_prompt?: string;
  // Server occasionally adds fields we don't model; allow them.
  [key: string]: unknown;
}

export interface AssistantOption {
  id: string;
  label: string;
  description?: string;
  default?: boolean;
  /** Zero-cost provider (e.g. opencode-zen) — drives the "free" picker marker. */
  free?: boolean;
  /** Provider may train on submitted data (Zen free models, #395) — drives the
   *  data-training disclosure note near the picker. */
  trainingDisclosure?: boolean;
  /** False when the assistant is installed but not authenticated (#702). The
   *  entry is still listed — hiding it made a working install look broken —
   *  but it cannot start a build until `needs` is saved in Settings. Absent is
   *  read as ready so an older server's payload still works. */
  ready?: boolean;
  /** The provider key a not-ready entry is waiting for, e.g. DEEPSEEK_API_KEY. */
  needs?: string;
}

export interface WorkdirOption {
  path: string;
  label?: string;
  /** The server's field name. The SPA read `is_git` for a while, which the
   *  server never sent — so "(git)" never showed (#701). */
  is_git_repo?: boolean;
}

interface ListResponse {
  tasks: TaskSummary[];
}

export const listTasks = () =>
  apiGet<ListResponse>('/api/claude/tasks').then((r) => safeArray(r.tasks).map(coerceTaskSummary));

export const getTask = (id: string) =>
  apiGet<TaskDetail>(`/api/claude/tasks/${id}`).then(coerceTaskDetail);

export const getTaskOutput = (id: string, tail?: number) =>
  apiGet<{ output: string }>(`/api/claude/tasks/${id}/output`, tail ? { tail } : undefined);

export interface CreateTaskInput {
  prompt: string;
  workdir?: string;
  assistant?: string;
  disable_memory_injection?: boolean;
  /** Run in an isolated git worktree on its own `kc/<slug>` branch (#701). */
  isolate?: boolean;
  /** Branch/tag/commit to start the worktree from (default: the folder's HEAD). */
  base_ref?: string;
  /** Name a worktree to continue in (e.g. `issue-701`) instead of a fresh one. */
  worktree_slug?: string;
}
export const createTask = (input: CreateTaskInput) => apiPost<TaskDetail>('/api/claude/tasks', input);

/** One file an isolated Build changed since its base (#701). */
export interface WorktreeFile {
  path: string;
  /** git status letter: A added, M modified, D deleted, ? untracked. */
  status: string;
  added: number | null;
  deleted: number | null;
  binary: boolean;
  /** Not committed yet (still only in the working tree). */
  uncommitted: boolean;
}

export interface WorktreeStatus {
  branch: string;
  head_sha: string;
  detached: boolean;
  ahead: number | null;
  behind: number | null;
  dirty: number;
  untracked: number;
  files_changed: number;
  insertions: number;
  deletions: number;
  files: WorktreeFile[];
  truncated: boolean;
  base_known: boolean;
  computed_at: number;
}

/** Where an isolated Build lives — fixed at launch. */
export interface TaskWorktree {
  path: string;
  slug: string;
  branch: string;
  port: number | null;
  repo_root: string;
  repo_key: string;
  source_workdir: string;
  subdir: string;
  base_ref: string;
  base_sha: string;
  created_at: number | null;
  removed_at: number | null;
  reused?: boolean;
}

/** Why Remove is unavailable, or '' when it is. `dirty` means "only with force". */
export type WorktreeRemoveBlock = '' | 'live' | 'dirty' | 'repo_missing' | 'removed';

/** One parallel isolated Build editing overlapping files on the same repo (#945). */
export interface BuildOverlapPeer {
  task_id: string;
  title: string;
  branch: string;
  status: string;
  files: string[];
  conflicting_files: string[];
  conflict: boolean;
  severity: 'overlap' | 'conflict';
}

/** One entry in the suggested merge order across parallel isolated Builds (#945). */
export interface MergeOrderEntry {
  task_id: string;
  title: string;
  branch: string;
  status: string;
  ready: boolean;
  conflicts: number;
  overlaps: number;
  files_changed: number;
  reason: string;
}

/** Overlap and predicted merge-conflict summary for an isolated Build (#945). */
export interface BuildOverlaps {
  peers: BuildOverlapPeer[];
  has_conflict: boolean;
  conflict_count: number;
  overlap_count: number;
  merge_order: MergeOrderEntry[];
  computed_at: number;
}

/** One deterministic entropy audit finding (#953). */
export interface EntropyFinding {
  category: 'test_weakening' | 'file_residue' | 'dependency_churn' | 'workflow' | 'docs_drift' | 'code_residue' | string;
  severity: number;
  path: string;
  summary: string;
  detail?: string;
  excludable?: boolean;
  packages?: { added: string[]; removed: string[]; bumped: string[] };
}

/** Deterministic entropy audit report for a Build diff / snapshot (#953). */
export interface EntropyAudit {
  version?: number;
  max_severity: number;
  scores: Record<string, number>;
  findings: EntropyFinding[];
  test_weakening: boolean;
  unsafe: boolean;
  acknowledged: boolean;
  excluded_files?: string[];
  fingerprint?: string;
  computed_at?: number;
}

export interface TaskWorktreeView {
  task_id: string;
  worktree: TaskWorktree;
  exists: boolean;
  repo_exists: boolean;
  branch_exists: boolean;
  owner_task_id: string;
  /** Some live task is working in the folder — its owner, or another (#791). */
  live: boolean;
  status: WorktreeStatus | null;
  status_error: string;
  push_remote: string | null;
  push_command: string | null;
  remove_blocked: WorktreeRemoveBlock;
  /** Parallel isolated Builds touching the same files (#945). */
  overlaps?: BuildOverlaps | null;
  /** Deterministic entropy audit of this Build's changes (#953). */
  entropy_audit?: EntropyAudit | null;
}

export interface WorktreeDiff {
  file: string;
  diff: string;
  truncated: boolean;
  binary: boolean;
  status: string;
}

export interface WorktreeRemoved {
  removed: boolean;
  already?: boolean;
  branch?: string;
  branch_kept?: boolean;
  delete_branch_command?: string;
}

export const getTaskWorktree = (id: string, fresh = false) =>
  apiGet<TaskWorktreeView>(`/api/claude/tasks/${id}/worktree`, fresh ? { fresh: 1 } : undefined);

export const getTaskWorktreeDiff = (id: string, file: string) =>
  apiGet<WorktreeDiff>(`/api/claude/tasks/${id}/worktree/diff`, { file });

export const removeTaskWorktree = (id: string, force = false) =>
  apiDelete<WorktreeRemoved>(`/api/claude/tasks/${id}/worktree${force ? '?force=1' : ''}`);

// submit=false pastes `prompt` into the live session's input box without
// pressing Enter (the "Paste from clipboard" flow); defaults to a normal send.
export const sendMessage = (id: string, prompt: string, submit = true) =>
  apiPost<TaskDetail>(`/api/claude/tasks/${id}/message`, { prompt, submit });

/**
 * Send one control key to the task's live tmux session.
 *
 * The same endpoint the mobile key bar uses — Escape is how a running turn is
 * interrupted, so the composer's Stop button is `sendTaskKey(id, 'escape')`
 * rather than an endpoint of its own.
 *
 * `delivered` is false when the session had already gone. That is a success,
 * not a failure: Stop is pressed while a turn is ending, so the click landing
 * just after the CLI settles is the common race, not an edge case.
 */
export const sendTaskKey = (id: string, key: string) =>
  apiPost<{ ok: boolean; key: string; delivered: boolean }>(
    `/api/claude/tasks/${id}/key`, { key });

export const renameTask = (id: string, name: string) =>
  apiPost<TaskDetail>(`/api/claude/tasks/${id}/rename`, { name });

/**
 * Reopen a parked Build's session (#928): the same Claude session, folder and
 * worktree, relaunched with `--resume`. A 429 means the busy-task cap is full.
 */
export const resumeTask = (id: string) =>
  apiPost<TaskDetail>(`/api/claude/tasks/${id}/resume`, {});

/**
 * Pick up a Build a restart stopped (#957): the server starts a NEW Build in
 * the same folder and returns it. An error carries one short sentence meant
 * to be shown as is, plus `task_id` of the existing continuation when the
 * code is `already_continued`.
 */
export const continueTask = (id: string) =>
  apiPost<TaskDetail>(`/api/claude/tasks/${id}/continue`, {});

export const killTask = (id: string) => apiDelete<{ ok: true }>(`/api/claude/tasks/${id}`);

/**
 * Wire the workspace's ttyd entrypoint to this task's tmux session before
 * opening /oauth/terminal/. Without this, /oauth/terminal/ drops the user
 * into a fresh bash shell instead of attaching to the task.
 */
export const prepareTerminal = (id: string) =>
  apiPost<{ ok: true; tmux_session?: string }>(`/api/claude/tasks/${id}/prepare-terminal`, {});

// Toggle tmux copy-mode for a task. Replaces the user holding Ctrl+B [
// to scroll and `q` to exit — the SPA's Scroll-mode button POSTs here so
// arrow keys / Page Up / mouse wheel land on copy-mode navigation
// instead of being eaten by Claude TUI's prompt.
export const setScrollMode = (id: string, action: 'enter' | 'exit') =>
  apiPost<{ ok: true; mode: 'enter' | 'exit' }>(
    `/api/claude/tasks/${id}/scroll-mode`,
    { action },
  );

// Drive copy-mode scrolling server-side. Touch clients (mobile) emit no wheel
// events, so xterm's wheel->arrow conversion inside the ttyd iframe never
// fires; instead the mobile scroll overlay POSTs a direction here. Requires
// scroll mode (copy-mode) to already be active. `lines` scrolls multiple lines
// per gesture.
export const scrollTerminal = (
  id: string,
  direction: 'up' | 'down' | 'page-up' | 'page-down',
  lines = 1,
) =>
  apiPost<{ ok: true }>(`/api/claude/tasks/${id}/scroll-mode`, {
    action: direction,
    lines,
  });

/** Absolute URL for the ttyd iframe; cache-busts on each open. Uses the
 *  deployment's auth prefix (empty under basic auth, /oauth behind oauth2). */
export const terminalUrl = () => `${authPrefix()}/terminal/?t=${Date.now()}`;

/**
 * The WebSocket path noVNC must ask for, relative to the host root.
 *
 * noVNC does NOT derive this from the page's own directory. `app/ui.js` reads
 * the `path` setting (default `'websockify'`) and builds the socket URL as
 * `wss://<host>:<port>/<path>` — so a viewer served from
 * `/oauth/vnc-direct/vnc.html` still asks for `/websockify` at the root
 * unless it is told otherwise. In oauth2 mode no such route exists (the
 * websockify ingress is `/oauth/websockify`, so that oauth2-proxy actually
 * sees the request), the catch-all `/` ingress sends it to the dashboard on
 * 6080 instead, and server.py 404s it because `/websockify` is one of its
 * NON_SPA_PREFIXES. The VNC tab then reports "Failed to connect to server"
 * while websockify's own log stays empty, because nothing ever reached it.
 *
 * No leading slash: noVNC concatenates `'/' + path`. Under basic auth the
 * prefix is empty and this returns plain `websockify`, which is exactly the
 * default — so that mode keeps its existing, working behaviour.
 */
export const vncWsPath = (prefix = authPrefix()) =>
  `${prefix.replace(/^\/+/, '')}${prefix ? '/' : ''}websockify`;

/** Absolute URL for the stock noVNC viewer (the desktop default). */
export const classicVncUrl = () =>
  `${authPrefix()}/vnc-direct/vnc.html?path=${encodeURIComponent(vncWsPath())}` +
  `&autoconnect=true&resize=scale&view_clip=true&t=${Date.now()}`;

/**
 * URL of the dashboard's touch VNC viewer (#1113). It is an SPA route, so it
 * keeps whatever prefix this page was served under; it opens its WebSocket on
 * the same `vncWsPath()` stock noVNC uses, behind the same auth.
 */
export const touchVncUrl = () => `${routeHref(VNC_TOUCH_PATH)}?t=${Date.now()}`;

/**
 * URL for the VNC viewer this browser should get: the touch viewer on a
 * coarse-pointer device (phone, tablet, the mobile app's WebView) or when
 * chosen, stock noVNC otherwise. See config/vncViewer.ts.
 */
export const vncUrl = () => vncUrlFor(prefersTouchVnc() ? 'touch' : 'classic');

/** URL for a specific viewer, regardless of the stored preference. */
export const vncUrlFor = (kind: 'touch' | 'classic') =>
  (kind === 'touch' ? touchVncUrl() : classicVncUrl());

/** URL that opens code-server at `folder`, via the deployment's auth prefix
 *  (empty under basic auth, /oauth behind the oauth2 ingress). */
export const vscodeUrl = (folder = '/home/dev') =>
  `${authPrefix()}/vscode/?folder=${encodeURIComponent(folder)}`;

/** URL that opens T3 Code via server.py's authenticated /api/t3-proxy/ route
 *  (auto-bootstraps a browser session cookie on first open). */
export const t3Url = () => `${authPrefix()}/api/t3-proxy/`;

/**
 * Tell the in-pod kiosk Chrome to navigate to localhost:<port>. The dashboard
 * never touches port-forwarding — the in-pod browser is already on the X
 * display, so noVNC immediately reflects the new page. See server.py:3769
 * (open_localhost in server.py).
 */
export const openLocalhostPort = (port: number, path = '/') =>
  apiPost<{ ok: true } | { error: string }>('/api/open-localhost', { port, path });

/** Spawn the in-pod kiosk Chrome (or fallback browser). See server.py:3718. */
export const launchInPodBrowser = () =>
  apiPost<{ ok: true } | { error: string }>('/api/launch-chrome', {});

/**
 * Register a plain-bash task before opening ttyd, so the bare terminal
 * session shows up in the task list and can be re-attached if its tab is
 * closed. See server.py:handle_claude_create_terminal_task (called by the
 * legacy dashboard's openTerminal()).
 */
export const createTerminalTask = () =>
  apiPost<TaskDetail>('/api/claude/tasks/terminal', {});

export const listAssistants = () => apiGet<{ assistants: AssistantOption[] }>('/api/claude/assistants').then((r) => r.assistants);

export const listWorkdirs = () => apiGet<{ dirs: WorkdirOption[] }>('/api/workspace/dirs').then((r) => r.dirs);

/** Structured tool/action trace for a Build in the same shape as thread activity (#950). */
export const getTaskActivity = (taskId: string) =>
  apiGet<TaskActivity>(`/api/claude/tasks/${encodeURIComponent(taskId)}/activity`);

/** The memories this Build used, and how (#955). */
export const getTaskMemory = (taskId: string) =>
  apiGet<unknown>(`/api/claude/tasks/${encodeURIComponent(taskId)}/memory`)
    .then(coerceMemoryTrace);
