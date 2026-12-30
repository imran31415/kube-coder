import { apiGet, apiPost } from './client';
import type { BuildOverlaps, EntropyAudit, WaitingReason } from './tasks';

/**
 * Client for the Mission Control queue (issue #425): one normalized feed of
 * builds, hypervisor chats and sub-agents, pre-bucketed by state so the board
 * can render columns without re-deriving status semantics per source.
 */

export type MissionKind = 'build' | 'chat' | 'subagent';
/** `review` is a finished build that left a PR behind — done for the agent,
 *  not done for you. Derived server-side from the evidence chips. */
export type MissionState = 'running' | 'waiting' | 'review' | 'done';

/** One tappable choice parsed off a waiting task's screen — same shape as
 *  tasks.ts PendingPrompt/PromptOption (server parse_screen_prompt, #204). */
export interface MissionPromptOption {
  index: number | string;
  label: string;
}

export interface MissionPrompt {
  kind: 'choice' | 'yesno';
  question?: string | null;
  options: MissionPromptOption[];
}

export type OutcomeLabel =
  | 'autonomous_verified_success'
  | 'assisted_verified_success'
  | 'unverified_success'
  | 'failed'
  | 'unsafe_invalid';

export interface VerifiedCheck {
  cmd: string;
  exit_code: number | null;
  verified: boolean;
  reason: string;
}

export interface OutcomeOverride {
  by: string;
  at: number;
  reason?: string;
}

export interface MissionOutcome {
  ok: boolean;
  detail: string;
  label?: OutcomeLabel | string;
  failure_class?: string | null;
  attribution?: string;
  reasons?: string[];
  verified_checks?: VerifiedCheck[];
  override?: OutcomeOverride | null;
}

/** One evidence chip parsed from a finished task's output tail — a test
 *  tally, tsc errors, or a PR link. `ok` null renders neutral (a link). */
export interface MissionEvidence {
  label: string;
  ok: boolean | null;
  link: string | null;
}

export type TraceAction = 'read' | 'edit' | 'run' | 'search' | 'spawn' | 'memory' | 'web' | 'other';

export interface TraceSummary {
  coverage: 'measured' | 'none' | 'no_session_id' | string;
  tool_calls: number;
  tool_errors: number;
  interrupted: number;
  edits: number;
  runs: number;
  last_edit_at: number | null;
  last_run_at: number | null;
  by_action?: Record<string, number>;
  truncated?: boolean;
}

export interface PrivilegedOp {
  id?: string;
  ts?: string;
  ts_epoch?: number | null;
  tool: string;
  rule: string;
  rules?: string[];
  label: string;
  summary: string;
}

/** Shallow reference to a spawned sub-agent, for the card's lineage line. */
export interface MissionChildRef {
  id: string;
  title: string;
  state: string;
}

export interface MissionCard {
  has_worktree?: boolean;
  publication?: { stage: string | null; pr: { number: number; url: string } | null };
  /** Namespaced id like `build:<id>` / `chat:<id>` / `subagent:<id>`. */
  id: string;
  /** The Factory source and item this Build works. Absent or null for every
   *  other card, and on a server older than the merged Factory page. */
  board?: { id: string; item_id: string } | null;
  /** Raw id for task/thread API calls (kill, follow-up, navigation). */
  ref_id: string;
  kind: MissionKind;
  /** Chat persona (#467): 'cto' for an AI-CTO thread, '' for a plain chat.
   *  Drives the CTO badge and routes the card to /cto instead of /hypervisor. */
  persona?: string;
  /** The project an AI-CTO thread is bound to, when persona === 'cto', or
   *  the project a Build belongs to ('' when none, #956). */
  project_id?: string;
  state: MissionState;
  title: string;
  /** Derived one-liner of the card's current activity. */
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
  waiting_prompt: MissionPrompt | null;
  /** Set only on waiting Build and sub-agent cards. */
  waiting_reason?: WaitingReason | null;
  outcome: MissionOutcome | null;
  /** Chips on Done cards (empty for running/waiting cards and chats). */
  evidence: MissionEvidence[];
  parent_id: string | null;
  children: MissionChildRef[];
  /** Whether the Build was launched with skip-permissions (#950). */
  auto_approve?: boolean;
  /** Deterministic tool/action trace summary (#950). */
  trace?: TraceSummary | null;
  /** High-risk operations detected in the Build's transcript (#950). */
  privileged_ops?: PrivilegedOp[];
  /** Parallel isolated Builds editing the same files / predicted conflicts (#945). */
  overlaps?: BuildOverlaps | null;
  /** Deterministic entropy audit summary (#953). */
  entropy_audit?: EntropyAudit | null;
  /** Recorded intervention count from per-task events.jsonl (#954). */
  interventions_count?: number;
  /** A restart stopped this Build and it can be continued (#957). */
  can_continue?: boolean;
  /** The interrupted Build this one continues (#957). */
  continued_from?: string | null;
}

export type AvoidableValue = 'yes' | 'no' | 'unsure';

export const AVOIDABLE_VALUES: AvoidableValue[] = ['yes', 'no', 'unsure'];

export const HARNESS_GAPS: string[] = [
  'missing context',
  'missing tool/permission',
  'no feedback',
  'unclear verification',
  'flaky env',
  'model error',
  'preference',
];

export interface InterventionEvent {
  id: string;
  ts: string;
  ts_epoch?: number | null;
  kind: 'followup' | 'approval' | 'key' | 'interrupt' | 'kill' | 'resume' | 'send_back' | string;
  actor: 'user' | 'hypervisor' | 'orchestrator' | 'board' | 'webhook' | 'cron' | string;
  detail?: Record<string, unknown>;
  answers_prompt?: string | null;
  avoidable?: AvoidableValue | null;
  harness_gap?: string | null;
  labelled_at?: string | null;
}

export interface MissionPulse {
  running: number;
  waiting: number;
  /** The subset of `waiting` that isn't `idle`. Absent on an older server. */
  needs_you?: number;
  review: number;
  done_today: number;
  oldest_wait_s: number;
  generated_at: number;
}

/** Only the waiting counts, read from the task files alone: cheap enough to
 *  poll where the overview itself is not open. */
export type MissionSummary = Pick<MissionPulse, 'waiting' | 'needs_you'>;

/** How many waiting cards need a person. An older server sends only `waiting`. */
export function needsYouCount(pulse: MissionSummary): number {
  return pulse.needs_you ?? pulse.waiting;
}

export interface MissionQueue {
  cards: MissionCard[];
  pulse: MissionPulse;
}

/** Cards arrive pre-sorted: waiting → running → review → done, newest first
 *  within each group. Pure read — safe to poll. */
export const getMissionQueue = () => apiGet<MissionQueue>('/api/missioncontrol/queue');

/** The waiting counts without the queue: no tmux capture, no chat listing. */
export const getMissionSummary = () => apiGet<MissionSummary>('/api/missioncontrol/summary');

/** One normalized activity-timeline entry in the card detail drawer. Chats
 *  derive theirs from the hypervisor activity classifier (#298); tasks from
 *  their metadata (start, sub-agent spawns, waiting, terminal transition). */
export interface MissionTimelineEntry {
  at: number | null;
  kind: 'start' | 'tool' | 'subagent' | 'waiting' | 'status' | 'error' | 'end' | 'intervention';
  text: string;
  detail: string;
  /** Namespaced card id to cross-link (spawned sub-agent / sub-build). */
  link: string | null;
  status: 'ok' | 'error' | 'pending' | 'muted' | string;
  duration_ms?: number | null;
  action?: TraceAction | string;
  exit_code?: number | null;
  interrupted?: boolean;
  error?: string | null;
  privileged?: { rule: string; rules?: string[]; label: string } | null;
  intervention_id?: string;
  intervention_kind?: string;
  actor?: string;
  avoidable?: AvoidableValue | null;
  harness_gap?: string | null;
}

export interface MissionDetail {
  card: MissionCard;
  timeline: MissionTimelineEntry[];
  /** Per-Build intervention events from events.jsonl (#954). */
  interventions?: InterventionEvent[];
  /** Bounded ANSI-stripped tail of the task's output.log; '' for chats. */
  output_tail: string;
}

/** Drawer payload for one board card. 404s once a card ages off the board. */
export const getMissionCardDetail = (id: string) =>
  apiGet<MissionDetail>(`/api/missioncontrol/cards/${id}`);

/** Persist optional human labels (avoidable + harness_gap) on a Build intervention (#954). */
export const labelTaskIntervention = (
  taskId: string,
  eventId: string,
  body: { avoidable?: AvoidableValue | null; harness_gap?: string | null },
) =>
  apiPost<{ task_id: string; event: InterventionEvent }>(
    `/api/claude/tasks/${encodeURIComponent(taskId)}/interventions/${encodeURIComponent(eventId)}/label`,
    body,
  );
