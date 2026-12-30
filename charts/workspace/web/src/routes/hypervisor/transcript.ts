import { coerceProviderAuth, type ProviderAuth } from '../../util/providerAuth';
import { Marked, Renderer, type TokenizerAndRendererExtension } from 'marked';
import DOMPurify from 'dompurify';
import { escapeHtml } from '../../util/html';
import { fileRefHtml, fileRefOpenTag } from '../../util/fileLinks';
import {
  matchProseRefAt,
  ProseRefHinter,
  resolveFileRef,
  resolveLinkHref,
  type FileLinkContext,
  type FileRef,
} from '../../util/fileRefs';
import { WORKSPACE_HOME, matchWorkspacePathAt } from '../../util/workspacePaths';

/**
 * Turn the Hypervisor's canonical event stream (see hypervisor_session.py) into
 * render-ready chat turns. The backend already delivers structured events —
 * assistant prose, tool calls, tool results, errors — so there is NO screen
 * scraping here: we just group events into user bubbles and agent turns and
 * render prose as markdown. Adding a CLI never touches this file; it only adds
 * a backend adapter that emits the same canonical events.
 */

export type EventRole = 'user' | 'assistant' | 'system';
export type EventType =
  | 'message'
  | 'tool_call'
  | 'tool_result'
  | 'error'
  | 'status'
  | 'choice';

export interface HvEvent {
  seq: number;
  ts: number;
  role: EventRole;
  type: EventType;
  text?: string;
  tool?: { name: string; input: unknown };
  tool_id?: string;
  tool_use_id?: string;
  is_error?: boolean;
  auth_required?: boolean;
  /** Which provider refused the turn and how to fix it (#1142). */
  auth?: unknown;
  setup_required?: boolean;
  status?: string;
  // choice events: a multiple-choice prompt the agent emitted (backend splits a
  // ```choice fence into this — see hypervisor_session.py). Rendered as buttons.
  options?: string[];
  question?: string;
}

/** A block inside an agent turn. Besides prose + tool-activity, the agent can
 *  render rich content by calling the dashboard MCP render tools (show_app_preview
 *  / show_media / show_file) — those tool_calls become `embed` / `media` /
 *  `file` blocks here. */
export type Block =
  | { kind: 'prose'; text: string }
  | { kind: 'activity'; label: string; detail: string; error?: boolean; ok?: boolean; authRequired?: boolean; auth?: ProviderAuth }
  | { kind: 'embed'; port: number; title?: string; height?: number }
  | { kind: 'media'; mediaKind: 'image' | 'video'; path?: string; url?: string; title?: string; height?: number }
  | { kind: 'file'; path: string; title?: string; height?: number }
  | { kind: 'choice'; question?: string; options: string[] }
  | BuildBlock;

/** A Build this turn started (#1159): a `create_task` / `spawn_agent` call.
 *  `taskId` is read from the paired tool_result; absent while that result has
 *  not arrived yet, which renders as a "starting…" chip. Its title and live
 *  status come from the chat's Linked work data at render time, not from here. */
export type BuildBlock = { kind: 'build'; toolId: string; taskId?: string };

/** MCP render tools whose tool_call renders inline instead of a text chip. */
const APP_PREVIEW_TOOL = 'mcp__dashboard__show_app_preview';
const MEDIA_TOOL = 'mcp__dashboard__show_media';
const FILE_TOOL = 'mcp__dashboard__show_file';
/** Tools that start a Build the Builds screen can open (#1159). The
 *  orchestrator's sub-agents live in the same task store, so /tasks/<id>
 *  opens them too. */
export const BUILD_TOOLS = new Set([
  'mcp__dashboard__create_task',
  'mcp__agent-orchestrator__spawn_agent',
]);

/** A task id is safe to put in a route and to show: the `<epoch>-<hex>` the
 *  task manager mints, or another name of word characters, dots and dashes
 *  that starts with a letter or digit, so `.` and `..` never reach a route. */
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
function renderBlock(name: string, input: unknown): Block | null {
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

/** A rendered turn: a user bubble or an agent turn made of blocks. */
export type Turn =
  | { role: 'user'; text: string }
  | { role: 'agent'; blocks: Block[] };

function prettyInput(input: unknown): string {
  if (input == null) return '';
  if (typeof input === 'string') return input;
  if (typeof input === 'object') {
    const o = input as Record<string, unknown>;
    // Common single-field tools read best as their bare value.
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

/** Friendly label for a tool call, e.g. Bash -> "Ran command". */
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
  // MCP tools arrive as mcp__<server>__<tool>; surface the tool part.
  const mcp = name.match(/^mcp__[^_]+__(.+)$/);
  if (mcp) return mcp[1].replace(/_/g, ' ');
  return name;
}

export interface BuildTurnsOptions {
  /** The thread is running a turn right now (#1159). Only the last agent
   *  turn of a running thread can still get a Build call's result; anywhere
   *  else a call still without one was cut off (Stop, a restart) and shows
   *  as the plain chip instead of "starting…" forever. */
  running?: boolean;
}

/** Group the flat canonical event list into user bubbles + agent turns. */
export function buildTurns(events: HvEvent[], opts: BuildTurnsOptions = {}): Turn[] {
  const turns: Turn[] = [];
  let agent: { role: 'agent'; blocks: Block[] } | null = null;
  // tool_use_ids of render tool_calls — their tool_result is confirmation text
  // we swallow (the rendered block is the real output), unless it errored.
  const renderIds = new Set<string>();
  // Build tool_calls awaiting their result, by tool_id (#1159). The result
  // either fills in the task id or turns the chip back into today's plain
  // activity chip (an error, or a result that does not parse).
  const pendingBuilds = new Map<string, { turn: { blocks: Block[] }; block: BuildBlock; label: string; detail: string }>();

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
        const block: BuildBlock = { kind: 'build', toolId: e.tool_id };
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
      // Swallow a render tool's confirmation result (unless it failed).
      if (e.tool_use_id && renderIds.has(e.tool_use_id) && !e.is_error) continue;
      const pending = e.tool_use_id ? pendingBuilds.get(e.tool_use_id) : undefined;
      if (pending) {
        pendingBuilds.delete(e.tool_use_id as string);
        const taskId = e.is_error ? null : buildTaskId(e.text);
        if (taskId) {
          pending.block.taskId = taskId;
          continue;
        }
        // An error, or a result that is not the Build JSON: the plain chip,
        // exactly as before #1159, result folded in.
        const result = (e.text || '').trim();
        const chip: ActivityBlock = {
          kind: 'activity',
          label: pending.label,
          detail: result ? `${pending.detail}\n\n— result —\n${result}`.trim() : pending.detail,
          ...(e.is_error ? { error: true } : { ok: true }),
        };
        const at = pending.turn.blocks.indexOf(pending.block);
        if (at >= 0) pending.turn.blocks[at] = chip;
        continue;
      }
      const blocks = openAgent().blocks;
      const last = [...blocks].reverse().find((b) => b.kind === 'activity') as
        | { kind: 'activity'; label: string; detail: string; error?: boolean; ok?: boolean }
        | undefined;
      const result = (e.text || '').trim();
      if (last) {
        // A tool call resolved: mark its outcome so the chip reads as a
        // completed run (✓/✗) — distinct from an unresolved call or plain
        // prose. Fold the body in when there is one.
        if (result) last.detail = `${last.detail}\n\n— result —\n${result}`.trim();
        if (e.is_error) last.error = true;
        else last.ok = true;
      } else if (result) {
        blocks.push({ kind: 'activity', label: 'Result', detail: result, error: e.is_error, ok: !e.is_error });
      }
    } else if (e.type === 'error') {
      const recovery = e.auth_required || e.setup_required;
      const previous = recovery && openAgent().blocks.find(
        (b): b is Extract<Block, { kind: 'activity' }> => b.kind === 'activity' && !!b.authRequired);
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

/* ── Render-time activity grouping (#546) ────────────────────────────────────
 * An agent turn routinely contains 5–30 consecutive tool calls, and one chip
 * per call pushes the prose the user actually wants off-screen. Folding runs of
 * consecutive activity blocks into a single summary chip is purely a *render*
 * concern, so it lives here as a pure helper applied on top of buildTurns()'s
 * output — the block contract, turnCopyText(), speakableText() and the Activity
 * side panel all keep seeing the flat, ungrouped list. */

export type ActivityBlock = Extract<Block, { kind: 'activity' }>;
export type ActivityGroupBlock = {
  kind: 'activity_group';
  /** Summary line, e.g. "Ran 6 commands" (plus " · 1 failed" when any errored). */
  label: string;
  items: ActivityBlock[];
  errors: number;
};
export type RenderBlock = Block | ActivityGroupBlock;

/** Runs shorter than this render exactly as before — collapsing one or two
 *  chips would add a click for no gain. */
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

function groupLabel(items: ActivityBlock[], errors: number): string {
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
export function groupActivity(blocks: Block[]): RenderBlock[] {
  const out: RenderBlock[] = [];
  let run: ActivityBlock[] = [];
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

/** The prose of an agent turn as plain markdown — what a per-turn copy button
 *  puts on the clipboard. Tool chips / embeds / media are activity, not the
 *  message, so only prose blocks count. */
export function turnCopyText(blocks: Block[]): string {
  return blocks
    .filter((b): b is Extract<Block, { kind: 'prose' }> => b.kind === 'prose')
    .map((b) => b.text.trim())
    .filter(Boolean)
    .join('\n\n');
}

/** The chat context of the render in progress (renderMarkdown sets it for the
 *  one synchronous parse). Null outside a chat: only absolute /home/dev paths
 *  link then, as before. */
let renderCtx: FileLinkContext | null = null;
/** The prose start hint of the render in progress (fresh per render). */
let renderHint: ProseRefHinter | null = null;
/** How far the absolute-path hint looks per call (see proseRefStart). */
const ABS_HINT_WINDOW = 256;

/** Text before a file name in prose has to end at a word boundary. Tested on
 *  the last character only: the text token before is the whole run of merged
 *  text so far, and an end-anchored regex over it costs O(n) per call. */
const PROSE_BOUNDARY = /[\s(["'>]/;

/**
 * A file named in prose becomes a Files link: a bare /home/dev/… path (#940)
 * and, in chat, `~/…` paths, relative paths and file names (resolved from the
 * chat's own steps, see util/fileRefs.ts). Code spans are handled by the
 * `codespan` renderer below; fenced blocks are left alone so Copy still copies
 * exactly what the agent wrote.
 */
const workspacePathInProse: TokenizerAndRendererExtension = {
  name: 'workspacePath',
  level: 'inline',
  start(src) {
    // Both hints look at a bounded window: the lexer calls this once per text
    // chunk on all the text left, so a full scan each time is O(n²).
    const head = src.length > ABS_HINT_WINDOW ? src.slice(0, ABS_HINT_WINDOW + WORKSPACE_HOME.length) : src;
    let abs = head.indexOf(WORKSPACE_HOME);
    if (abs < 0 && head.length < src.length) abs = ABS_HINT_WINDOW;
    const rel = renderHint ? renderHint.start(src) : -1;
    const hits = [abs, rel].filter((i) => i >= 0);
    return hits.length ? Math.min(...hits) : undefined;
  },
  tokenizer(src, tokens) {
    // Never a link inside a link ([see /home/dev/x](…)), and never the tail of
    // a longer word (`x/home/dev`): the path has to start its run of text.
    if (this.lexer.state.inLink) return undefined;
    const prev = tokens.at(-1);
    if (src.startsWith(WORKSPACE_HOME)) {
      if (prev?.type === 'text' && /\w$/.test(prev.raw)) return undefined;
      const hit = matchWorkspacePathAt(src);
      return hit ? { type: 'workspacePath', raw: hit.raw, ref: { kind: 'path', rel: hit.rel } } : undefined;
    }
    if (!renderCtx) return undefined;
    if (prev?.type === 'text') {
      // Reading prev.raw flattens the merged text run, O(n) per chunk: ask the
      // hint first, which already knows most positions cannot start a name.
      if (renderHint?.ruledOut(src)) return undefined;
      if (!PROSE_BOUNDARY.test(prev.raw.slice(-1))) return undefined;
    }
    const hit = matchProseRefAt(src, renderCtx);
    return hit ? { type: 'workspacePath', raw: hit.raw, ref: hit.ref } : undefined;
  },
  renderer(token) {
    return fileRefHtml(token.ref as FileRef, token.raw, false);
  },
};

/** Own Marked instance — the Docs tab mutates the shared `marked` singleton's
 *  options per render, so chat rendering keeps its config (and the code-copy
 *  renderer below) isolated instead of leaking either way. */
const md = new Marked({ gfm: true, breaks: true });
md.use({
  renderer: {
    // Fenced code blocks get a Copy button (issue #351). It lives inside the
    // sanitized HTML, so the click is handled by delegation in Chat.tsx.
    code({ text: body, lang }) {
      // The lang tag lands in a class attribute — keep only identifier-ish
      // characters rather than trusting HTML escaping across sanitizers.
      const tag = (lang || '').split(/\s+/)[0].replace(/[^\w.+-]/g, '');
      const cls = tag ? ` class="language-${tag}"` : '';
      return (
        '<div class="hv-codewrap">' +
        '<button type="button" class="hv-code-copy" aria-label="Copy code">Copy</button>' +
        `<pre><code${cls}>${escapeHtml(body)}\n</code></pre>` +
        '</div>'
      );
    },
    // Tables get a wrapper (issue: wide tables shredded into "$26 / 3K"). It
    // is the horizontal scroller, and in a chat turn it is also what lets a
    // wide table break out of the prose measure (see .hv-tablewrap in
    // hypervisor.css) — a bare <table> can't do either without display:block,
    // which is what let cells collapse to one character wide.
    table(token) {
      return `<div class="hv-tablewrap">${Renderer.prototype.table.call(this, token)}</div>`;
    },
    // A code span that is exactly one file reference opens it in Files
    // (#940): an absolute /home/dev path anywhere; in chat also `~/…`, a
    // relative path or a file name. Commands and other text keep the default.
    codespan({ text }) {
      const ref = resolveFileRef(text, renderCtx, 'code');
      return ref ? fileRefHtml(ref, text, true) : false;
    },
    // A markdown link to a workspace file (`[resume](resume.pdf)`,
    // `[x](/home/dev/x.md)`) opens Files instead of a download or a dead page.
    // http(s), mailto, anchors and in-app routes keep the default link.
    link(token) {
      const ref = resolveLinkHref(token.href, renderCtx);
      if (!ref) return false;
      return `${fileRefOpenTag(ref)}${this.parser.parseInline(token.tokens)}</a>`;
    },
  },
  extensions: [workspacePathInProse],
});

/** Render assistant prose as safe HTML — same marked+DOMPurify approach the
 *  Docs tab uses, so bullets / `code` / **bold** look native. `ctx` is the
 *  chat's file context (util/fileRefs.ts): with it, file names, relative and
 *  `~/` paths link to Files too. */
export function renderMarkdown(text: string, ctx: FileLinkContext | null = null): string {
  renderCtx = ctx;
  renderHint = ctx ? new ProseRefHinter() : null;
  let html: string;
  try {
    html = md.parse(text, { async: false }) as string;
  } finally {
    renderCtx = null;
    renderHint = null;
  }
  return DOMPurify.sanitize(html, { USE_PROFILES: { html: true } });
}
