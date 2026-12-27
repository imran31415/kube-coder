import type { ContextGauge } from './contextGauge';
import { apiGet, apiPost, apiDelete } from './client';
import { coerceMemoryTrace } from './memory';
import type { HvEvent } from '../routes/hypervisor/transcript';

/**
 * Hypervisor — the workspace-aware chat tab. Thin client for the /api/hypervisor
 * facade. A "thread" is a structured agent session (hypervisor_session.py): the
 * selected CLI runs in machine-readable streaming mode and the server returns a
 * canonical event stream, which the chat renders directly. No terminal, no pane
 * scraping. See charts/workspace/server.py handle_hypervisor_*.
 */

export interface HypervisorAssistant {
  id: string;
  label: string;
  default?: boolean;
  model?: string;
  /** Selectable models for the in-chat model switcher (#308), default first.
   *  Empty/absent → the assistant offers no model choice (switcher hidden). */
  models?: string[];
  /** Reasoning-effort axis (#362): the canonical 5-stop levels to show
   *  (low/medium/high/xhigh/max). Empty/absent → no effort knob (selector
   *  hidden). `effort` is the default level; `effortCap` is the highest level
   *  the assistant honours natively — a pick above it is clamped, so the UI
   *  can show an honest "runs <cap>" hint. */
  efforts?: string[];
  effort?: string;
  effortCap?: string;
  /** Zero-cost provider (e.g. opencode-zen, #395) — drives the "free" marker. */
  free?: boolean;
  /** Provider may train on submitted data (Zen free models, #395) — drives the
   *  in-chat data-training disclosure note. */
  trainingDisclosure?: boolean;
  /** False when the assistant is installed but not authenticated (#702) — still
   *  listed and selectable, but no turn may be sent until `needs` is saved in
   *  Settings. Absent is read as ready (older server payloads). */
  ready?: boolean;
  /** The provider key a not-ready entry is waiting for, e.g. DEEPSEEK_API_KEY. */
  needs?: string;
}

/** One entry in the composer's `/` picker: an invocable skill or a custom
 *  Claude slash command. `name` is the bare token (no leading slash); the
 *  composer inserts `/<name> ` and Claude expands it on the turn. */
export interface HypervisorCommand {
  name: string;
  kind: 'command' | 'skill';
  description: string;
  argument_hint: string;
  scope: string;
}

export interface HypervisorRealtimeVoice {
  enabled: boolean;
  available: boolean;
  provider: 'openai' | 'gemini';
  voice: string;
  model: string;
}

export interface HypervisorConfig {
  authHelp?: Record<string, { label: string; instructions: string }>;
  enabled: boolean;
  defaultAssistant: string;
  workdir: string;
  readOnly: boolean;
  assistants: HypervisorAssistant[];
  /** Slash-command / skill picker source (issue #302). Claude-scoped today —
   *  the composer shows the picker only when the selected agent is `claude`. */
  commands?: HypervisorCommand[];
  /** Server-side speech-to-text availability (cloud OpenAI or loopback local Whisper). */
  stt?: boolean;
  /** Resolved server STT mode (#1066, slice 2). */
  sttMode?: 'local' | 'cloud';
  /** Opt-in Realtime Voice mode status (#1066, slice 2). */
  realtimeVoice?: HypervisorRealtimeVoice;
}

export type ThreadStatus = 'idle' | 'running' | 'error' | 'unknown';

export interface HypervisorThread {
  id: string;
  title: string;
  assistant: string | null;
  // The thread's selected model when its assistant offers a choice (#308);
  // '' when none. Reflected by the in-chat switcher when the thread is open.
  model?: string;
  // The thread's reasoning effort when its assistant offers one (#362); '' when
  // none. Reflected by the in-chat effort selector when the thread is open.
  effort?: string;
  status: ThreadStatus;
  created_at: number | null;
  updated_at: number | null;
  // Persona binding (#465): '' for a plain chat, 'cto' for an AI-CTO thread;
  // project_id present only when bound. Lets the CTO page filter its list.
  persona?: string;
  project_id?: string;
  // Board binding (#588/#589): the external board and the ONE item this thread
  // is working, '' when unbound. What lets /board find the chat it already
  // opened for an item instead of starting a second one (#730).
  board_id?: string;
  board_item_id?: string;
  // The folder the thread was created in (#637) — fixed for the thread's
  // lifetime. Shown in the sidebar and reflected by the Folder picker when
  // the thread is open.
  workdir?: string;
  // Present (unix seconds) only on soft-deleted threads in the trash view.
  deleted_at?: number | null;
  // Context-window + prompt-cache gauge for the latest turn (#946); null until
  // a measured turn has finished (and for assistants that report no usage).
  context_gauge?: ContextGauge | null;
}

/** Filter for GET /api/hypervisor/threads (#465). No filter → all threads;
 *  persona 'cto' → CTO threads (optionally scoped to one project); 'default' →
 *  plain Hypervisor threads only. */
export interface ThreadFilter {
  persona?: 'cto' | 'default';
  project?: string;
}

/** Where a thread's rendered transcript came from: `session_log` = parsed from
 *  Claude Code's own JSONL session log (structured, complete); `capture` = the
 *  live events.jsonl stream capture (the fallback, successor to pane scraping). */
export type TranscriptSource = 'session_log' | 'capture';

export interface ThreadDetail {
  thread: HypervisorThread;
  events: HvEvent[];
  source?: TranscriptSource;
}

/** Semantic category the backend assigns each tool call so the panel can
 *  surface high-signal side-effects (sub-builds, sub-agents, …) distinctly. */
export type ActivityCategory =
  | 'build'
  | 'subagent'
  | 'app'
  | 'memory'
  | 'task'
  | 'tool';

/** One normalized entry in the observability timeline (server-side
 *  build_activity). `kind` discriminates the shape. */
export interface ActivityEntry {
  kind: 'tool' | 'tool_result_orphan' | 'error' | 'status';
  seq: number;
  ts: number | null;
  // kind === 'tool'
  tool?: string | null;
  /** Un-namespaced tool name (mcp__dashboard__create_task -> create_task). */
  label?: string | null;
  category?: ActivityCategory;
  input?: unknown;
  tool_id?: string | null;
  status?: 'ok' | 'error' | 'pending' | string;
  result_text?: string | null;
  result_seq?: number | null;
  duration_ms?: number | null;
  // category === 'build': the created task id, for a deep-link.
  task_id?: string | null;
  // category === 'subagent'
  subagent_type?: string | null;
  description?: string | null;
  // kind === 'tool_result_orphan'
  tool_use_id?: string | null;
  // kind === 'error'
  text?: string | null;
}

export interface ActivityCounts {
  tool_calls: number;
  tool_results: number;
  tool_errors: number;
  errors: number;
  messages: number;
  builds: number;
  subagents: number;
}

export interface ThreadActivity {
  thread: HypervisorThread;
  timeline: ActivityEntry[];
  counts: ActivityCounts;
  /** Bounded tail of the runner.log (subprocess stderr + runner diagnostics). */
  runner_log: string;
}

export const getHypervisorConfig = () =>
  apiGet<HypervisorConfig>('/api/hypervisor/config');

export const listThreads = (filter?: ThreadFilter) =>
  apiGet<{ threads: HypervisorThread[] }>('/api/hypervisor/threads', {
    persona: filter?.persona,
    project: filter?.project,
  }).then((r) => r.threads ?? []);

/** The "Recently deleted" trash view — soft-deleted threads only. */
export const listDeletedThreads = () =>
  apiGet<{ threads: HypervisorThread[] }>(
    '/api/hypervisor/threads?deleted=1',
  ).then((r) => r.threads ?? []);

export const createThread = (opts: {
  message?: string;
  // Sidebar title (#924). Omitted → the server titles the chat by `message`.
  title?: string;
  assistant?: string;
  workdir?: string;
  model?: string;
  // Reasoning effort (#362): canonical level, applied from turn 1.
  effort?: string;
  // AI CTO (#465): persona 'cto' + the bound project id.
  persona?: string;
  project_id?: string;
  // Board Processor (#588/#589): persona 'board' + the item it works. The
  // server drops the binding (and with it the exported KC_BOARD_* env) when
  // the board is unknown, so a stale id degrades to a plain chat.
  board_id?: string;
  board_item_id?: string;
}) =>
  apiPost<{ thread: HypervisorThread }>('/api/hypervisor/threads', opts).then(
    (r) => r.thread,
  );

export const getThread = (id: string, since = 0) =>
  apiGet<ThreadDetail>(
    `/api/hypervisor/threads/${encodeURIComponent(id)}?since=${since}`,
  );

/** Per-thread observability: normalized activity timeline + runner.log tail. */
export const getThreadActivity = (id: string) =>
  apiGet<ThreadActivity>(
    `/api/hypervisor/threads/${encodeURIComponent(id)}/activity`,
  );

/** The memories this chat used, and how (#955). */
export const getThreadMemory = (id: string) =>
  apiGet<unknown>(`/api/hypervisor/threads/${encodeURIComponent(id)}/memory`)
    .then(coerceMemoryTrace);

export const sendThreadMessage = (id: string, message: string) =>
  apiPost<{ ok: boolean }>(
    `/api/hypervisor/threads/${encodeURIComponent(id)}/messages`,
    { message },
  );

export const renameThread = (id: string, title: string) =>
  apiPost<{ thread: HypervisorThread }>(
    `/api/hypervisor/threads/${encodeURIComponent(id)}/rename`,
    { title },
  ).then((r) => r.thread);

/** Switch a live thread's model (#308). Takes effect on the next turn. */
export const setThreadModel = (id: string, model: string) =>
  apiPost<{ thread: HypervisorThread }>(
    `/api/hypervisor/threads/${encodeURIComponent(id)}/model`,
    { model },
  ).then((r) => r.thread);

/** Switch a live thread's reasoning effort (#362). Takes effect on the next
 *  turn (each adapter reads it fresh at build). */
export const setThreadEffort = (id: string, effort: string) =>
  apiPost<{ thread: HypervisorThread }>(
    `/api/hypervisor/threads/${encodeURIComponent(id)}/effort`,
    { effort },
  ).then((r) => r.thread);

/** File a chat into a project, or clear the binding with '' (#358). Takes
 *  effect on the next turn (the turn env's KC_PROJECT_ID, and with it the
 *  project's memory namespace scope). Rejected for a CTO thread, whose project
 *  is fixed at creation. */
export const setThreadProject = (id: string, projectId: string) =>
  apiPost<{ thread: HypervisorThread }>(
    `/api/hypervisor/threads/${encodeURIComponent(id)}/project`,
    { project_id: projectId },
  ).then((r) => r.thread);

export const stopThread = (id: string) =>
  apiPost<{ ok: boolean; stopped: boolean }>(
    `/api/hypervisor/threads/${encodeURIComponent(id)}/stop`,
  );

export const deleteThread = (id: string) =>
  apiDelete<{ ok: boolean }>(`/api/hypervisor/threads/${encodeURIComponent(id)}`);

/** Undo a soft-delete: clears deleted_at so the chat reappears in the list. */
export const restoreThread = (id: string) =>
  apiPost<{ ok: boolean; restored: boolean }>(
    `/api/hypervisor/threads/${encodeURIComponent(id)}/restore`,
  );

// ── Linked work (#1157) ────────────────────────────────────────────────────
/** Where a linked item stands, for the collapsed summary. */
export type LinkedPhase = 'waiting' | 'running' | 'done';

export interface LinkedPr {
  number: number;
  /** https only; '' when the record had none. */
  url: string;
  repo: string;
  state?: string;
}

interface LinkedBase {
  /** `build:<task>` / `factory_run:<run>` / `watcher:<id>`: stable per row. */
  id: string;
  title: string;
  phase: LinkedPhase;
  failed: boolean;
  /** Epoch seconds. */
  created_at: number | null;
  /** Epoch seconds; null while it is still live. */
  ended_at: number | null;
}

export interface LinkedBuild extends LinkedBase {
  kind: 'build';
  task_id: string;
  status: string;
  assistant: string;
  model: string;
  branch: string;
  worktree: string;
  waiting_reason: string;
  /** The chat holds a live `task` watcher on it. */
  watched: boolean;
  pr: LinkedPr | null;
  /** `origin`: the chat dispatched it. `watcher`: the chat only watches it. */
  linked_by: 'origin' | 'watcher';
}

export interface LinkedRunItem {
  id: string;
  key: string;
  title: string;
  state: string;
  task_id: string;
  pr: LinkedPr | null;
}

export interface LinkedFactoryRun extends LinkedBase {
  kind: 'factory_run';
  run_id: string;
  board_id: string;
  board_name: string;
  status: string;
  counts: Record<string, number>;
  items: LinkedRunItem[];
  pr: LinkedPr | null;
  watched: boolean;
  linked_by: 'origin' | 'watcher';
}

export interface LinkedWatcher extends LinkedBase {
  kind: 'watcher';
  watcher_id: string;
  watcher_kind: string;
  target: string;
  note: string;
  /** armed | fired | delivered | timeout | cancelled */
  state: string;
  /** It ended by timing out, including a timeout persisted as `delivered`. */
  timed_out: boolean;
  outcome: string;
  expires_at: number | null;
  fired_at: number | null;
  /** It posted a notification turn into this chat. */
  delivered_turn: boolean;
}

export type LinkedItem = LinkedBuild | LinkedFactoryRun | LinkedWatcher;

export interface LinkedWorkResponse {
  thread_id: string;
  items: LinkedItem[];
  counts: Record<LinkedPhase, number>;
}

/** Everything this chat started: Builds, Factory runs, watchers. */
export const getThreadLinked = (id: string) =>
  apiGet<LinkedWorkResponse>(
    `/api/hypervisor/threads/${encodeURIComponent(id)}/linked`,
  );
