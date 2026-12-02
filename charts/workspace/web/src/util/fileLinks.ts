import { navigate, routeHref } from '../store/router';
import { escapeHtml } from './html';
import { filesLocation, toWorkspaceRel } from './workspacePaths';

/** Marks an anchor as a workspace-path link; the value is the path relative
 *  to /home/dev. */
const FILE_ATTR = 'data-kc-file';

/**
 * HTML for a link that opens `rel` on the Files page (#940). `label` is the
 * text the agent wrote, shown as-is (escaped); `asCode` keeps a code span's
 * look. The href carries the ingress prefix, so Ctrl/Cmd-click opens a new
 * tab that works.
 */
export function fileLinkHtml(rel: string, label: string, asCode: boolean): string {
  const text = escapeHtml(label);
  return (
    `<a class="kc-file-link" href="${escapeHtml(routeHref(filesLocation(rel)))}" ` +
    `${FILE_ATTR}="${escapeHtml(rel)}" title="Open in Files">` +
    (asCode ? `<code>${text}</code>` : text) +
    '</a>'
  );
}

/**
 * Document-level click handler, installed once by Shell: a plain left-click on
 * a workspace-path link opens Files in-app instead of reloading the page.
 * Modified clicks (new tab or window) keep the browser's behaviour. The path
 * is checked again here, so HTML written into a message can only open Files.
 */
export function handleFileLinkClick(e: MouseEvent): void {
  if (e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
  const link = (e.target as Element | null)?.closest?.(`a[${FILE_ATTR}]`);
  if (!link) return;
  const rel = toWorkspaceRel(link.getAttribute(FILE_ATTR) ?? '');
  if (rel === null) return;
  e.preventDefault();
  navigate(filesLocation(rel));
}
