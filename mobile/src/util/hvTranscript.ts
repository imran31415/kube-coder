/**
 * Group the Hypervisor's canonical event stream (see charts/workspace/
 * hypervisor_session.py) into render-ready chat turns — the mobile port of the
 * web app's transcript.ts buildTurns(). The backend delivers structured events
 * (assistant prose, tool calls/results, errors), so there is NO screen
 * scraping: we just fold events into user bubbles and agent turns.
 */
import { coerceProviderAuth, type ProviderAuth } from './providerAuth';
import type { HvEvent, TranscriptSource } from '../api/types';

export type HvBlock =
  | { kind: 'prose'; text: string }
  | { kind: 'activity'; label: string; detail: string; error?: boolean; authRequired?: boolean; auth?: ProviderAuth }
  | { kind: 'embed'; port: number; title?: string; height?: number }
  | { kind: 'media'; mediaKind: 'image' | 'video'; path?: string; url?: string; title?: string; height?: number }
  | { kind: 'file'; path: string; title?: string; height?: number }
  | { kind: 'choice'; question?: string; options: string[] }
  | HvBuildBlock;

/** A Build this turn started (#1159): a `create_task` / `spawn_agent` call.
 *  `taskId` is read from the paired tool_result; absent while that result has
 *  not arrived yet, which renders as a "starting…" chip. Its title and live
 *  status come from the chat's Linked work data at render time, not from here.
 *  Mirrors the web transcript.ts BuildBlock. */
export type HvBuildBlock = { kind: 'build'; toolId: string; taskId?: string };

export type HvTurn =
  | { role: 'user'; text: string }
  | { role: 'agent'; blocks: HvBlock[] };

/* ── Render-time activity grouping (#546) ────────────────────────────────────
 * The mobile port of the web transcript.ts groupActivity(): same names, same
 * threshold, same wording. Purely a render concern applied on top of
 * buildTurns(), so turnCopyText() and every other consumer keeps seeing the
 * flat block list. (HvBlock's activity has no `ok` flag — grouping only needs
 * `error`.) */

export type HvActivityBlock = Extract<HvBlock, { kind: 'activity' }>;
export type HvActivityGroupBlock = {
  kind: 'activity_group';
  /** Summary line, e.g. "Ran 6 commands" (plus " · 1 failed" when any errored). */
  label: string;
  items: HvActivityBlock[];
  errors: number;
};
export type HvRenderBlock = HvBlock | HvActivityGroupBlock;

/** Runs shorter than this render exactly as before — collapsing one or two
 *  rows would add a tap for no gain. */
export const GROUP_MIN = 3;

/** Plural summaries for the labels toolLabel() knows about. Anything else (MCP
 *  tools arrive as e.g. "show app preview") falls back to "<label> ×N". */
const GROUP_LABEL: Record<string, (n: number) => string> = {
  'Ran command': (n) => `Ran ${n} commands`,
  'Read file': (n) => `Read ${n} files`,
  'Wrote file': (n) => `Wrote ${n} files`,
  'Edited file': (n) => `Edited ${n} files`,
  Searched: (n) => `Searched ${n} times`,
  'Searched files': (n) => `Searched ${n} times`,
  'Searched the web': (n) => `Searched the web ${n} times`,
  'Ran a task': (n) => `Ran ${n} tasks`,
  'Fetched a page': (n) => `Fetched ${n} pages`,
  Error: (n) => `${n} errors`,
  Result: (n) => `${n} results`,
};

function groupLabel(items: HvActivityBlock[], errors: number): string {
  const n = items.length;
  const same = items.every((b) => b.label === items[0].label);
  const only = items[0].label;
  const base = !same
    ? `Ran ${n} tools`
    : GROUP_LABEL[only]
      ? GROUP_LABEL[only](n)
      : `${only} ×${n}`;
  // Failures are never hidden behind a bland count.
  return errors > 0 ? `${base} · ${errors} failed` : base;
}

/** Fold runs of >= GROUP_MIN consecutive activity blocks into one summary
 *  block. Any other block (prose / embed / media / file / choice) breaks the
 *  run, so a turn that interleaves narration with tool calls keeps its
 *  narrative order. Order is otherwise preserved and nothing is dropped. */
export function groupActivity(blocks: HvBlock[]): HvRenderBlock[] {
  const out: HvRenderBlock[] = [];
  let run: HvActivityBlock[] = [];
  const flush = () => {
    if (run.length >= GROUP_MIN) {
      const errors = run.filter((b) => b.error).length;
      out.push({ kind: 'activity_group', label: groupLabel(run, errors), items: run, errors });
    } else {
      out.push(...run);
    }
    run = [];
  };
  for (const b of blocks) {
    if (b.kind === 'activity' && !b.authRequired) {
      run.push(b);
      continue;
    }
    flush();
    out.push(b);
  }
  flush();
  return out;
}

/** The prose of an agent turn as plain markdown — what the per-turn copy
 *  button (issue #351) puts on the clipboard. Tool chips / embeds / media are
 *  activity, not the message, so only prose blocks count. Mirrors the web
 *  transcript.ts turnCopyText(). */
export function turnCopyText(blocks: HvBlock[]): string {
  return blocks
    .filter((b): b is Extract<HvBlock, { kind: 'prose' }> => b.kind === 'prose')
    .map((b) => b.text.trim())
    .filter(Boolean)
    .join('\n\n');
}

/** True when a freshly polled transcript is content-identical to the one we
 *  already hold — the mobile port of the web store's sameTranscript() (#348,
 *  ported for #371). Each 2s poll re-fetches the full transcript, so the
 *  events array gets a fresh identity every tick even when nothing changed;
 *  assigning it unconditionally re-rendered the whole transcript (Markdown
 *  included) and re-fired the scroll-pin effect's scrollToEnd on an idle
 *  chat. Events are append-only and immutable per seq within a source, so
 *  length + last-event equality is a sufficient content proxy — it also
 *  catches the optimistic negative-seq user turn being replaced by the
 *  server event (same length, different tail seq). A source flip (capture ↔
 *  session_log) re-stamps seqs, so it always counts as changed. */
export function sameTranscript(
  prev: HvEvent[],
  next: HvEvent[],
  prevSource: TranscriptSource | null,
  nextSource: TranscriptSource | null,
): boolean {
  if (prevSource !== nextSource || prev.length !== next.length) return false;
  if (next.length === 0) return true;
  const a = prev[prev.length - 1];
  const b = next[next.length - 1];
  return a.seq === b.seq && a.type === b.type && a.text === b.text;
}

/** The transcript the Hypervisor screen holds, and which source it came from. */
export interface HeldTranscript {
  events: HvEvent[];
  source: TranscriptSource | null;
}

/** The `since` cursor for the next poll of an open thread (#833).
 *
 * The screen used to re-read the whole transcript every 2 s — 2.5 MB for a
 * long chat on a real workspace — for as long as the thread stayed open. Now
 * it asks for what follows the event before its last one: an idle chat
 * answers with that one event (the overlap the merge checks), a busy one with
 * the overlap plus whatever is new. 0 (read it all) when there is nothing to
 * stitch onto yet, the source is unknown, or the tail is the optimistic,
 * negative-seq user turn that only a full read replaces. */
export function transcriptSince(held: HeldTranscript): number {
  const last = held.events[held.events.length - 1];
  if (!held.source || !last || !Number.isInteger(last.seq) || last.seq < 1) return 0;
  return last.seq - 1;
}

function sameEvent(a: HvEvent, b: HvEvent): boolean {
  return a.seq === b.seq && a.type === b.type && a.role === b.role && a.text === b.text;
}

/** Fold a poll's answer (`got`, asked with `since`) into the transcript held.
 *
 *   'unchanged'  nothing new: keep the state as it is, and do not set it —
 *                React keeps every bailed-out update queued (with its
 *                closure) until the component renders again, which an idle
 *                chat never does;
 *   'refetch'    the answer cannot be stitched on (the source flipped, which
 *                re-stamps seqs, or the overlap event is not the one held):
 *                ask again with since = 0;
 *   a transcript the new state, sharing the held events it kept. */
export function mergeTranscript(
  held: HeldTranscript,
  since: number,
  got: { events: HvEvent[]; source?: TranscriptSource | null },
): HeldTranscript | 'unchanged' | 'refetch' {
  const source = got.source ?? null;
  if (since === 0) {
    return sameTranscript(held.events, got.events, held.source, source) ? 'unchanged' : { events: got.events, source };
  }
  const last = held.events[held.events.length - 1];
  if (source !== held.source || !last || !got.events[0] || !sameEvent(got.events[0], last)) return 'refetch';
  if (got.events.length === 1) return 'unchanged';
  return { events: held.events.concat(got.events.slice(1)), source };
}

/** Turns rendered from the tail of a long transcript by default (#525). React
 *  Native's ScrollView mounts every child, so a long founder/ops chat kept
 *  every turn — and every inline WebView embed — alive until the app went
 *  sluggish and crashed. We window to the most recent turns and let the user
 *  reveal older ones a page at a time. Mirrors the web transcriptWindow.ts. */
export const TURN_WINDOW = 30;
export const TURN_WINDOW_STEP = 30;

export interface TurnWindow {
  /** Index of the first rendered turn — turns before it are hidden. */
  start: number;
  /** How many turns are hidden above the window (0 ⇒ the whole thread fits). */
  hidden: number;
}

/** Tail slice of a transcript to render. `visible` is clamped up to at least
 *  TURN_WINDOW and down to the total, so a caller can seed it at TURN_WINDOW
 *  and grow it by TURN_WINDOW_STEP with no bounds bookkeeping. Pure so it is
 *  unit-tested; shared in spirit with the web turnWindow(). */
export function turnWindow(total: number, visible: number): TurnWindow {
  const shown = Math.min(Math.max(0, total), Math.max(TURN_WINDOW, visible));
  const start = Math.max(0, total - shown);
  return { start, hidden: start };
}

/** MCP render tools whose tool_call renders inline instead of a text chip. */
const APP_PREVIEW_TOOL = 'mcp__dashboard__show_app_preview';
const MEDIA_TOOL = 'mcp__dashboard__show_media';
const FILE_TOOL = 'mcp__dashboard__show_file';
/** Tools that start a Build TaskDetail can open (#1159). The orchestrator's
 *  sub-agents live in the same task store. */
export const BUILD_TOOLS = new Set([
  'mcp__dashboard__create_task',
  'mcp__agent-orchestrator__spawn_agent',
]);

/** A task id safe to route to and to show: the `<epoch>-<hex>` the task
 *  manager mints, or another name of word characters, dots and dashes that
 *  starts with a letter or digit, so `.` and `..` never reach a route. */
const TASK_ID_RE = /^[A-Za-z0-9][\w.-]{0,79}$/;
/** The dashboard MCP clips a long result to 8000 characters (`_pretty`), which
 *  breaks the JSON. `task_id` is the meta's first key, so it survives the cut. */
const LEADING_TASK_ID_RE = /^\s*\{\s*"task_id"\s*:\s*"([A-Za-z0-9][\w.-]{0,79})"/;

/** The `task_id` a Build tool's result names, or null when the result is not
 *  the JSON it should be. Never throws. */
export function buildTaskId(text: string | undefined): string | null {
  const t = (text || '').trim();
  if (!t) return null;
  try {
    const v = JSON.parse(t) as unknown;
    const id = v && typeof v === 'object' ? (v as Record<string, unknown>).task_id : undefined;
    return typeof id === 'string' && TASK_ID_RE.test(id) ? id : null;
  } catch {
    const m = t.match(LEADING_TASK_ID_RE);
    return m ? m[1] : null;
  }
}

function num(v: unknown): number | undefined {
  const n = typeof v === 'string' ? Number(v) : (v as number);
  return typeof n === 'number' && Number.isFinite(n) ? n : undefined;
}
function str(v: unknown): string | undefined {
  return typeof v === 'string' && v.trim() ? v : undefined;
}

/** Map a render tool_call to its block, or null if it isn't a render tool. */
function renderBlock(name: string, input: unknown): HvBlock | null {
  const a = (input || {}) as Record<string, unknown>;
  if (name === APP_PREVIEW_TOOL) {
    const port = num(a.port);
    if (port === undefined) return null;
    return { kind: 'embed', port, title: str(a.title), height: num(a.height) };
  }
  if (name === MEDIA_TOOL) {
    const mediaKind = a.media_kind === 'video' ? 'video' : 'image';
    const path = str(a.path);
    const url = str(a.url);
    if (!path && !url) return null;
    return { kind: 'media', mediaKind, path, url, title: str(a.title), height: num(a.height) };
  }
  if (name === FILE_TOOL) {
    const path = str(a.path);
    if (!path) return null;
    return { kind: 'file', path, title: str(a.title), height: num(a.height) };
  }
  return null;
}

function prettyInput(input: unknown): string {
  if (input == null) return '';
  if (typeof input === 'string') return input;
  if (typeof input === 'object') {
    const o = input as Record<string, unknown>;
    for (const k of ['command', 'file_path', 'path', 'query', 'pattern', 'url']) {
      if (typeof o[k] === 'string' && Object.keys(o).length <= 2) return o[k] as string;
    }
    try {
      return JSON.stringify(input, null, 2);
    } catch {
      return String(input);
    }
  }
  return String(input);
}

function toolLabel(name: string): string {
  const n = (name || 'tool').toLowerCase();
  const map: Record<string, string> = {
    bash: 'Ran command',
    read: 'Read file',
    write: 'Wrote file',
    edit: 'Edited file',
    multiedit: 'Edited file',
    grep: 'Searched',
    glob: 'Searched files',
    task: 'Ran a task',
    webfetch: 'Fetched a page',
    websearch: 'Searched the web',
  };
  if (map[n]) return map[n];
  const mcp = name.match(/^mcp__[^_]+__(.+)$/);
  if (mcp) return mcp[1].replace(/_/g, ' ');
  return name;
}

/** Mirrors the web transcript.ts BuildTurnsOptions (#1159): only the last
 *  agent turn of a running thread can still get a Build call's result. */
export interface BuildTurnsOptions {
  running?: boolean;
}

export function buildTurns(events: HvEvent[], opts: BuildTurnsOptions = {}): HvTurn[] {
  const turns: HvTurn[] = [];
  let agent: { role: 'agent'; blocks: HvBlock[] } | null = null;
  // tool_use_ids of render tool_calls — their tool_result is confirmation text
  // we swallow (the rendered block is the real output), unless it errored.
  const renderIds = new Set<string>();
  // Build tool_calls awaiting their result, by tool_id (#1159). The result
  // either fills in the task id or turns the chip back into today's plain
  // activity row (an error, or a result that does not parse).
  const pendingBuilds = new Map<string, { turn: { blocks: HvBlock[] }; block: HvBuildBlock; label: string; detail: string }>();

  const openAgent = () => {
    if (!agent) {
      agent = { role: 'agent', blocks: [] };
      turns.push(agent);
    }
    return agent;
  };

  for (const e of events) {
    if (e.role === 'user' && e.type === 'message') {
      agent = null;
      turns.push({ role: 'user', text: e.text || '' });
      continue;
    }
    if (e.type === 'message' && (e.text || '').trim()) {
      openAgent().blocks.push({ kind: 'prose', text: e.text || '' });
    } else if (e.type === 'choice' && (e.options?.length || 0) > 0) {
      openAgent().blocks.push({ kind: 'choice', question: e.question, options: e.options || [] });
    } else if (e.type === 'tool_call') {
      const name = e.tool?.name || '';
      if (BUILD_TOOLS.has(name) && e.tool_id && !pendingBuilds.has(e.tool_id)) {
        const block: HvBuildBlock = { kind: 'build', toolId: e.tool_id };
        const turn = openAgent();
        turn.blocks.push(block);
        pendingBuilds.set(e.tool_id, { turn, block, label: toolLabel(name), detail: prettyInput(e.tool?.input) });
        continue;
      }
      const rendered = renderBlock(name, e.tool?.input);
      if (rendered) {
        if (e.tool_id) renderIds.add(e.tool_id);
        openAgent().blocks.push(rendered);
      } else {
        openAgent().blocks.push({
          kind: 'activity',
          label: toolLabel(e.tool?.name || 'tool'),
          detail: prettyInput(e.tool?.input),
        });
      }
    } else if (e.type === 'tool_result') {
      if (e.tool_use_id && renderIds.has(e.tool_use_id) && !e.is_error) continue;
      const pending = e.tool_use_id ? pendingBuilds.get(e.tool_use_id) : undefined;
      if (pending) {
        pendingBuilds.delete(e.tool_use_id as string);
        const taskId = e.is_error ? null : buildTaskId(e.text);
        if (taskId) {
          pending.block.taskId = taskId;
          continue;
        }
        // An error, or a result that is not the Build JSON: the plain row,
        // exactly as before #1159, result folded in.
        const result = (e.text || '').trim();
        const row: HvActivityBlock = {
          kind: 'activity',
          label: pending.label,
          detail: result ? `${pending.detail}\n\n— result —\n${result}`.trim() : pending.detail,
          ...(e.is_error ? { error: true } : {}),
        };
        const at = pending.turn.blocks.indexOf(pending.block);
        if (at >= 0) pending.turn.blocks[at] = row;
        continue;
      }
      const blocks = openAgent().blocks;
      const last = [...blocks].reverse().find((b) => b.kind === 'activity') as
        | { kind: 'activity'; label: string; detail: string; error?: boolean }
        | undefined;
      const result = (e.text || '').trim();
      if (last && result) {
        last.detail = `${last.detail}\n\n— result —\n${result}`.trim();
        if (e.is_error) last.error = true;
      } else if (result) {
        blocks.push({ kind: 'activity', label: 'Result', detail: result, error: e.is_error });
      }
    } else if (e.type === 'error') {
      const recovery = e.auth_required || e.setup_required;
      const previous = recovery && openAgent().blocks.find(
        (b): b is Extract<HvBlock, { kind: 'activity' }> => b.kind === 'activity' && !!b.authRequired);
      if (previous) {
        if (e.text && !previous.detail.includes(e.text)) previous.detail += '\n' + e.text;
        continue;
      }
      openAgent().blocks.push({
        kind: 'activity',
        label: e.auth_required ? 'Authentication required' : e.setup_required ? 'Agent setup required' : 'Error',
        ...(recovery ? { authRequired: true } : {}),
        ...(e.auth_required && coerceProviderAuth(e.auth, e.ts) ? { auth: coerceProviderAuth(e.auth, e.ts) } : {}),
        detail: e.text || 'unknown error',
        error: true,
      });
    }
    // 'status' events carry no chat content.
  }
  // A Build call still without a result that can no longer get one (#1159):
  // the plain chip, as before, so its input stays readable.
  const lastTurn = turns[turns.length - 1];
  for (const pending of pendingBuilds.values()) {
    if (opts.running && pending.turn === lastTurn) continue;
    const at = pending.turn.blocks.indexOf(pending.block);
    if (at >= 0) pending.turn.blocks[at] = { kind: 'activity', label: pending.label, detail: pending.detail };
  }
  return turns;
}

/** One poll of an open thread: read what follows the held transcript and fold
 *  it in, re-reading from the start when the answer cannot be stitched on.
 *  `next` is null when nothing changed, which is the caller's cue to leave
 *  its state alone. */
export async function syncTranscript<T extends { events: HvEvent[]; source?: TranscriptSource | null }>(
  held: HeldTranscript,
  read: (since: number) => Promise<T>,
): Promise<{ detail: T; next: HeldTranscript | null }> {
  const since = transcriptSince(held);
  let detail = await read(since);
  let merged = mergeTranscript(held, since, detail);
  if (merged === 'refetch') {
    detail = await read(0);
    merged = mergeTranscript(held, 0, detail);
  }
  return { detail, next: typeof merged === 'string' ? null : merged };
}
