/** Shared API types mirroring server.py's JSON shapes. */

import type { ProviderAuth } from '../util/providerAuth';

export type WaitingReason = 'question' | 'trust_dialog' | 'undelivered' | 'idle';

export interface TaskSummary {
  id: string;
  prompt: string;
  status: string; // running | waiting | done | error | killed
  assistant?: string;
  workdir?: string;
  created_at?: number;
  updated_at?: number;
  waiting_for_input?: boolean;
  /** Present only while waiting. `idle` means no question was detected, not done. */
  waiting_reason?: WaitingReason;
  /** Its provider refused it for want of a sign-in (#1142). Masked. */
  auth_required?: ProviderAuth;
  /** Present only for a Build running in an isolated worktree (#701). */
  worktree?: WorktreeBrief;
  /** A restart stopped it and it can be continued (#957). Set on the detail. */
  can_continue?: boolean;
  /** The interrupted Build this one continues (#957). */
  continued_from?: string;
  /** The new Build that continued this one (#957). */
  continued_by?: string;
}

/** What an isolated Build changed — recorded server-side, no git on a list. */
export interface WorktreeStat {
  files_changed: number;
  insertions: number;
  deletions: number;
  ahead: number | null;
  dirty: number;
  untracked: number;
}

/** An isolated Build's worktree as the task list / detail carries it. The
 *  detail view is the raw task.json record, which says `removed_at`. */
export interface WorktreeBrief {
  branch?: string | null;
  port?: number | null;
  path?: string | null;
  removed?: boolean;
  removed_at?: number | null;
  stat?: WorktreeStat | null;
  /** On the detail view: where a retry puts the new Build (#1142). */
  slug?: string;
  source_workdir?: string;
}

export interface WorktreeFile {
  path: string;
  /** A added, M modified, D deleted, ? untracked. */
  status: string;
  added: number | null;
  deleted: number | null;
  binary: boolean;
  uncommitted: boolean;
}

/** GET /api/claude/tasks/<id>/worktree (#701). */
export interface TaskWorktreeView {
  task_id: string;
  worktree: {
    path: string;
    branch: string;
    port: number | null;
    base_ref: string;
    base_sha: string;
    repo_root: string;
  };
  exists: boolean;
  branch_exists: boolean;
  live: boolean;
  status: (WorktreeStat & {
    branch: string;
    behind: number | null;
    files: WorktreeFile[];
    truncated: boolean;
  }) | null;
  status_error: string;
  push_command: string | null;
  /** '' removable · 'dirty' only with force · 'live' | 'repo_missing' | 'removed' blocked */
  remove_blocked: '' | 'live' | 'dirty' | 'repo_missing' | 'removed';
}

export interface WorktreeDiff {
  file: string;
  diff: string;
  truncated: boolean;
  binary: boolean;
}

export interface TaskDetail extends TaskSummary {
  output?: string;
  tmux_session?: string;
  /** The Build's token ledger (#574); only the gauge (#946) is read here. */
  usage?: { context_gauge?: ContextGauge | null } | null;
  /** On a continuation (#957): the task as asked; `prompt` is the generated one. */
  original_prompt?: string;
}

/** A candidate working directory from /api/workspace/dirs — the top-level
 *  folders under /home/dev, newest-touched first (same source as the web
 *  pickers). Note the server field is `is_git_repo`, not the web SPA's
 *  optimistic `is_git`. */
export interface WorkdirOption {
  path: string;
  label?: string;
  is_git_repo?: boolean;
}

export interface MemoryRecord {
  namespace: string;
  key: string;
  value: string;
  tags?: string[];
  importance?: number;
  updated_at?: number;
  /** An agent reported it wrong or out of date (#956); null/absent = no. */
  review_verdict?: 'stale' | 'wrong' | null;
  review_note?: string | null;
  /** Files the value names that no longer exist (#956). */
  stale_refs?: string[];
}

/** A normalized agent skill discovered from any harness (issue #187).
 *  `systems` lists every harness (claude/opencode/…) sharing this content. */
export interface SkillRecord {
  name: string;
  description: string;
  body?: string;
  scope: string; // project | user | plugin
  systems: string[];
  user_invocable?: boolean;
  allowed_tools?: string[];
  argument_hint?: string;
  updated_at?: number;
}

/** File-manager entries (mirror /api/files/list on server.py). */
export interface FileEntry {
  name: string;
  kind: 'dir' | 'file';
  size: number;
  mtime: number;
}
export interface FileListing {
  path: string;
  entries: FileEntry[];
}

/** Preview descriptor from /api/files/preview. Text carries capped content;
 *  image/video signal an inline render via /api/files/raw; binary → download. */
export type FilePreview =
  | { kind: 'text'; path: string; mime: string; size: number; content: string; truncated: boolean }
  | { kind: 'image'; path: string; mime: string; size: number }
  | { kind: 'video'; path: string; mime: string; size: number }
  | { kind: 'binary'; path: string; mime: string; size: number; reason?: string };

export interface Metrics {
  cpu_percent: number;
  memory_used_mb: number;
  memory_total_mb: number;
  disk_used_gb: number;
  disk_total_gb: number;
  /** Managed upload storage (#556). 0 quota: no limit, or an older pod. */
  uploads_used_bytes: number;
  uploads_quota_bytes: number;
}

export interface Health {
  vscode?: boolean;
  terminal?: boolean;
  browser?: boolean;
  ok?: boolean;
}

/** Workspace deployment capabilities (mirrors GET /api/mode). */
export interface WorkspaceMode {
  readOnly?: boolean;
  authed?: boolean;
  authMode?: string;
  t3Enabled?: boolean;
  codeServerEnabled?: boolean;
  browserEnabled?: boolean;
}

/** Desktop launcher (mirrors /api/desktop — the web dashboard's Desktop tab). */
export type DesktopActionType = 'task' | 'url' | 'shell';

export interface DesktopActionTask {
  type: 'task';
  prompt: string;
  workdir?: string;
  assistant?: string;
}
export interface DesktopActionUrl {
  type: 'url';
  url: string;
  target: 'blank' | 'self';
}
export interface DesktopActionShell {
  type: 'shell';
  command: string;
  timeout?: number;
}
export type DesktopAction = DesktopActionTask | DesktopActionUrl | DesktopActionShell;

export interface DesktopItem {
  id: string;
  label: string;
  /** Emoji/text, or "icon:NAME" for a named line icon. */
  icon: string;
  /** Web-only keyboard shortcut; preserved (not editable) on mobile. */
  hotkey?: string;
  action: DesktopAction;
}

export type DesktopItemDraft = Omit<DesktopItem, 'id'>;

export type LaunchResult =
  | { kind: 'task'; task_id: string }
  | { kind: 'shell'; exit_code: number; stdout: string; stderr: string }
  | { kind: 'url'; url: string; target: 'blank' | 'self' };

/** One entry on the Applications tab (mirrors /api/apps). */
export interface AppEntry {
  port: number;
  /** Pinned name, or '' for an auto-discovered listener. */
  name: string;
  pinned: boolean;
  /** running (listening now) | stopped (pinned, not listening) | blocked (reserved port). */
  status: 'running' | 'stopped' | 'blocked';
  strip_prefix: boolean;
  /** Bind address from /proc/net/tcp, e.g. "127.0.0.1". */
  addr: string;
  /** What is behind a listening port (#988): `web` serves a page, `http`
   *  speaks HTTP but serves no page, `tcp` gave no HTTP answer, `agent` is an
   *  agent CLI's own port. null when the row is not listening; absent from
   *  servers older than #988, which the Apps screen treats as a web app. */
  kind?: AppKind | null;
  /** The process holding the socket, when the server can see it. */
  owner?: AppOwner | null;
}

export type AppKind = 'web' | 'http' | 'tcp' | 'agent';

export interface AppOwner {
  pid: number;
  /** /proc/<pid>/comm, e.g. "node", "python3", "claude". */
  comm: string;
}

// ---- Security scans (#726) --------------------------------------------------

/** Ours, not the scanner's. `failed` is deliberately not `done`: a scan that
 *  never ran produces an empty findings list, exactly like a clean pass. */
export type ScanStatus = 'running' | 'done' | 'stopped' | 'failed' | 'interrupted';

export type ScanMode = 'quick' | 'standard' | 'deep';

export const SCAN_SEVERITIES = ['critical', 'high', 'medium', 'low'] as const;
export type Severity = (typeof SCAN_SEVERITIES)[number];

/** A finding is the scanner's own record. Only the fields the UI reasons about
 *  are typed; the rest ride along and are rendered generically, so a newer
 *  scanner never has evidence silently dropped. */
export interface Finding {
  id: string;
  severity?: string;
  title?: string;
  [k: string]: unknown;
}

export interface ScanTarget {
  port: number;
  name: string;
  /** What to call the app: its name, else "<Program> app" (#1008). Older
   *  servers leave it out, so read it through `targetLabel`. */
  label?: string;
  /** What the app is, as the server sorted it: a website first. */
  kind?: 'web' | 'http' | 'tcp' | null;
  addr: string;
  /** False when the app listens on loopback only, which the scanner cannot
   *  reach — it would connect to nothing and report no problems. */
  reachable: boolean;
  reason: string;
}

export interface ScanUsage {
  requests: number;
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  cost_usd: number;
}

export interface ScanCounts {
  critical: number;
  high: number;
  medium: number;
  low: number;
  /** Severities the scanner reported that we do not recognise. Never dropped. */
  other: number;
  total: number;
}

/** The scanner's own verdict on whether it covered the app. Absent on an
 *  older record, which is "unknown" — never render unknown as a yes. */
export interface ScanCoverage {
  complete: boolean;
  caveats: string[];
}

/** The scanner's write-up, and where the file sits on the workspace. */
export interface ScanReport {
  text: string;
  /** Opaque path built by the server, shown so the file can be opened. */
  location: string;
}

export interface ScanSummary {
  id: string;
  status: ScanStatus;
  /** Why it ended, as the server classifies it ('' while running). Absent
   *  from an older server. Same codes as the dashboard's `EndReason`. */
  end_reason?: string;
  backend: string;
  target: { port: number; name: string; url: string };
  mode: ScanMode;
  model: string;
  budget_usd: number | null;
  instruction: string;
  usage: ScanUsage;
  counts: ScanCounts;
  started_at: number;
  ended_at: number | null;
  error: string | null;
  coverage?: ScanCoverage;
}

/** The report a finished scan can hand over. */
export interface ScanDownload {
  /** What the full zip is called on the dashboard. */
  name: string;
  /** What the report on its own is called, e.g. "shop-security-report.md". */
  report_name: string;
}

export interface ScanDetail extends ScanSummary {
  /** As the scanner wrote them, with secrets already removed by the server. */
  findings: Finding[];
  /** Our evidence ID for each finding, e.g. "EV-0001", keyed by finding id.
   *  Absent from an older server. */
  evidence_ids?: Record<string, string>;
  /** The finding ids to fix first, worst first. Dismissed ones are left out. */
  fix_first?: string[];
  /** Present once the scan has ended and there is a report to share. */
  download?: ScanDownload;
  /** What the USER decided, kept apart from what the scanner reported. */
  dispositions: Record<string, 'dismissed'>;
  /** One honest sentence about how it ended — never a bare "0 found". */
  summary: string;
  /** The scanner's write-up. Absent until it finishes a run. */
  report?: ScanReport;
  /** What the scanner says it did not reach. Empty when it covered the app. */
  caveats?: string[];
  /** Said only when the spending limit is what cut the scan short. */
  budget_note?: string;
}

export interface ScanInstallState {
  state: 'absent' | 'installing' | 'ready' | 'failed';
  version: string;
  error: string;
}

export interface ScanConnection {
  model: string;
  api_base: string;
  /** Whether a key is stored. The key itself never reaches the phone. */
  has_key: boolean;
  uses_subscription: boolean;
  configured: boolean;
  install: ScanInstallState;
  backend: { ok: boolean; reason: string; detail: string };
}

// ---- Mission Control (issue #425) ------------------------------------------
// One unified queue of agent work — builds, hypervisor chats and sub-agents —
// mirroring GET /api/missioncontrol/queue. Cards arrive pre-sorted by priority
// (waiting first); timestamps are unix seconds.

export type MissionCardKind = 'build' | 'chat' | 'subagent';
export type MissionCardState = 'running' | 'waiting' | 'done';

export interface MissionWaitingOption {
  index: number | string;
  label: string;
}

/** The question the agent is blocked on, when state === 'waiting'. */
export interface MissionWaitingPrompt {
  kind: 'choice' | 'yesno';
  question: string | null;
  options: MissionWaitingOption[];
}

export interface MissionCardChild {
  id: string;
  title: string;
  state: string;
}

/** One evidence chip parsed from a finished task's output tail — a test
 *  tally, tsc errors, or a PR link. `ok` null renders neutral (a link). */
export interface MissionEvidence {
  label: string;
  ok: boolean | null;
  link: string | null;
}

export interface MissionCard {
  has_worktree?: boolean;
  publication?: { stage: string | null; pr: { number: number; url: string } | null };
  /** Namespaced id, e.g. "build:<id>" | "chat:<id>" | "subagent:<id>". */
  id: string;
  /** Raw id inside the kind's own namespace (task id / thread id). */
  ref_id: string;
  kind: MissionCardKind;
  state: MissionCardState;
  title: string;
  headline: string;
  assistant: string | null;
  model: string;
  workdir: string;
  repo: string;
  branch: string;
  created_at: number | null;
  updated_at: number | null;
  finished_at: number | null;
  waiting_since: number | null;
  waiting_prompt: MissionWaitingPrompt | null;
  waiting_reason?: WaitingReason | null;
  outcome: { ok: boolean; detail: string } | null;
  /** Chips on Done cards (empty for running/waiting cards and chats). */
  evidence: MissionEvidence[];
  parent_id: string | null;
  children: MissionCardChild[];
  /** A restart stopped this Build and it can be continued (#957). */
  can_continue?: boolean;
  /** The interrupted Build this one continues (#957). */
  continued_from?: string | null;
}

/** Headline numbers for the summary row under the screen header. */
export interface MissionPulse {
  running: number;
  waiting: number;
  needs_you?: number;
  done_today: number;
  oldest_wait_s: number;
  generated_at: number;
}

export interface MissionQueue {
  cards: MissionCard[];
  pulse: MissionPulse;
}

// ── Controller (admin plane) ────────────────────────────────────────────────
// Mirrors the workspace-controller's /api/workspaces and /api/capacity/summary.

/** `sleeping`: its keeper scaled it to 0 because nobody was using it, and a
 *  visit wakes it. `stopped`: an admin scaled it to 0, and it stays off (#728). */
export type WorkspaceState = 'running' | 'sleeping' | 'stopped' | 'transitioning' | 'degraded';

/** One workspace in the controller's list (mirrors controller.py list_workspaces). */
export interface ControllerWorkspace {
  user: string;
  deployment: string;
  namespace: string;
  isolated: boolean;
  state: WorkspaceState;
  desiredReplicas: number;
  readyReplicas: number;
  /** True from a controller that tells sleeping from stopped (#728 step 5).
   *  Absent from an older one, whose "stopped" means every 0-replica
   *  workspace — so the app believes a "stopped" only alongside this. */
  sleepAware?: boolean;
  url: string | null;
  /** Short human status, e.g. "1/1 ready" or "CrashLoopBackOff". */
  detail: string;
  version: string | null;
  updateAvailable: boolean;
}

export interface ControllerWorkspacesResponse {
  namespace: string;
  workspaces: ControllerWorkspace[];
  latestVersion: string | null;
}

/** One resource rollup in the capacity summary (percent-of-cluster). */
export interface CapacityResource {
  clusterPct: number | null;
  workspacePct: number | null;
}

/** Cheap cluster-health rollup (mirrors controller.py cluster_health). */
export interface ControllerCapacity {
  generatedAt: number;
  namespace: string;
  status: 'ok' | 'warn' | 'critical' | 'unknown';
  metricsError: string | null;
  cluster: {
    nodeCount: number;
    cpu: CapacityResource;
    memory: CapacityResource;
  } | null;
}

// ---- Hypervisor chat -------------------------------------------------------
// A thread is a structured agent session; the server returns a canonical event
// stream (see charts/workspace/hypervisor_session.py) the app renders directly.
export type HvEventRole = 'user' | 'assistant' | 'system';
export type HvEventType = 'message' | 'tool_call' | 'tool_result' | 'error' | 'status' | 'choice';

export interface HvEvent {
  auth_required?: boolean;
  /** Which provider refused the turn and how to fix it (#1142). */
  auth?: unknown;
  setup_required?: boolean;
  seq: number;
  ts: number;
  role: HvEventRole;
  type: HvEventType;
  text?: string;
  tool?: { name: string; input: unknown };
  tool_id?: string;
  tool_use_id?: string;
  is_error?: boolean;
  status?: string;
  // choice events: a multiple-choice prompt (backend splits a ```choice fence
  // into this — see hypervisor_session.py). Rendered as tappable buttons.
  options?: string[];
  question?: string;
}

export interface HypervisorAssistant {
  id: string;
  label: string;
  default?: boolean;
  /** Fixed label the server shows for a single-model assistant. */
  model?: string;
  /** Selectable in-chat models (#308/#361), default first. Empty ⇒ no picker
   *  for this assistant (mirrors the web `assistantModels`). */
  models?: string[];
  /** Zero-cost provider (e.g. opencode-zen, #395) — drives the "free" marker. */
  free?: boolean;
  /** Provider may train on submitted data (Zen free models) — drives the
   *  data-training disclosure note. */
  trainingDisclosure?: boolean;
  /** False when the assistant is installed but not authenticated (#702) — still
   *  listed and selectable, but no turn may be sent until `needs` is saved in
   *  Settings. Absent is read as ready (older server payloads). */
  ready?: boolean;
  /** The provider key a not-ready entry is waiting for, e.g. DEEPSEEK_API_KEY. */
  needs?: string;
}

export interface HypervisorRealtimeVoice {
  enabled: boolean;
  available: boolean;
  provider: 'openai' | 'gemini';
  voice: string;
  model: string;
}

export interface VoiceSettingsView {
  stt_mode: 'auto' | 'local' | 'cloud';
  local_stt_url: string;
  local_stt_model: string;
  realtime_enabled: boolean;
  realtime_provider: 'openai' | 'gemini';
  realtime_voice: string;
  realtime_model: string;
  stt: {
    effective_mode: 'local' | 'cloud';
    available: boolean;
    url: string;
    model: string;
    loopback_guarded: boolean;
    error: string | null;
    default_local_url: string;
  };
  realtime: {
    enabled: boolean;
    available: boolean;
    provider: 'openai' | 'gemini';
    voice: string;
    model: string;
    providers: Record<'openai' | 'gemini', {
      ready: boolean;
      needs: string;
      default_model: string;
      voices: string[];
    }>;
  };
  readOnly?: boolean;
}

export interface LocalSttProbeResult {
  ok: boolean;
  reachable: boolean;
  url?: string;
  error?: string;
}

export interface HypervisorConfig {
  authHelp?: Record<string, { label: string; instructions: string }>;
  enabled: boolean;
  defaultAssistant: string;
  workdir: string;
  readOnly: boolean;
  assistants: HypervisorAssistant[];
  /** Whether POST /api/hypervisor/transcribe has an STT provider key or local
   *  loopback Whisper endpoint (#396, #1066 slice 2). */
  stt?: boolean;
  sttMode?: 'local' | 'cloud';
  realtimeVoice?: HypervisorRealtimeVoice;
}

export interface HypervisorThread {
  id: string;
  title: string;
  assistant: string | null;
  /** Model this thread runs on (#308), persisted server-side in the thread's
   *  meta. Drives the mobile switcher's current value when the thread reopens. */
  model?: string;
  /** Folder the thread runs in, fixed when it was created (#345/#370). The
   *  server has always sent it; mobile only started showing it with #636. */
  workdir?: string;
  status: string;
  created_at: number | null;
  updated_at: number | null;
  // AI CTO (#465): 'cto' for a CTO thread, '' for a plain chat; project_id when
  // bound. Lets the CTO screen filter its thread list.
  persona?: string;
  project_id?: string;
  // Present (unix seconds) only on soft-deleted threads in the trash view.
  deleted_at?: number | null;
  /** Context-window + prompt-cache gauge for the latest turn (#946); null
   *  until a measured turn has finished. Derived server-side. */
  context_gauge?: ContextGauge | null;
}

/** Context-window + prompt-cache gauge (#946). Every number is derived by the
 *  server (charts/workspace/context_gauge.py) so the web dashboard and this app
 *  show the same thing; util/contextGauge.ts only formats it. */
export interface ContextGauge {
  model: string;
  /** What one record is: a Hypervisor `turn`, or a Build's API `call`. */
  unit: 'turn' | 'call';
  at: number | null;
  context: {
    tokens: number;
    /** null when the model is unknown — then there is no percentage either. */
    window: number | null;
    pct: number | null;
    level: '' | 'ok' | 'high' | 'critical';
    warning: string;
  };
  cache: {
    pct: number | null;
    prev_pct: number | null;
    cold: boolean;
    cause: '' | 'first_turn' | 'model_switch' | 'system_prompt_note' | 'idle';
    cause_text: string;
  };
  split: { input: number; cache_read: number; cache_write: number; output: number };
}

// Where the rendered transcript came from — 'session_log' (Claude Code's own
// JSONL log) or 'capture' (the live events.jsonl fallback). A flip re-stamps
// event seqs, so the poll guard treats it as a content change.
export type TranscriptSource = 'session_log' | 'capture';

export interface HypervisorThreadDetail {
  thread: HypervisorThread;
  events: HvEvent[];
  source?: TranscriptSource;
}

// ---- Walkie-Talkie (internal loopback preview) -----------------------------
// Mirrors charts/workspace/web/src/api/gatewayPreview.ts and the backend
// /api/gateway/internal/* handlers (server.py). An internal loopback channel:
// messages run through the real Conversation Gateway core and come back as chat
// bubbles. Only the internal loopback transport is connected today; other
// providers will be added soon. Text/quick-reply only — no device audio.
export interface PreviewWire {
  provider?: string;
  /** Outbound provider message objects, as they'd hit the wire. */
  payloads?: unknown[];
  /** Inbound provider webhook shape. */
  inbound?: Record<string, unknown>;
  error?: string;
}

export type PreviewDirection = 'in' | 'out';
export type PreviewKind = 'message' | 'template' | 'notice';

export interface PreviewMessage {
  seq: number;
  ts: number;
  direction: PreviewDirection;
  kind: PreviewKind;
  text: string;
  quick_replies: string[];
  wire: PreviewWire | null;
  meta: Record<string, unknown>;
}

export interface PreviewState {
  available: boolean;
  messages: PreviewMessage[];
  cursor: number;
  linked: boolean;
  simulate_out_of_window: boolean;
  provider: string;
  identity: string;
  busy: boolean;
  thread_id: string | null;
}

export interface PreviewSendResult {
  ok: boolean;
  action: string;
  cursor: number;
}

export type PreviewControlAction = 'link' | 'simulate' | 'reset';

export interface PreviewControlResult {
  ok: boolean;
  linked?: boolean;
  simulate_out_of_window?: boolean;
}

// ---- Messaging gateway config (issues #328/#329/#330) ----------------------
// Data-driven provider catalog + redacted per-workspace credential store, shared
// with the web dashboard (charts/workspace/web/src/api/gateway.ts).
export interface GatewayCredentialField {
  key: string;
  label: string;
  secret: boolean;
  placeholder: string;
  help_url: string;
  required: boolean;
}

export interface GatewayProviderSpec {
  id: string;
  display_name: string;
  credential_fields: GatewayCredentialField[];
  sender_field: GatewayCredentialField;
  capabilities: { proactive: boolean; max_text_len: number; [k: string]: unknown };
}

export interface GatewayCredentialFieldState {
  set: boolean;
  hint?: string; // secret fields only, e.g. "…9999"; never the value
  value?: string; // non-secret fields only
}

export interface GatewayCredentialsView {
  configured: boolean;
  provider_id: string | null;
  sender_field?: string;
  fields: Record<string, GatewayCredentialFieldState>;
}

export interface GatewayLinkBinding {
  workspace: string;
  workspace_host: string;
  is_default: boolean;
  has_thread: boolean;
  token_set: boolean;
  bound_at: number;
}

export interface GatewayLink {
  id: string;
  channel: string;
  created_at: number;
  updated_at: number;
  bindings: GatewayLinkBinding[];
}

export interface GatewayPairingCode {
  code: string;
  expires_in: number;
  whatsapp_number: string;
  workspace: string;
}

// ---- AI CTO / Projects (#464-#467) -----------------------------------------
// Mirrors charts/workspace/web/src/api/projects.ts. A project is a thin
// registry record the server aggregates on read; the CTO chat rides the
// hypervisor with persona=cto + project_id.

export interface ProjectPulse {
  running: number;
  waiting: number;
  last_activity_at: number | null;
}

export interface Project {
  id: string;
  name: string;
  workdirs: string[];
  repo: string;
  memory_namespace: string;
  status: 'active' | 'paused' | 'archived';
  north_star: string;
  last_seen_at: number | null;
  created_at: number;
  updated_at: number;
  pulse?: ProjectPulse;
}

export interface BriefMemory {
  namespace: string;
  key: string;
  value: string;
  tags: string[];
  importance: number | null;
  updated_at: number | null;
}

export interface BriefTaskRef {
  task_id: string;
  status: string;
  prompt: string;
  workdir: string;
  assistant?: string;
  last_activity_at: number | null;
}

export interface ProjectBrief {
  project: Project;
  tasks: { running: number; waiting: number; total: number; recent: BriefTaskRef[] };
  goals: BriefMemory[];
  decisions: BriefMemory[];
  /** Known failures (#956); absent from an older server. */
  failures?: BriefMemory[];
  memories: BriefMemory[];
  git: { workdir: string; branch: string; exists: boolean }[];
  triggers: { kind: string; id: string; workdir?: string; schedule?: string }[];
  counts: {
    goals: number; decisions: number; failures?: number; memories: number; tasks: number;
  };
  brief_markdown: string;
}

// ---- Feed (#469/#470) ------------------------------------------------------
// Mirrors charts/workspace/web/src/api/feed.ts. One reverse-chronological
// stream of briefings, news, activity, and decisions.

export type FeedKind = 'briefing' | 'news' | 'activity' | 'decision';

export interface FeedLink {
  label: string;
  /** Typed internal ref: task:<id> | thread:<id> | memory:<ns>/<key>. */
  ref?: string;
  /** External URL. */
  href?: string;
}

export interface FeedItem {
  id: string;
  ts: number;
  kind: FeedKind;
  title: string;
  body_md: string;
  source: string;
  project_id: string;
  links: FeedLink[];
  waiting: boolean;
  read: boolean;
}

// ---- Triggers: webhooks + crons (#250) -------------------------------------
// Mirrors charts/workspace/web/src/api/triggers.ts and the backend's
// WebhookManager/CronManager public views (server.py). Secret material is never
// returned by the list endpoints — only `*_set` booleans — except once at
// create time (`hmac_secret_once` / `fire_token_once`).

export type TriggerKind = 'webhook' | 'cron' | 'page-watch';

export interface WebhookRecord {
  id: string;
  prompt_template: string;
  workdir?: string;
  interpolate_mode?: 'attach' | 'interpolate';
  provider?: string;
  signature_header?: string;
  signature_algo?: string;
  created_at?: number;
  /** True when an HMAC secret is configured. */
  hmac_secret_set?: boolean;
  /** True when NO secret is configured — the server then fails closed. */
  unsigned?: boolean;
  /** Returned once, on create, so the secret can be copied to the sender. */
  hmac_secret_once?: string;
  receive_url?: string;
}

export interface CronRecord {
  id: string;
  schedule: string;
  prompt_template: string;
  workdir?: string;
  timezone?: string;
  suspended?: boolean;
  created_at?: number;
  fire_token_set?: boolean;
  /** kubectl-derived status, decorated by the server (best-effort). */
  last_schedule_time?: string;
  active?: number;
}

/** A page-watch (#681): a cron whose fire is conditional on a URL's content
 *  changing. Mirrors charts/workspace/web/src/api/triggers.ts. */
export interface PageWatchRecord {
  id: string;
  url: string;
  selector?: string | null;
  schedule: string;
  prompt_template: string;
  workdir?: string;
  timezone?: string;
  include_content?: boolean;
  /** Reserved for a future JS-rendering path — always false in this version. */
  render?: boolean;
  suspended?: boolean;
  created_at?: number;
  fire_token_set?: boolean;
  redirected_from?: string;
  /** null until the first successful check has taken a baseline. */
  last_hash?: string | null;
  last_checked_at?: number | null;
  last_changed_at?: number | null;
  last_error?: string | null;
  consecutive_failures?: number;
}

/** All three trigger kinds folded into one list, the way both UIs present them. */
export interface Trigger {
  kind: TriggerKind;
  id: string;
  prompt: string;
  workdir?: string;
  created_at?: number;
  /** cron + page-watch */
  schedule?: string;
  timezone?: string;
  suspended?: boolean;
  /** webhook only */
  unsigned?: boolean;
  receive_url?: string;
  /** page-watch only */
  url?: string;
  selector?: string | null;
  last_hash?: string | null;
  last_checked_at?: number | null;
  last_changed_at?: number | null;
  last_error?: string | null;
}

export interface CreateWebhookInput {
  id: string;
  prompt_template: string;
  workdir?: string;
}

export interface CreateCronInput {
  id: string;
  schedule: string;
  prompt_template: string;
  workdir?: string;
  timezone?: string;
}

export interface CreatePageWatchInput {
  id: string;
  url: string;
  schedule: string;
  prompt_template: string;
  selector?: string;
  workdir?: string;
  timezone?: string;
  include_content?: boolean;
}

// ---- Docs (in-app documentation site, #250) --------------------------------
// Mirrors charts/workspace/web/src/api/docs.ts and the server's DocsManager:
// a manifest of sections → pages, and markdown fetched per page.

export interface DocsPageMeta {
  id: string;
  title: string;
  file: string;
  summary?: string;
}

export interface DocsSection {
  id: string;
  title: string;
  pages: DocsPageMeta[];
}

export interface DocsManifest {
  version: number;
  sections: DocsSection[];
}

export interface DocsPage {
  id: string;
  title: string;
  summary?: string;
  section_id: string;
  section_title: string;
  file: string;
  /** mtime of the source markdown file, epoch seconds. */
  edited_at: number;
  markdown: string;
}

// ---- Board Processor review (#588 Phase 6) ---------------------------------

/** A write an agent WANTS to make, held until a human approves it. */
export interface BoardStagedAction {
  id: string;
  action: string;
  params: Record<string, unknown>;
  /** What the reviewer reads. Rendered as plain text, never as markup. */
  preview: string;
  writes: number;
  state: 'pending' | 'done' | 'failed' | 'discarded';
  edited?: boolean;
}

/** One item awaiting a decision, with everything needed to decide it on one
 *  screen — proposed writes, reason, evidence, deep link. If a decision needs
 *  the agent's full log, the agent did not summarise well enough. */
export interface BoardVerification {
  state: 'passed' | 'failed' | 'timed_out' | 'none';
  attempt?: number;
  first_pass?: boolean | null;
  results?: { name: string; kind: string; status: string }[];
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
  merge_error?: string;
}

export interface BoardReviewItem {
  board_id: string;
  item_id: string;
  item_key: string;
  item_title: string;
  item_url: string;
  /** Echoed back on approve: an approver holding a stale card cannot approve
   *  the newer thing that replaced it. */
  content_hash: string;
  run_id?: string;
  /** The Build that worked the item. */
  task_id?: string;
  /** Present when that Build ran in its own worktree (#701): its branch and
   *  what it changed, so the reviewer sees the code next to the reply. */
  worktree?: WorktreeBrief & { task_id: string };
  /** Deterministic check results (#1030). */
  verification?: BoardVerification | null;
  /** Linked Pull Request opened by Factory delivery (#1031). */
  pr?: BoardPrInfo | null;
  /** What the run still owes this item before it can be decided (#1058):
   *  the agent's report, the checks, or the PR. Decisions are refused
   *  until it is null. Absent on older servers. */
  delivery?: 'agent' | 'checks' | 'pr' | null;
  state: 'pending' | 'approved' | 'rejected' | 'sent_back' | 'partial';
  disposition: string | null;
  reason: string;
  evidence: Record<string, unknown>;
  actions: BoardStagedAction[];
  pending_actions: BoardStagedAction[];
  open: boolean;
  decided_by: string;
  created_at: number;
  updated_at: number;
}

/**
 * One row of the phone's Working or Done tab (#709 Part 3) — an item's newest
 * run row with its review state and Feed read flag joined in, from
 * `GET /api/boards/<id>/recent`. Which tab it is on is decided client-side by
 * `util/boardTabs.classifyBoardRow`.
 */
export interface BoardRecentRow {
  board_id: string;
  item_id: string;
  item_key: string;
  item_title: string;
  item_url: string;
  run_id: string;
  /** What started the run: `manual`, `send_back`, and trigger origins later. */
  run_origin: string;
  /** The Build that worked the item, when one was started. */
  task_id: string;
  /** The run item's state; the server only returns the shown ones. */
  state: 'claimed' | 'working' | 'done' | 'failed' | 'pending' | 'skipped';
  disposition: string | null;
  review_state: BoardReviewItem['state'] | null;
  reason: string;
  error: string;
  verification?: BoardVerification | null;
  pr?: BoardPrInfo | null;
  /** One line of result — set on finished rows only. */
  result: string;
  updated_at: number;
  /** The Feed item carrying this row's unread flag; null until it is done. */
  feed_id: string | null;
  unread: boolean;
}

export interface BoardReviewGroup {
  disposition: string;
  count: number;
  items: BoardReviewItem[];
}

/**
 * What a board is DOING right now (#712) — the server's `boards.state`
 * vocabulary, verbatim. Local reads only on the server side, so the screen may
 * poll it as often as it polls the review queue.
 */
export interface BoardStanding {
  board_id: string;
  display_name: string;
  state:
    | 'needs_credential'
    | 'running'
    | 'awaiting_human'
    | 'never_run'
    | 'idle';
  /** Human label for `state` — shown as the badge. */
  label: string;
  /** One sentence of supporting detail under the badge. */
  detail: string;
  live: boolean;
  run_id: string;
  mode: string;
  working: number;
  queued: number;
  settled: number;
  run_total: number;
  awaiting: number;
  runs: number;
  can_start_run: boolean;
  blocked_reason: string;
}

export interface BoardSummary {
  id: string;
  display_name: string;
  vendor: string;
  credential_set?: boolean;
}

/** Factory throughput & decision metrics from `GET /api/boards/<id>/metrics`
 *  (local ledger + run state only; zero outbound vendor calls). */
export interface BoardMetrics {
  board_id: string;
  decided: number;
  approved: number;
  /** Null when nothing has been decided yet — never faked as 0. */
  approval_rate: number | null;
  open: number;
  in_flight?: number;
  shipped?: number;
  verified_total?: number;
  verified_first_pass?: number;
  /** Null when no verified runs have settled yet — never faked as 0. */
  first_pass_check_rate?: number | null;
  check_pass_rate?: number | null;
  prs_opened?: number;
  prs_merged?: number;
}
export interface BoardHandoffRequest {
  id: string;
  state: 'pending' | 'rejected' | 'expired' | 'starting' | 'started' | 'failed' | 'interrupted';
  scope: { board_name: string; repository: string };
  error?: { error?: string };
}

// ── Linked work (#1157): GET /api/hypervisor/threads/{id}/linked ──────────
export type LinkedPhase = 'waiting' | 'running' | 'done';

export interface LinkedPr {
  number: number;
  /** https only; '' when the record had none. */
  url: string;
  repo: string;
  state?: string;
}

interface LinkedBase {
  /** `build:<task>` / `factory_run:<run>` / `watcher:<id>`. */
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
  watched: boolean;
  pr: LinkedPr | null;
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
  delivered_turn: boolean;
}

export type LinkedItem = LinkedBuild | LinkedFactoryRun | LinkedWatcher;

export interface LinkedWorkResponse {
  thread_id: string;
  items: LinkedItem[];
  counts: Record<LinkedPhase, number>;
}
