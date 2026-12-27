/**
 * The rules behind the pull request strip (components/PrStatus). No React and
 * no network here, so each rule has a unit test.
 */
import type { ListedPull, Pull, PullCheck, PullError, PullLabel, PullList } from '../api/pullTypes';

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
  checks_unknown: 'warning',
  checking: 'warning',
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

/** The one thing to press for a server code. A refusal (which is also what
 *  GitHub answers for a repository it will not show) is opened on GitHub. */
const ACTION: Record<string, PullError['action']> = {
  github_unavailable: 'retry',
  permission_denied: 'open',
  checks_denied: 'open',
};

/** What a failed read becomes on screen. Anything the server did not word
 *  itself (offline, timed out, workspace restarting) is one generic line with
 *  Retry, never a raw error. */
export function pullErrorFrom(e: unknown, what = 'this pull request'): PullError {
  const { status, code, message } = (e ?? {}) as {
    status?: unknown;
    code?: unknown;
    message?: unknown;
  };
  if (typeof code === 'string' && SERVER_CODES.has(code) && typeof message === 'string') {
    return { code, message, action: ACTION[code] ?? '' };
  }
  if (status === 404) return { code: UNSUPPORTED, message: '', action: '' };
  return { code: 'unreachable', message: `Could not load ${what}.`, action: 'retry' };
}

/** True when asking again cannot change the answer: the pull request is
 *  merged or closed, is gone, or the workspace cannot read it at all.
 *  `permission_denied` is not settled: GitHub answers a repository the login
 *  cannot see like a missing one, and access can be granted. */
export function isSettled(pull: Pull | null, error: PullError | null): boolean {
  if (pull) return pull.state !== 'open';
  return error?.code === 'not_found' || error?.code === UNSUPPORTED;
}

/** `url` when it is an absolute http(s) address, else null. A check's or
 *  pull request's link must never be opened as `javascript:`, `intent:` or
 *  `file:`. The server drops those too; this is the second line. */
export function safeUrl(url: string | null | undefined): string | null {
  if (typeof url !== 'string') return null;
  const m = /^https?:\/\/([^/?#\s]+)/i.exec(url);
  return m && !/\s/.test(url) ? url : null;
}

/** How long to wait before asking again after `failures` failed (or stale)
 *  reads in a row: 0 when the last read was good, then 30 s, 60 s, 2 min and
 *  at most 5 min. GitHub's token is shared with publishing and boards, so a
 *  refusing or rate-limited GitHub must not be asked every 15 s. */
export function pollDelayMs(failures: number): number {
  if (failures <= 0) return 0;
  return Math.min(15_000 * 2 ** failures, 5 * 60_000);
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

/** How many checks show before "Show more". A matrix build can fail dozens
 *  at once, and the rest of the screen has to stay in reach. */
export const FIRST_CHECKS = 10;

/** The checks to show, and how many wait behind "Show more": failed and
 *  running ones first, passed ones only when nothing else is there or when
 *  asked for, and never more than the first few of a long list. */
export function foldChecks(items: PullCheck[], all: boolean): { shown: PullCheck[]; hidden: number } {
  const { loud, quiet } = splitChecks(items);
  const shown = all ? [...loud, ...quiet] : (loud.length ? loud : quiet).slice(0, FIRST_CHECKS);
  return { shown, hidden: items.length - shown.length };
}

/** What to ask before merging, or null to merge right away. A pull request
 *  that is ready, or has no checks at all, merges without a question; so does
 *  one whose live state is not known yet, where the server still decides. */
export function mergeQuestion(pull: Pull | null): string | null {
  if (!pull || pull.label === 'ready' || pull.label === 'no_checks') return null;
  return [pull.label_text, pull.note || pull.summary].filter(Boolean).join('. ');
}

/** What the review card's approve button does, from the stored record and
 *  the live read.
 *
 *  `merge_pr` follows the stored record (a PR that is not recorded as
 *  merged), never the live read alone: the server is what handles a PR that
 *  was merged or closed on GitHub. Already merged, it skips the merge, posts
 *  "Fixed in" and closes the item (for a record saved without `repo` or
 *  `head_sha` too: it asks GitHub first); closed, it refuses and posts
 *  nothing. The
 *  one exception is a live read that says closed without merging: there is
 *  nothing to merge, so the card says so and asks before running the staged
 *  actions (whose comment may still claim a fix). */
export type ApprovalPlan = {
  mergePr: boolean;
  canApprove: boolean;
  label: string;
  question: { title: string; message: string; confirmLabel: string } | null;
  /** One line under the PR when it was closed without merging, else ''. */
  closedNote: string;
};

export function approvalPlan(
  stored: { url?: string; merged?: boolean; number?: number | null } | null | undefined,
  pending: number,
  live: Pull | null,
): ApprovalPlan {
  const hasOpenPr = Boolean(stored?.url && !stored?.merged);
  const closed = live?.state === 'closed';
  const mergePr = hasOpenPr && !closed;
  const number = live?.number ?? stored?.number ?? '';
  const ask = live?.state === 'open' ? mergeQuestion(live) : null;
  return {
    mergePr,
    canApprove: pending > 0 || mergePr,
    label: mergePr
      ? live?.state === 'merged'
        ? 'Approve · PR merged'
        : pending > 0
          ? 'Approve & Merge'
          : 'Merge PR'
      : pending <= 1
        ? 'Approve'
        : `Approve ${pending}`,
    question: mergePr
      ? ask
        ? { title: 'Merge anyway?', message: ask, confirmLabel: 'Merge' }
        : null
      : closed && pending > 0
        ? {
            title: 'Approve without a merged PR?',
            message: `PR #${number} was closed without merging. The staged actions will still run, including any comment that says it fixed this.`,
            confirmLabel: 'Approve anyway',
          }
        : null,
    closedNote: closed
      ? `PR #${number} was closed without merging. Reopen it on GitHub to merge it, or approve the staged actions without it.`
      : '',
  };
}

const ORIGIN_NAME = { build: 'Build', factory: 'Factory' } as const;

/** The small line under a row's title. One repository needs no repository
 *  name on every row, and where a pull request was opened only tells them
 *  apart in the list of everyone's. */
export function rowMeta(pull: ListedPull, showRepo: boolean, showOrigin: boolean): string {
  return [
    showRepo ? `${pull.repo} #${pull.number}` : `#${pull.number}`,
    pull.summary,
    showOrigin && pull.origin ? ORIGIN_NAME[pull.origin.kind] : '',
  ].filter(Boolean).join(' · ');
}

/** What to say above a list that is not the whole truth, or null. `failed`
 *  is the last read's own failure: the rows on screen are then old ones. */
export function listNotice(
  list: PullList,
  failed: PullError | null,
): { error: PullError; prefix: string } | null {
  const error = failed ?? list.error;
  if (!error) return null;
  return { error, prefix: failed || list.stale ? 'Not updated.' : 'Some are missing.' };
}
