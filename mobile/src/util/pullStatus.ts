/**
 * The rules behind the pull request strip (components/PrStatus). No React and
 * no network here, so each rule has a unit test.
 */
import type { Pull, PullCheck, PullError, PullLabel } from '../api/pullTypes';

export type PullTone = 'success' | 'danger' | 'warning' | 'info' | 'muted';

export const LABEL_TONE: Record<PullLabel, PullTone> = {
  ready: 'success',
  checks_failing: 'danger',
  conflicts: 'danger',
  running: 'warning',
  review_needed: 'warning',
  blocked: 'warning',
  merged: 'info',
  closed: 'muted',
  draft: 'muted',
  no_checks: 'muted',
};

/** The workspace is older than this feature: show the plain link, no error. */
export const UNSUPPORTED = 'unsupported';

/** Codes whose message the server already wrote as one short line. */
const SERVER_CODES = new Set([
  'auth_required',
  'permission_denied',
  'checks_denied',
  'rate_limited',
  'github_unavailable',
  'not_found',
  'invalid',
]);

/** What a failed read becomes on screen. Anything the server did not word
 *  itself (offline, timed out, workspace restarting) is one generic line with
 *  Retry, never a raw error. */
export function pullErrorFrom(e: unknown): PullError {
  const { status, code, message } = (e ?? {}) as {
    status?: unknown;
    code?: unknown;
    message?: unknown;
  };
  if (typeof code === 'string' && SERVER_CODES.has(code) && typeof message === 'string') {
    return { code, message, action: code === 'github_unavailable' ? 'retry' : '' };
  }
  if (status === 404) return { code: UNSUPPORTED, message: '', action: '' };
  return { code: 'unreachable', message: 'Could not load this pull request.', action: 'retry' };
}

/** True when asking again cannot change the answer: the pull request is
 *  merged or closed, is gone, or the workspace cannot read it at all. */
export function isSettled(pull: Pull | null, error: PullError | null): boolean {
  if (pull) return pull.state !== 'open';
  return error?.code === 'not_found' || error?.code === UNSUPPORTED;
}

/** `owner/name` out of a pull request URL, for records saved before the repo
 *  was stored beside it. '' when the URL is not a GitHub pull request. */
export function repoFromPullUrl(url: string): string {
  const m = /^https:\/\/github\.com\/([^/]+\/[^/]+)\/pull\/\d+/.exec(url);
  return m ? m[1] : '';
}

/** Failed and running checks are shown at once; the rest wait behind
 *  "Show N more" unless there is nothing loud to show first. */
export function splitChecks(items: PullCheck[]): { loud: PullCheck[]; quiet: PullCheck[] } {
  const isLoud = (c: PullCheck) => c.state === 'failed' || c.state === 'running';
  return { loud: items.filter(isLoud), quiet: items.filter((c) => !isLoud(c)) };
}

/** What to ask before merging, or null to merge right away. A pull request
 *  that is ready, or has no checks at all, merges without a question; so does
 *  one whose live state is not known yet, where the server still decides. */
export function mergeQuestion(pull: Pull | null): string | null {
  if (!pull || pull.label === 'ready' || pull.label === 'no_checks') return null;
  return [pull.label_text, pull.note || pull.summary].filter(Boolean).join('. ');
}
