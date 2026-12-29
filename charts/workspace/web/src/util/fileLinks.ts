import { navigate, routeHref } from '../store/router';
import { escapeHtml } from './html';
import type { FileRef } from './fileRefs';
import { filesFindLocation, filesLocation, toWorkspaceRel } from './workspacePaths';

/** Marks an anchor as a workspace-path link; the value is the path relative
 *  to /home/dev. */
const FILE_ATTR = 'data-kc-file';
/** Marks an anchor as a search by file name: the chat named a file it never
 *  touched, so Files looks for it. The value is the bare name. */
const FIND_ATTR = 'data-kc-file-find';

/** The opening `<a>` of a link that opens `ref` on the Files page. The href
 *  carries the ingress prefix, so Ctrl/Cmd-click opens a new tab that works. */
export function fileRefOpenTag(ref: FileRef): string {
  if (ref.kind === 'find') {
    return (
      `<a class="kc-file-link kc-file-find" href="${escapeHtml(routeHref(filesFindLocation(ref.name)))}" ` +
      `${FIND_ATTR}="${escapeHtml(ref.name)}" title="Find in Files">`
    );
  }
  return (
    `<a class="kc-file-link" href="${escapeHtml(routeHref(filesLocation(ref.rel)))}" ` +
    `${FILE_ATTR}="${escapeHtml(ref.rel)}" title="Open in Files">`
  );
}

/** HTML for a link to `ref`. `label` is the text the agent wrote, shown as-is
 *  (escaped); `asCode` keeps a code span's look. */
export function fileRefHtml(ref: FileRef, label: string, asCode: boolean): string {
  const text = escapeHtml(label);
  return fileRefOpenTag(ref) + (asCode ? `<code>${text}</code>` : text) + '</a>';
}

/**
 * HTML for a link that opens `rel` on the Files page (#940).
 */
export function fileLinkHtml(rel: string, label: string, asCode: boolean): string {
  return fileRefHtml({ kind: 'path', rel }, label, asCode);
}

/** The name a search link asks for, re-checked: a bare file name only. */
function findName(value: string | null): string | null {
  const name = (value ?? '').trim();
  if (!name || name === '.' || name === '..' || /[/\\\u0000-\u001f]/.test(name)) return null;
  return name;
}

/**
 * Document-level click handler, installed once by Shell: a plain left-click on
 * a workspace-path link opens Files in-app instead of reloading the page.
 * Modified clicks (new tab or window) keep the browser's behaviour. The path
 * is checked again here, so HTML written into a message can only open Files.
 */
export function handleFileLinkClick(e: MouseEvent): void {
  if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
  const link = (e.target as Element | null)?.closest?.(`a[${FILE_ATTR}], a[${FIND_ATTR}]`);
  if (!link) return;
  if (link.hasAttribute(FILE_ATTR)) {
    const rel = toWorkspaceRel(link.getAttribute(FILE_ATTR) ?? '');
    if (rel === null) return;
    e.preventDefault();
    navigate(filesLocation(rel));
    return;
  }
  const name = findName(link.getAttribute(FIND_ATTR));
  if (name === null) return;
  e.preventDefault();
  navigate(filesFindLocation(name));
}
