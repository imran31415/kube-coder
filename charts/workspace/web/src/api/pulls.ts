import { ApiError, apiGet } from './client';

/** The one label the server gives a pull request (github_pulls.label_for). */
export type PullLabel =
  | 'merged'
  | 'closed'
  | 'draft'
  | 'conflicts'
  | 'checks_failing'
  | 'running'
  | 'review_needed'
  | 'blocked'
  | 'ready'
  | 'no_checks'
  /** Not every check could be read (refused, or more than one page). Never
   *  safe to merge without asking: a check nobody saw may have failed. */
  | 'checks_unknown';

export type CheckState = 'passed' | 'failed' | 'running' | 'skipped';

export interface PullCheck {
  /** The job id a log can be fetched with; '' when the check has no log. */
  id: string;
  name: string;
  state: CheckState;
  /** The check's own page. Null unless it is an http(s) address; pass it
   *  through `safeHref` anyway before it becomes a link. */
  url: string | null;
}

/** A failure the user can act on: one line and the one thing that helps. */
export interface PullError {
  code: string;
  message: string;
  action: 'retry' | 'connect' | 'open' | '';
}

export interface Pull {
  repo: string;
  number: number;
  title: string;
  url: string;
  author: string;
  branch: string;
  base: string;
  head_sha: string;
  updated_at: string;
  state: 'open' | 'closed' | 'merged';
  draft: boolean;
  label: PullLabel;
  label_text: string;
  /** Check counts in words, e.g. "5 passed, 1 failed". '' when none. */
  summary: string;
  /** The one thing in the way of merging, or ''. */
  note: string;
  checks: {
    passed: number;
    failed: number;
    running: number;
    skipped: number;
    total: number;
    /** Failed first, then running, passed, skipped. */
    items: PullCheck[];
    truncated: boolean;
  };
  review: 'approved' | 'changes_requested' | 'required' | 'none';
  merge: { can_merge: boolean | null; reason: string; text: string };
  /** True when GitHub could not be reached and this is the last good read. */
  stale: boolean;
  error: PullError | null;
}

/** `owner/name`, each part escaped on its own so the slash survives. */
function pullPath(repo: string, number: number): string {
  const [owner, name] = repo.split('/');
  return `/api/pulls/${encodeURIComponent(owner)}/${encodeURIComponent(name ?? '')}/${number}`;
}

/** `fresh` skips the server's short cache; the Retry button uses it. */
export const getPull = (repo: string, number: number, fresh = false) =>
  apiGet<Pull>(pullPath(repo, number), fresh ? { fresh: 1 } : undefined);

const UNREACHABLE: PullError = {
  code: 'unreachable',
  message: 'Could not load this pull request.',
  action: 'retry',
};

/** The server's `{error, code, action}` body, or a generic retry line when
 *  the request never got that far (offline, workspace restarting). */
export function pullErrorFrom(e: unknown): PullError {
  const body = e instanceof ApiError ? e.body : null;
  if (body && typeof body === 'object') {
    const b = body as { error?: unknown; code?: unknown; action?: unknown };
    if (typeof b.error === 'string' && typeof b.code === 'string') {
      const action = b.action;
      return {
        code: b.code,
        message: b.error,
        action: action === 'retry' || action === 'connect' || action === 'open' ? action : '',
      };
    }
  }
  return UNREACHABLE;
}

/** `url` when it is an absolute http(s) address, else null. A check's link
 *  is set by whoever reports the check, not by GitHub, so it must never reach
 *  an `href` as `javascript:` or `data:`. The server drops those too; this is
 *  the second line. */
export function safeHref(url: string | null | undefined): string | null {
  if (typeof url !== 'string' || !/^https?:\/\//i.test(url)) return null;
  try {
    const parsed = new URL(url);
    return (parsed.protocol === 'http:' || parsed.protocol === 'https:') && parsed.host
      ? url
      : null;
  } catch {
    return null;
  }
}

/** `owner/name` out of a pull request URL, for records saved before the
 *  repo was stored beside it. '' when the URL is not a GitHub pull request. */
export function repoFromPullUrl(url: string): string {
  const m = /^https:\/\/github\.com\/([^/]+\/[^/]+)\/pull\/\d+/.exec(url);
  return m ? m[1] : '';
}
