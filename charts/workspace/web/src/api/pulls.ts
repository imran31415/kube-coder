import { ApiError, apiGet, apiPost } from './client';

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
  | 'checks_unknown'
  /** GitHub has not worked out yet whether it can merge. Never `ready`. */
  | 'checking';

/** The colour each label is shown in, the same wherever it appears. */
export const LABEL_TONE: Record<
  PullLabel,
  'neutral' | 'success' | 'warn' | 'danger' | 'accent'
> = {
  ready: 'success',
  checks_failing: 'danger',
  conflicts: 'danger',
  running: 'warn',
  review_needed: 'warn',
  blocked: 'warn',
  merged: 'accent',
  closed: 'neutral',
  draft: 'neutral',
  no_checks: 'neutral',
  checks_unknown: 'warn',
  checking: 'warn',
};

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
const freshly = (fresh: boolean) => (fresh ? { fresh: 1 } : undefined);

export const getPull = (repo: string, number: number, fresh = false) =>
  apiGet<Pull>(pullPath(repo, number), freshly(fresh));

/** Set by the server when it could not ask GitHub again and sent its last
 *  good answer instead. */
interface MaybeStale {
  stale?: boolean;
  error?: PullError | null;
}

/** The part of a failed check's log that says why it failed. */
export interface CheckLog extends MaybeStale {
  /** The command of the step that failed; '' when the log does not say. */
  step: string;
  excerpt: string;
}

export interface PullFile {
  path: string;
  /** GitHub's word: added, modified, removed, renamed. */
  status: string;
  additions: number;
  deletions: number;
  /** '' for a binary or very large file. */
  patch: string;
  /** True when the diff is longer than what was sent. */
  patch_cut: boolean;
}

export interface PullFiles extends MaybeStale {
  files: PullFile[];
  /** True when the pull request changes more files than are listed. */
  truncated: boolean;
}

export interface PullComment {
  author: string;
  /** What they wrote, as plain text. */
  text: string;
  /** GitHub's HTML of what they wrote. Show it with `PullText` only. */
  html: string;
  /** Its end was left out for length; the whole of it is on GitHub. */
  truncated?: boolean;
  /** A review's verdict in words ("Approved"), or ''. */
  note: string;
  /** ISO time. */
  at: string;
  url: string;
}

export interface PullConversation extends MaybeStale {
  /** The description as plain text. */
  description: string;
  /** GitHub's HTML of the description. Show it with `PullText` only. */
  description_html: string;
  /** Its end was left out for length; the whole of it is on GitHub. */
  description_truncated?: boolean;
  /** Oldest first. */
  comments: PullComment[];
  /** Older ones GitHub has that are not listed. */
  more: number;
}

export const getCheckLog = (repo: string, number: number, job: string, fresh = false) =>
  apiGet<CheckLog>(
    `${pullPath(repo, number)}/checks/${encodeURIComponent(job)}/log`,
    freshly(fresh),
  );

export const getPullFiles = (repo: string, number: number, fresh = false) =>
  apiGet<PullFiles>(`${pullPath(repo, number)}/files`, freshly(fresh));

export const getPullConversation = (repo: string, number: number, fresh = false) =>
  apiGet<PullConversation>(`${pullPath(repo, number)}/comments`, freshly(fresh));

/** Who can fix the failing checks: the Factory agent that opened the pull
 *  request, the Build working in its folder, or a new Build started there. */
export type FixTarget =
  | { kind: 'factory'; board_id: string; item_id: string }
  | { kind: 'build'; task_id: string }
  | { kind: 'new_build'; workdir: string; isolate: boolean; worktree_slug: string };

export interface FixPlan {
  /** null when it cannot be fixed from here; `reason` then says why. */
  target: FixTarget | null;
  reason: string;
  /** What the agent will be told. The user may edit it before it is sent. */
  message: string;
}

export const getFixPlan = (repo: string, number: number) =>
  apiGet<FixPlan>(`${pullPath(repo, number)}/fix`);

/** Start the new Build a `new_build` target names. Only the message comes
 *  from the page: its folder, agent, model and publish base come from the
 *  Build that opened the pull request, on the server. */
export const startFixBuild = (repo: string, number: number, message: string) =>
  apiPost<{ task_id: string }>(`${pullPath(repo, number)}/fix/build`, { message });

export type MergeMethod = 'squash' | 'merge' | 'rebase';

/** The pull request as GitHub has it after a change. null when the change
 *  went through and only the read after it failed. */
export interface Changed {
  pull: Pull | null;
  /** Running checks again: how many of the failed runs GitHub started. Some
   *  may start while GitHub refuses others. */
  started?: number;
  total?: number;
}

export const rerunFailedChecks = (repo: string, number: number) =>
  apiPost<Changed>(`${pullPath(repo, number)}/rerun`, {});

/** `headSha` is the commit the page is showing: a pull request that has
 *  moved on since is refused instead of merged unseen. */
export const mergePull = (repo: string, number: number, headSha: string, method: MergeMethod) =>
  apiPost<Changed>(`${pullPath(repo, number)}/merge`, { head_sha: headSha, method });

/** Where KubeCoder opened a pull request, so the page can link back. */
export type PullOrigin =
  | { kind: 'build'; repo: string; number: number; task_id: string; title: string }
  | {
      kind: 'factory';
      repo: string;
      number: number;
      board_id: string;
      item_id: string;
      title: string;
    };

/** A pull request in the list: counts, but no single checks. */
export interface ListedPull extends Pull {
  /** null for a pull request KubeCoder did not open. */
  origin: PullOrigin | null;
}

export interface PullGroup {
  id: 'needs_you' | 'running' | 'ready' | 'draft';
  title: string;
  pulls: ListedPull[];
}

/** `ours`: opened from a Build or the Factory. `all`: every open one. */
export type PullScope = 'ours' | 'all';

export interface PullList {
  scope: PullScope;
  /** In display order; a group with nothing in it is left out. */
  groups: PullGroup[];
  total: number;
  /** Further open pull requests on GitHub that are not listed. */
  more: number;
  /** The same count for each of `repos`. */
  more_by_repo: Record<string, number>;
  repos: string[];
  stale: boolean;
  error: PullError | null;
}

export const getPulls = (scope: PullScope, fresh = false) =>
  apiGet<PullList>('/api/pulls', fresh ? { scope, fresh: 1 } : { scope });

/** The server's `{error, code, action}` body, or a generic retry line when
 *  the request never got that far (offline, workspace restarting). */
export function pullErrorFrom(e: unknown, what = 'this pull request'): PullError {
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
  return { code: 'unreachable', message: `Could not load ${what}.`, action: 'retry' };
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
