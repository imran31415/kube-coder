import { useEffect, useRef, useState } from 'preact/hooks';
import { ApiError } from '../../api/client';
import { listFiles, statFile, type FileEntry } from '../../api/files';
import { filesPathFromSearch } from '../../util/workspacePaths';

/**
 * The Files page's loading state machine (#940). The URL (`?path=…`) is the
 * single source of truth: this hook turns it into "which folder, which file,
 * what's missing" and fetches the listing. The page only renders the result
 * and writes the URL when the user browses.
 *
 *   ?path ──parse──► stat (skipped for home) ──► list(dir) ──► ready
 *                                 └──── any failure ────────► error
 */

/** After this long without an answer the page offers Retry instead of a
 *  skeleton that never ends. */
export const SLOW_AFTER_MS = 10_000;

export interface FilesLoadError {
  /** One short sentence for the user. */
  message: string;
  /** Whether trying the same location again can help. */
  canRetry: boolean;
}

export interface FilesLocationState {
  status: 'loading' | 'ready' | 'error';
  /** The folder on screen, relative to /home/dev. */
  dir: string;
  entries: FileEntry[];
  /** Dot entries the listing skipped (0 from pods that don't report it). */
  hiddenCount: number;
  /** The file the URL selects: highlighted and previewed. */
  file: string | null;
  /** A path the URL names that doesn't exist yet. */
  missing: string | null;
  error: FilesLoadError | null;
  /** True once the current load has run longer than SLOW_AFTER_MS. */
  slow: boolean;
}

const INITIAL: FilesLocationState = {
  status: 'loading', dir: '', entries: [], hiddenCount: 0,
  file: null, missing: null, error: null, slow: false,
};

const OUTSIDE_HOME: FilesLoadError = { message: 'That path is outside /home/dev.', canRetry: false };

/** Turn a failed load into a short message the page can show (pure). */
export function describeFilesError(err: unknown): FilesLoadError {
  if (err instanceof ApiError) {
    const body = (err.body ?? {}) as { code?: string; error_id?: string };
    if (err.status === 400 || body.code === 'outside_home') return OUTSIDE_HOME;
    // Also what the public demo answers for a hidden path.
    if (err.status === 404) return { message: "This location isn't available.", canRetry: false };
    if (err.status >= 500) {
      // The ref is the server's error_id: the same id is on the log line
      // that holds the real reason.
      const ref = body.error_id ? ` (ref ${body.error_id})` : '';
      return { message: `Couldn't read this folder${ref}.`, canRetry: true };
    }
    // Includes a dropped connection: api() reports it as a 401 "Session
    // expired" and starts the sign-in redirect (api/client.ts).
    return { message: err.message, canRetry: true };
  }
  return { message: 'Something went wrong loading this folder.', canRetry: true };
}

/** The folder to open for a path, plus the file it selects or the part that
 *  doesn't exist. Home needs no question to the server. */
async function resolveTarget(rel: string): Promise<Pick<FilesLocationState, 'dir' | 'file' | 'missing'>> {
  if (rel === '') return { dir: '', file: null, missing: null };
  const s = await statFile(rel);
  if (s.kind === 'file') return { dir: s.dir, file: s.path, missing: null };
  if (s.kind === 'missing') return { dir: s.dir, file: null, missing: s.path };
  return { dir: s.path, file: null, missing: null };
}

export function useFilesLocation(search: string): { state: FilesLocationState; reload: () => void } {
  const [state, setState] = useState<FilesLocationState>(INITIAL);
  // Bumped by reload(): a forced re-run that re-lists even the same folder.
  const [reloads, setReloads] = useState(0);
  // Each run's number; a run whose number is no longer current drops its
  // result, so fast clicking can never show an older folder last.
  const runSeq = useRef(0);
  // The listing on screen, so selecting a file in it needs no new request.
  const listed = useRef<{ dir: string; reloads: number } | null>(null);

  useEffect(() => {
    const run = ++runSeq.current;
    const isCurrent = () => run === runSeq.current;
    const rel = filesPathFromSearch(search);
    if (rel === null) {
      listed.current = null;
      setState({ ...INITIAL, status: 'error', error: OUTSIDE_HOME });
      return undefined;
    }

    setState((s) => ({ ...s, status: 'loading', error: null, slow: false }));
    const slowTimer = setTimeout(() => {
      if (isCurrent()) setState((s) => ({ ...s, slow: true }));
    }, SLOW_AFTER_MS);

    void (async () => {
      try {
        const target = await resolveTarget(rel);
        const reuse = listed.current?.dir === target.dir && listed.current.reloads === reloads;
        const listing = reuse ? null : await listFiles(target.dir);
        if (!isCurrent()) return;
        listed.current = { dir: target.dir, reloads };
        setState((s) => ({
          ...target,
          status: 'ready',
          entries: listing ? listing.entries : s.entries,
          hiddenCount: listing ? listing.hidden_count ?? 0 : s.hiddenCount,
          error: null,
          slow: false,
        }));
      } catch (err) {
        if (!isCurrent()) return;
        listed.current = null;
        setState({ ...INITIAL, status: 'error', dir: rel, error: describeFilesError(err) });
      } finally {
        clearTimeout(slowTimer);
      }
    })();

    return () => clearTimeout(slowTimer);
  }, [search, reloads]);

  return { state, reload: () => setReloads((n) => n + 1) };
}
