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
  | 'checks_unknown';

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
