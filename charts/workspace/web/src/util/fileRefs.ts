/**
 * Which workspace file a name in chat means (#940 follow-up).
 *
 * The agent rarely writes the full `/home/dev/…` path. It writes a bare name
 * (`NOTE-v1.md`), a path relative to the chat's folder (`jobs/x.md`), a
 * `~/…` path, or a markdown link (`[resume](resume.pdf)`). This module turns
 * each of those into either a path the Files page can open or, when the chat
 * never touched a file of that name, a search by name.
 *
 * Where a bare name comes from: the chat's own steps. Every Read / Write /
 * Edit / Bash call, every show_file / show_media call, and the paths in tool
 * results and earlier messages are collected into a `FileLinkContext`. The
 * latest mention of a name wins. Pure: no DOM, no state.
 */
import type { HvEvent } from '../routes/hypervisor/transcript';
import { WORKSPACE_HOME, baseName, toWorkspaceRel } from './workspacePaths';

/** What a chat knows when it renders a message. */
export interface FileLinkContext {
  /** The absolute folder relative paths resolve against (the chat's workdir). */
  workdir: string;
  /** Workspace paths (relative to /home/dev) the chat's steps named, oldest
   *  first, each at most once (a later mention moves it to the end). */
  known: string[];
}

/** A file reference resolved: open this path, or search the workspace for
 *  this file name. */
export type FileRef = { kind: 'path'; rel: string } | { kind: 'find'; name: string };

/**
 * How sure we are that a token is a file name.
 *  - `code`:  the whole code span (`NOTE.md`, `jobs/x.md`, `~/x`)
 *  - `prose`: a word in running text. Stricter: "Node.js" must stay a word.
 *  - `link`:  the target of a markdown link. Anything without a scheme is
 *             meant as a file, so only URLs and bare domains
 *             (`www.example.com`) are left alone.
 */
export type RefMode = 'code' | 'prose' | 'link';

/** Extensions a document, data file or media file has. A bare name with one of
 *  these reads as a file even in prose. */
const DOC_EXT = new Set(
  ('md markdown mdx txt rst pdf doc docx odt rtf xls xlsx ods csv tsv ppt pptx odp key pages numbers ' +
    'json jsonl ndjson yaml yml toml ini cfg conf env xml html htm log ' +
    'png jpg jpeg gif webp svg bmp ico heic avif mp4 mov webm mkv mp3 wav m4a ogg ' +
    'zip tar gz tgz bz2 xz 7z ipynb sql db sqlite patch diff').split(' '),
);
/** Source-code extensions. Fine in a code span; in prose too many words end in
 *  them ("Node.js", "Next.js"), so there a name needs the chat to know it. */
const CODE_EXT = new Set(
  ('py js mjs cjs ts tsx jsx go rs java kt kts rb php c h cc cpp hpp cs swift m scala ' +
    'sh bash zsh fish ps1 css scss sass less vue svelte astro lock proto tf tfvars hcl ' +
    'gradle mk make cmake dockerfile graphql gql lua pl r dart ex exs erl hs ml clj').split(' '),
);

/** A run of file-name characters, one path segment. */
const SEGMENT = /^[\w.@+~-]+$/;
/** A markdown link target can name any file, spaces included (`<my file.md>`). */
const LINK_SEGMENT = /^[^/\\\u0000-\u001f]+$/;
/** `:12` or `:12:3` after a name is a line (and column), not part of it. */
const LINE_SUFFIX = /:\d+(?::\d+)?$/;
/** A link target with a scheme (`https:`, `mailto:`, `vscode:`) or a
 *  protocol-relative `//host`, an anchor or a bare query. */
const NOT_A_FILE_HREF = /^(?:[a-z][a-z\d+.-]*:|\/\/|#|\?)/i;

function extOf(name: string): string {
  const i = name.lastIndexOf('.');
  return i > 0 && i < name.length - 1 ? name.slice(i + 1).toLowerCase() : '';
}

/** Join `rel` onto an absolute folder and normalize `.`/`..` (posix). Returns
 *  null when the result climbs above `/`. */
function joinAbs(dir: string, rel: string): string | null {
  const out: string[] = [];
  for (const seg of `${dir}/${rel}`.split('/')) {
    if (seg === '' || seg === '.') continue;
    if (seg === '..') {
      if (!out.length) return null;
      out.pop();
    } else out.push(seg);
  }
  return `/${out.join('/')}`;
}

/** `~` and `~/x` → `/home/dev`, `/home/dev/x`. Chat agents run as dev with
 *  /home/dev as their home, so in chat `~` means the workspace. */
function expandTilde(p: string): string | null {
  if (p === '~') return WORKSPACE_HOME;
  return p.startsWith('~/') ? `${WORKSPACE_HOME}/${p.slice(2)}` : null;
}

/** An absolute path (or `~/…`) as a workspace-relative path, or null. */
function absToRel(abs: string): string | null {
  const full = expandTilde(abs) ?? abs;
  if (!full.startsWith('/')) return null;
  return toWorkspaceRel(full);
}

/** The latest known path ending in `/<tail>` (or equal to it). */
function latestWithSuffix(known: string[], tail: string): string | null {
  for (let i = known.length - 1; i >= 0; i--) {
    const k = known[i];
    if (k === tail || k.endsWith(`/${tail}`)) return k;
  }
  return null;
}

/** The latest known path whose last segment is `name`. */
function latestWithName(known: string[], name: string): string | null {
  for (let i = known.length - 1; i >= 0; i--) {
    if (baseName(known[i]) === name) return known[i];
  }
  return null;
}

/** True when `token` is shaped like a relative path: segments of file-name
 *  characters separated by `/`, optionally starting with `./` or `../`. */
function isRelativePathShape(token: string, seg: RegExp): boolean {
  const body = token.replace(/\/$/, '');
  if (!body.includes('/')) return false;
  return body.split('/').every((s) => s !== '' && seg.test(s));
}

/** `www.example.com/a.md`: a host, not a folder. A first segment with a dot
 *  whose "extension" is no file type we know reads as a domain. */
function startsWithHost(token: string): boolean {
  const first = token.split('/')[0];
  if (first.startsWith('.') || !first.includes('.')) return false;
  const ext = extOf(first);
  return !DOC_EXT.has(ext) && !CODE_EXT.has(ext);
}

/**
 * Resolve one token (no surrounding whitespace) to a file reference, or null
 * when it isn't one in this mode. Without a context only absolute /home/dev
 * paths resolve: that keeps Feed items and scan reports exactly as before.
 */
export function resolveFileRef(input: string, ctx: FileLinkContext | null, mode: RefMode): FileRef | null {
  let token = input.trim();
  if (!token || /[\u0000-\u001f]/.test(token)) return null;
  if (mode !== 'link' && /\s/.test(token)) return null;
  const seg = mode === 'link' ? LINK_SEGMENT : SEGMENT;
  if (mode === 'link') {
    if (/^file:\/\//i.test(token)) token = token.replace(/^file:\/\/(localhost)?/i, '');
    else if (NOT_A_FILE_HREF.test(token)) return null;
    try {
      token = decodeURI(token);
    } catch {
      return null;
    }
    token = token.replace(/[?#].*$/, '');
    if (!token || /[\u0000-\u001f]/.test(token)) return null;
  } else {
    token = token.replace(LINE_SUFFIX, '');
  }

  // Absolute: only the workspace. `/etc/x` or an in-app route (`/board`)
  // stays what it was.
  if (token.startsWith('/')) {
    if (token !== WORKSPACE_HOME && !token.startsWith(`${WORKSPACE_HOME}/`)) return null;
    const rel = toWorkspaceRel(token);
    return rel === null ? null : { kind: 'path', rel };
  }
  if (!ctx) return null;

  if (token === '~' || token.startsWith('~/')) {
    const rel = absToRel(token);
    return rel === null ? null : { kind: 'path', rel };
  }

  const known = ctx.known;
  if (isRelativePathShape(token, seg)) {
    if (startsWithHost(token)) return null;
    const last = baseName(token.replace(/\/$/, ''));
    const ext = extOf(last);
    const looksLikeFile =
      mode === 'link' ||
      /^\.\.?\//.test(token) ||
      (mode === 'code' && token.endsWith('/')) ||
      DOC_EXT.has(ext) ||
      CODE_EXT.has(ext);
    if (!looksLikeFile) return null;
    const clean = token.replace(/^(\.\/)+/, '').replace(/\/$/, '');
    // A step that touched `…/jobs/x.md` is better evidence than the folder the
    // chat started in (the agent may have cd'd).
    const hit = clean.startsWith('../') ? null : latestWithSuffix(known, clean);
    if (hit) return { kind: 'path', rel: hit };
    const abs = joinAbs(ctx.workdir || WORKSPACE_HOME, clean);
    const rel = abs === null ? null : toWorkspaceRel(abs);
    if (rel !== null) return { kind: 'path', rel };
    return seg.test(last) ? { kind: 'find', name: last } : null;
  }

  // A bare name: no folder at all.
  if (token.includes('/') || !seg.test(token) || token === '.' || token === '..' || token.startsWith('~')) return null;
  const ext = extOf(token);
  const hit = latestWithName(known, token);
  if (hit) {
    // In prose a known name still needs a dot: a folder called `notes` must
    // not turn the word "notes" into a link.
    if (mode === 'prose' && !ext) return null;
    return { kind: 'path', rel: hit };
  }
  // A link to `www.example.com` (no scheme) is a site, not a file to find.
  const isFileName =
    (mode === 'link' && !startsWithHost(token)) || DOC_EXT.has(ext) || (mode === 'code' && CODE_EXT.has(ext));
  return isFileName ? { kind: 'find', name: token } : null;
}

/**
 * The target of a markdown link, as a file reference. A link that has a
 * scheme (`https:`, `mailto:`), an anchor or an in-app route outside
 * /home/dev is not a file and stays untouched.
 */
export function resolveLinkHref(href: string, ctx: FileLinkContext | null): FileRef | null {
  return resolveFileRef(href, ctx, 'link');
}

// ── Names in running text ────────────────────────────────────────────

/** The longest word in prose that can be a file reference. A longer run of
 *  name characters (`____…`, `a.a.a.…`) is not a name and is not examined. */
const MAX_PROSE_TOKEN = 255;
/** A candidate in prose runs until whitespace, a quote, a bracket or markup;
 *  `*` ends it so `**NOTE.md**` is left to the emphasis rules. */
const PROSE_TOKEN = new RegExp(`^[^\\s<>"'\`()[\\]{}|\\\\^*]{1,${MAX_PROSE_TOKEN + 1}}`);
/** Sentence punctuation after a name in prose: `See NOTE.md.` */
const PROSE_TRAILING = '.,:;!?';
/** How far one proseRefStart call looks for a start. The markdown lexer calls
 *  it again on the rest of the text at every text chunk (each `_` or `*` ends
 *  one), so an unbounded scan would cost O(n) per chunk, O(n²) per message. */
const PROSE_HINT_WINDOW = 256;

/** ASCII codes of the characters a prose name is made of (SEGMENT and `/`). */
const NAME_CHAR = new Uint8Array(128);
for (const c of 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.@+~-/') NAME_CHAR[c.charCodeAt(0)] = 1;
/** ASCII codes of letters and digits: what follows the dot of an extension. */
const ALNUM = new Uint8Array(128);
for (const c of 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789') ALNUM[c.charCodeAt(0)] = 1;
/** ASCII codes text before a prose name can end with: a superset of the
 *  tokenizer's (transcript.ts), plus `*` for `**bold**NOTE.md`. Not `_`: it is
 *  a name character too, so as a boundary every underscore started a fresh
 *  match (the #1172 freeze). */
const BOUNDARY_CHAR = new Uint8Array(128);
for (const c of ' \t\n\v\f\r(["\'>*') BOUNDARY_CHAR[c.charCodeAt(0)] = 1;

function isNameChar(code: number): boolean {
  return code < 128 && NAME_CHAR[code] === 1;
}

function isProseBoundary(code: number): boolean {
  return code < 128 ? BOUNDARY_CHAR[code] === 1 : /\s/.test(String.fromCharCode(code));
}

/**
 * A file reference at the very start of `src` (running text), minus the
 * sentence punctuation after it. `raw` is the text to show.
 */
export function matchProseRefAt(src: string, ctx: FileLinkContext): { raw: string; ref: FileRef } | null {
  const token = PROSE_TOKEN.exec(src)?.[0];
  if (!token || token.length > MAX_PROSE_TOKEN) return null;
  let end = token.length;
  while (end > 0 && PROSE_TRAILING.includes(token[end - 1])) end--;
  const raw = token.slice(0, end);
  if (!raw) return null;
  const ref = resolveFileRef(raw, ctx, 'prose');
  return ref ? { raw, ref } : null;
}

/**
 * The first index in `src` where matchProseRefAt might succeed, at the start
 * or after a boundary: a `~`, a `./` or `../`, or a word of name characters
 * with a `.ext` in it. Every name matchProseRefAt accepts has one of those
 * shapes, so where this finds nothing it would match nothing. A hint for the
 * markdown lexer; the tokenizer makes the real decision.
 *
 * Linear and bounded: one pass over at most PROSE_HINT_WINDOW starts (plus
 * the word under the last one), each word walked once. When nothing turns up
 * there it returns the window's end, so the lexer asks again from that point;
 * -1 when the text ends first. `before` is the character code in front of
 * `src`, or -1 when unknown (then position 0 counts as after a boundary).
 */
export function proseRefStart(src: string, before = -1): number {
  const end = Math.min(src.length, PROSE_HINT_WINDOW);
  let i = 0;
  while (i < end) {
    const prev = i > 0 ? src.charCodeAt(i - 1) : before;
    if (prev >= 0 && !isProseBoundary(prev)) {
      i++;
      continue;
    }
    if (src[i] === '~' || src.startsWith('./', i) || src.startsWith('../', i)) return i;
    // Walk this word once: a dot after its first character followed by a
    // letter or digit makes it a candidate.
    const stop = Math.min(src.length, i + MAX_PROSE_TOKEN);
    let j = i;
    while (j < stop) {
      const c = src.charCodeAt(j);
      if (!isNameChar(c)) break;
      if (c === 46 && j > i && ALNUM[src.charCodeAt(j + 1)] === 1) return i;
      j++;
    }
    // No start inside the word: the next one is after it.
    i = Math.max(j, i + 1);
  }
  return end < src.length ? end : -1;
}

/**
 * proseRefStart for one markdown render. The lexer calls `start` once per
 * text chunk on all the text left (each `_` or `*` ends a chunk), and never
 * shows what precedes position 0. Mostly a call is the previous call's text
 * minus a few characters, so what that call found still holds: its start, or
 * its "nothing before here", moves back by the characters dropped, and the
 * character in front of position 0 is known. That keeps a render linear:
 * without it a long word like `a.b/a.b/…` was hinted at each of its
 * characters, and `____…` rescanned a window per `_`.
 */
export class ProseRefHinter {
  private last = '';
  /** The last answer: a start, "nothing before here", or -1 (nothing at all). */
  private lastHint = -1;
  /** lastHint is a candidate start, not just "nothing before here". */
  private lastIsStart = false;

  /** How far `src` is into the last text scanned, or -1 when it is not a
   *  tail of it. */
  private offset(src: string): number {
    const k = this.last.length - src.length;
    return k >= 0 && this.last.startsWith(src.slice(0, 32), k) ? k : -1;
  }

  /** The lexer's start hook: see proseRefStart. */
  start(src: string): number {
    const k = this.offset(src);
    let hint: number;
    let isStart: boolean;
    if (k > 0 && this.lastHint === -1) {
      hint = -1; // the last call saw no start in all of this text
      isStart = false;
    } else if (k > 0 && (this.lastHint > k || (this.lastHint === k && this.lastIsStart))) {
      hint = this.lastHint - k;
      isStart = this.lastIsStart;
    } else {
      hint = proseRefStart(src, k > 0 ? this.last.charCodeAt(k - 1) : -1);
      isStart = hint >= 0 && hint < PROSE_HINT_WINDOW;
    }
    this.last = src;
    this.lastHint = hint;
    this.lastIsStart = isStart;
    return hint;
  }

  /** True when the last scan already showed `src` (a tail of it) cannot start
   *  with a name, given the text in front of it. The tokenizer asks this before
   *  it reads the previous text token, which costs O(length) per call. */
  ruledOut(src: string): boolean {
    const k = this.offset(src);
    return k >= 0 && (this.lastHint === -1 || this.lastHint > k);
  }
}

// ── Collecting the paths a chat touched ─────────────────────────────────

/** Tool-input fields that hold one file or folder path. */
const PATH_FIELDS = ['file_path', 'path', 'notebook_path', 'filePath', 'filename'];
/** Absolute workspace paths (and `~/…`) anywhere in free text. */
const ABS_IN_TEXT = /(?:^|[\s"'`(=:[,])((?:\/home\/dev|~)\/[^\s"'`()<>[\]{}|\\^,;]+)/g;
/** A token of a shell command that looks like a relative file path. */
const REL_TOKEN = /^[\w.@+-][\w.@+/-]*\.[A-Za-z\d]+$/;
/** `cd <dir> &&` / `cd <dir>;` at the start of a command: what the rest of
 *  the command's relative names resolve against. */
const LEADING_CD = /^\s*cd\s+("[^"]+"|'[^']+'|\S+)\s*(?:&&|;)/;
/** How much of one tool result is scanned for paths. */
const MAX_SCAN = 20_000;
/** At most this many known paths per chat (the newest are kept). */
const MAX_KNOWN = 4000;

const TRAILING = /[.,:;!?)\]}'"]+$/;

function pushAbs(out: string[], raw: string): void {
  const rel = absToRel(raw.replace(LINE_SUFFIX, '').replace(TRAILING, ''));
  if (rel) out.push(rel);
}

function pushRel(out: string[], base: string, raw: string): void {
  const p = raw.replace(LINE_SUFFIX, '').replace(TRAILING, '');
  if (!p) return;
  if (p.startsWith('/') || p.startsWith('~')) return pushAbs(out, p);
  const abs = joinAbs(base, p);
  const rel = abs === null ? null : toWorkspaceRel(abs);
  if (rel) out.push(rel);
}

function scanText(out: string[], text: string): void {
  const t = text.length > MAX_SCAN ? text.slice(0, MAX_SCAN) : text;
  for (const m of t.matchAll(ABS_IN_TEXT)) pushAbs(out, m[1]);
}

function unquote(s: string): string {
  return /^(["']).*\1$/.test(s) ? s.slice(1, -1) : s;
}

function scanCommand(out: string[], command: string, workdir: string): void {
  let base = workdir;
  let rest = command;
  const cd = LEADING_CD.exec(command);
  if (cd) {
    const dir = unquote(cd[1]);
    const abs = dir.startsWith('/') || dir.startsWith('~') ? expandTilde(dir) ?? dir : joinAbs(workdir, dir);
    if (abs) base = abs;
    rest = command.slice(cd[0].length);
  }
  scanText(out, command);
  const head = rest.length > MAX_SCAN ? rest.slice(0, MAX_SCAN) : rest;
  for (const raw of head.split(/[\s|&;<>()]+/)) {
    const tok = unquote(raw);
    if (!tok.startsWith('/') && !tok.startsWith('~') && !tok.startsWith('-') && REL_TOKEN.test(tok)) {
      pushRel(out, base, tok);
    }
  }
}

function scanEvent(e: HvEvent, workdir: string): string[] {
  const out: string[] = [];
  if (e.type === 'tool_call' && e.tool) {
    const input = (e.tool.input ?? {}) as Record<string, unknown>;
    if (typeof input === 'object') {
      for (const k of PATH_FIELDS) {
        const v = input[k];
        if (typeof v === 'string' && v.trim()) {
          // show_file / show_media paths are relative to /home/dev (their
          // MCP contract); every other tool's relative path is relative to
          // the folder the agent runs in.
          const isRender = /^mcp__dashboard__show_(file|media)$/.test(e.tool.name);
          pushRel(out, isRender ? WORKSPACE_HOME : workdir, v.trim());
        }
      }
      if (typeof input.command === 'string') scanCommand(out, input.command, workdir);
    }
  } else if ((e.type === 'tool_result' || e.type === 'message') && e.text) {
    scanText(out, e.text);
  }
  return out;
}

/** One event's paths depend only on the event and the workdir, so they are
 *  computed once per event; a streaming chat re-collects in O(events). */
const perEvent = new WeakMap<HvEvent, { workdir: string; paths: string[] }>();

/**
 * Every workspace path the chat's steps named, oldest first, deduped so the
 * latest mention of a path is its position. `workdir` is the chat's folder
 * (absolute); relative tool paths resolve against it.
 */
export function collectChatPaths(events: HvEvent[], workdir: string): string[] {
  const base = workdir && workdir.startsWith('/') ? workdir : WORKSPACE_HOME;
  const order = new Map<string, true>();
  for (const e of events) {
    let hit = perEvent.get(e);
    if (!hit || hit.workdir !== base) {
      hit = { workdir: base, paths: scanEvent(e, base) };
      perEvent.set(e, hit);
    }
    for (const p of hit.paths) {
      if (!p) continue;
      order.delete(p);
      order.set(p, true);
    }
  }
  const all = [...order.keys()];
  return all.length > MAX_KNOWN ? all.slice(-MAX_KNOWN) : all;
}

/** The context a chat thread renders its messages with. */
export function chatFileContext(events: HvEvent[], workdir: string | undefined): FileLinkContext {
  const dir = workdir && workdir.startsWith('/') ? workdir : WORKSPACE_HOME;
  return { workdir: dir, known: collectChatPaths(events, dir) };
}

/** The context a markdown file shown in chat renders with: its own links and
 *  names are relative to the folder it sits in. `path` is the show_file path
 *  (relative to /home/dev, or absolute). */
export function documentFileContext(path: string): FileLinkContext {
  const rel = toWorkspaceRel(path) ?? '';
  const dir = rel.includes('/') ? rel.slice(0, rel.lastIndexOf('/')) : '';
  return { workdir: dir ? `${WORKSPACE_HOME}/${dir}` : WORKSPACE_HOME, known: [] };
}
