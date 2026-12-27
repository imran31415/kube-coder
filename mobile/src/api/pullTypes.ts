/** A pull request as `GET /api/pulls/{owner}/{repo}/{number}` sends it. The
 *  server picks the label and writes the short lines, so the phone and the
 *  dashboard always say the same thing. */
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
   *  merged without asking: a check nobody saw may have failed. */
  | 'checks_unknown'
  /** GitHub has not worked out yet whether it can merge. Never `ready`. */
  | 'checking';

export type CheckState = 'passed' | 'failed' | 'running' | 'skipped';

export interface PullCheck {
  id: string;
  name: string;
  state: CheckState;
  /** Null unless it is an http(s) address; still pass it through safeUrl. */
  url: string | null;
}

/** A failure in one short line. `action` names the one thing that helps. */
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
  state: 'open' | 'closed' | 'merged';
  draft: boolean;
  label: PullLabel;
  label_text: string;
  /** Check counts in words, e.g. "5 passed, 1 failed". '' when none. */
  summary: string;
  /** The one thing in the way of merging, or ''. */
  note: string;
  checks: {
    total: number;
    /** Failed first, then running, passed, skipped. */
    items: PullCheck[];
    truncated: boolean;
  };
  /** True when GitHub could not be reached and this is the last good read. */
  stale: boolean;
  error: PullError | null;
}

/** A pull request in the list (`GET /api/pulls`): counts, no single checks.
 *  `origin` says where KubeCoder opened it; null when it did not. */
export interface ListedPull extends Pull {
  origin: { kind: 'build' | 'factory' } | null;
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
  repos: string[];
  stale: boolean;
  error: PullError | null;
}
