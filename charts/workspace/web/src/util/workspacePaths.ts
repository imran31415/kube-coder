/**
 * Workspace path rules shared by the Files page and chat links (#940).
 *
 * The Files API takes paths relative to /home/dev (the server resolves them
 * under it), so every absolute path an agent mentions is converted here before
 * it reaches a URL or a request. Pure: no DOM, no state.
 */

/** The folder the Files page browses. `~` is deliberately not an alias for
 *  it: in terminals and SSH `~` is /home/ubuntu (docs/in-app/files.md). */
export const WORKSPACE_HOME = '/home/dev';

/** True for `/home/dev` itself or anything below it (not `/home/devops`). */
function isUnderHome(abs: string): boolean {
  return abs === WORKSPACE_HOME || abs.startsWith(`${WORKSPACE_HOME}/`);
}

/**
 * A path as the Files API wants it: `/home/dev/a/b/` or `a/b` → `a/b`, and
 * `/home/dev` → ''. Returns null when the path is outside the workspace
 * (`/etc`, `~/x`), climbs out of it (`..`), or holds a control character.
 */
export function toWorkspaceRel(input: string): string | null {
  const raw = input.trim();
  if (raw.startsWith('~') || /[\u0000-\u001f]/.test(raw)) return null;
  if (raw.startsWith('/') && !isUnderHome(raw)) return null;
  const rest = raw.startsWith('/') ? raw.slice(WORKSPACE_HOME.length) : raw;
  const parts = rest.split('/').filter((p) => p !== '' && p !== '.');
  return parts.includes('..') ? null : parts.join('/');
}

/** The app URL that opens `rel` on the Files page. Slashes stay literal (they
 *  are legal in a query string) so a shared link reads like the path. */
export function filesLocation(rel: string): string {
  return rel ? `/files?path=${encodeURIComponent(rel).replace(/%2F/g, '/')}` : '/files';
}

/** The app URL that searches the workspace for a file named `name`: what a
 *  name in chat opens when the chat never touched a file of that name. */
export function filesFindLocation(name: string): string {
  return `/files?find=${encodeURIComponent(name)}`;
}

/** The file name a Files URL searches for, or null when it asks for none.
 *  A value with a slash or a control character is not a file name. */
export function filesFindFromSearch(search: string): string | null {
  const value = new URLSearchParams(search).get('find')?.trim();
  if (!value || value === '.' || value === '..' || /[/\\\u0000-\u001f]/.test(value)) return null;
  return value;
}

/** The path a Files URL asks for: '' when it names none, null when its `path`
 *  is not a workspace path. Absolute paths work too (`?path=/home/dev/x`). */
export function filesPathFromSearch(search: string): string | null {
  const value = new URLSearchParams(search).get('path');
  return value === null ? '' : toWorkspaceRel(value);
}

/** True when any segment starts with a dot (`.credentials`, `.worktrees/…`). */
export function isHiddenPath(rel: string): boolean {
  return rel.split('/').some((seg) => seg.startsWith('.'));
}

/** `a/b/c` → `a/b`; `a` → ''. */
export function parentDir(rel: string): string {
  const i = rel.lastIndexOf('/');
  return i === -1 ? '' : rel.slice(0, i);
}

/** `a/b/c` → `c`. */
export function baseName(rel: string): string {
  return rel.slice(rel.lastIndexOf('/') + 1);
}

/**
 * The workspace path a code span holds, when the WHOLE span is one absolute
 * path. A span with whitespace is a command (`ls /home/dev/x`), not a path.
 */
export function codeSpanPath(text: string): string | null {
  const t = text.trim();
  if (/\s/.test(t) || !isUnderHome(t)) return null;
  return toWorkspaceRel(t);
}

// A path in prose runs until whitespace, a quote, a bracket or markup.
// Parentheses end it too, so "(see /home/dev/x)" stops before the `)`.
const PROSE_PATH = /^\/home\/dev[^\s<>"'`()[\]{}|\\^]*/;
const TRAILING_PUNCTUATION = /[.,:;!?]+$/;

/**
 * A workspace path at the very start of `src` (prose), minus the sentence
 * punctuation after it: "at /home/dev/x.json." → raw `/home/dev/x.json`.
 * `raw` is the text to show; `rel` is the path for the Files API.
 */
export function matchWorkspacePathAt(src: string): { raw: string; rel: string } | null {
  const token = PROSE_PATH.exec(src)?.[0];
  if (!token) return null;
  const raw = token.replace(TRAILING_PUNCTUATION, '');
  if (!isUnderHome(raw)) return null;
  const rel = toWorkspaceRel(raw);
  return rel === null ? null : { raw, rel };
}
