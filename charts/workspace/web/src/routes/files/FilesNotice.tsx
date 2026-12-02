import { Button } from '../../components/primitives/Button';
import { MutatorOnly } from '../../components/MutatorOnly';
import { WORKSPACE_HOME, baseName, isHiddenPath, parentDir } from '../../util/workspacePaths';
import type { FilesLoadError } from './useFilesLocation';
import { FILTER_INPUT_ID } from './PathFilter';

/**
 * The Files page's inline notices (#940). Each says in one short line what
 * happened and offers the next step, so the page is never blank or silent.
 */

/** A load that failed: shown instead of the table. */
export function LoadErrorNotice({ error, onRetry, onHome }: {
  error: FilesLoadError;
  onRetry: () => void;
  onHome: () => void;
}) {
  return (
    <div class="files-notice files-notice-danger" role="alert">
      <span class="files-notice-text">{error.message}</span>
      <div class="files-notice-actions">
        {error.canRetry && <Button variant="secondary" size="sm" onClick={onRetry}>Retry</Button>}
        <Button variant="ghost" size="sm" onClick={onHome}>Go to {WORKSPACE_HOME}</Button>
      </div>
    </div>
  );
}

/** A load that is taking too long: the user can try again. */
export function SlowNotice({ onRetry }: { onRetry: () => void }) {
  return (
    <div class="files-notice" role="status">
      <span class="files-notice-text">Still loading — this is taking longer than usual.</span>
      <div class="files-notice-actions">
        <Button variant="secondary" size="sm" onClick={onRetry}>Retry</Button>
      </div>
    </div>
  );
}

/**
 * A path the link names that doesn't exist yet (agents often say "create
 * …"). `dir` is the folder on screen: the nearest one that does exist. When
 * folders are missing too, one click creates them all.
 */
export function MissingNotice({ missing, dir, busy, onCreateFolder }: {
  missing: string;
  dir: string;
  busy: boolean;
  /** `rel` is the full path to create; `label` is the part the user sees. */
  onCreateFolder: (rel: string, label: string) => void;
}) {
  const below = dir ? missing.slice(dir.length + 1) : missing;
  const folders = parentDir(below);
  return (
    <div class="files-notice files-notice-warn" role="status">
      <span class="files-notice-text">
        <code>{baseName(missing)}</code> doesn't exist yet.
        {!folders && <MutatorOnly> Use Upload to add it here.</MutatorOnly>}
      </span>
      {folders && (
        <MutatorOnly>
          <div class="files-notice-actions">
            <Button
              variant="secondary"
              size="sm"
              disabled={busy}
              onClick={() => onCreateFolder(dir ? `${dir}/${folders}` : folders, folders)}
            >
              Create folder {folders}
            </Button>
          </div>
        </MutatorOnly>
      )}
    </div>
  );
}

/**
 * Why something isn't in the list. Inside a hidden folder, say that it is
 * one; elsewhere, say how many dot entries are hidden and point at the path
 * box (a native <label> focuses it, no script needed).
 */
export function HiddenNotice({ dir, hiddenCount }: { dir: string; hiddenCount: number }) {
  if (isHiddenPath(dir)) {
    return (
      <div class="files-notice files-notice-quiet" role="note">
        Hidden folder — names starting with a dot don't appear in normal listings.
      </div>
    );
  }
  if (hiddenCount === 0) return null;
  return (
    <div class="files-notice files-notice-quiet" role="note">
      {hiddenCount === 1 ? '1 hidden item isn’t shown.' : `${hiddenCount} hidden items aren’t shown.`}{' '}
      <label class="files-notice-link" for={FILTER_INPUT_ID}>Open one by path</label>
    </div>
  );
}
