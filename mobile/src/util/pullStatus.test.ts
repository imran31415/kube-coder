import { describe, expect, it } from 'vitest';
import type { ListedPull, Pull, PullCheck, PullList } from '../api/pullTypes';
import {
  approvalPlan,
  FIRST_CHECKS,
  foldChecks,
  isSettled,
  LABEL_TONE,
  listNotice,
  mergeQuestion,
  pollDelayMs,
  safeUrl,
  pullErrorFrom,
  repoFromPullUrl,
  rowMeta,
  splitChecks,
  UNSUPPORTED,
} from './pullStatus';

const check = (name: string, state: PullCheck['state']): PullCheck => ({ id: name, name, state, url: '' });

function pull(over: Partial<Pull> = {}): Pull {
  return {
    repo: 'acme/app', number: 42, title: 'Fix auth timeout',
    url: 'https://github.com/acme/app/pull/42', state: 'open', draft: false,
    label: 'ready', label_text: 'Ready', summary: '2 passed', note: '',
    checks: { total: 2, items: [check('lint', 'passed'), check('build', 'passed')], truncated: false },
    stale: false, error: null, ...over,
  };
}

/** What the API client throws: a message, the HTTP status and maybe a code. */
const apiError = (message: string, status: number, code?: string) =>
  Object.assign(new Error(message), { status, code });

describe('pullErrorFrom', () => {
  it("keeps the server's own short line", () => {
    expect(pullErrorFrom(apiError('GitHub is not connected.', 502, 'auth_required'))).toEqual({
      code: 'auth_required', message: 'GitHub is not connected.', action: '',
    });
  });

  it('offers Retry when GitHub could not be reached', () => {
    expect(pullErrorFrom(apiError('Could not reach GitHub.', 502, 'github_unavailable')).action).toBe('retry');
  });

  it('treats a 404 with no code as a workspace older than this feature', () => {
    expect(pullErrorFrom(apiError('404 Not Found', 404)).code).toBe(UNSUPPORTED);
    // The new server says so when it is the pull request that is missing.
    expect(pullErrorFrom(apiError('This pull request no longer exists.', 404, 'not_found')).code).toBe('not_found');
  });

  it('never shows a raw error: anything else is one generic line with Retry', () => {
    const generic = { code: 'unreachable', message: 'Could not load this pull request.', action: 'retry' };
    for (const e of [
      apiError('Network error: Failed to fetch', 0),
      apiError('Request timed out', 0),
      apiError('The workspace is asleep', 503, 'SLEEPING'),
      apiError('500 Internal Server Error', 500, 'internal_error'),
      new Error('boom'),
      null,
    ]) {
      expect(pullErrorFrom(e)).toEqual(generic);
    }
  });

  it('names what it could not load, so the list does not talk about one pull request', () => {
    expect(pullErrorFrom(new Error('boom'), 'pull requests').message).toBe('Could not load pull requests.');
  });
});

describe('isSettled', () => {
  it('keeps asking only while the answer can still change', () => {
    expect(isSettled(pull(), null)).toBe(false);
    expect(isSettled(pull({ state: 'merged' }), null)).toBe(true);
    expect(isSettled(pull({ state: 'closed' }), null)).toBe(true);
    expect(isSettled(null, null)).toBe(false);
    expect(isSettled(null, pullErrorFrom(apiError('Could not reach GitHub.', 502, 'github_unavailable')))).toBe(false);
    expect(isSettled(null, pullErrorFrom(apiError('gone', 404, 'not_found')))).toBe(true);
    expect(isSettled(null, pullErrorFrom(apiError('404 Not Found', 404)))).toBe(true);
  });
});

describe('repoFromPullUrl', () => {
  it('finds owner/name in a GitHub pull request URL only', () => {
    expect(repoFromPullUrl('https://github.com/acme/app/pull/42')).toBe('acme/app');
    expect(repoFromPullUrl('https://github.com/acme/app/pull/42/files')).toBe('acme/app');
    expect(repoFromPullUrl('https://gitlab.com/acme/app/-/merge_requests/1')).toBe('');
    expect(repoFromPullUrl('')).toBe('');
  });
});

describe('splitChecks', () => {
  it('puts failed and running checks up front and folds the rest', () => {
    const { loud, quiet } = splitChecks([
      check('tests', 'failed'), check('deploy', 'running'), check('lint', 'passed'), check('docs', 'skipped'),
    ]);
    expect(loud.map((c) => c.name)).toEqual(['tests', 'deploy']);
    expect(quiet.map((c) => c.name)).toEqual(['lint', 'docs']);
  });
});

describe('foldChecks', () => {
  const many = (state: PullCheck['state']) =>
    Array.from({ length: 12 }, (_, i) => check(`job-${i + 1}`, state));

  it('shows failed and running checks and counts the passed ones as hidden', () => {
    const { shown, hidden } = foldChecks(
      [check('lint', 'passed'), check('tests', 'failed'), check('deploy', 'running')], false,
    );
    expect(shown.map((c) => c.name)).toEqual(['tests', 'deploy']);
    expect(hidden).toBe(1);
  });

  it('shows every check when none failed or is running', () => {
    expect(foldChecks([check('lint', 'passed'), check('docs', 'skipped')], false).hidden).toBe(0);
  });

  it('shows only the first ten of a long list, failed or passed', () => {
    for (const state of ['failed', 'passed'] as const) {
      const { shown, hidden } = foldChecks([check('lint', 'passed'), ...many(state)], false);
      expect(shown).toHaveLength(FIRST_CHECKS);
      expect(hidden).toBe(3);
    }
  });

  it('shows everything when asked, failed ones still first', () => {
    const { shown, hidden } = foldChecks([check('lint', 'passed'), ...many('failed')], true);
    expect(shown).toHaveLength(13);
    expect(shown[12].name).toBe('lint');
    expect(hidden).toBe(0);
  });
});

describe('mergeQuestion', () => {
  it('merges without a question when ready, without checks, or not read yet', () => {
    expect(mergeQuestion(pull())).toBeNull();
    expect(mergeQuestion(pull({ label: 'no_checks', label_text: 'No checks', summary: '' }))).toBeNull();
    expect(mergeQuestion(null)).toBeNull();
  });

  it('otherwise says the label and the one thing in the way', () => {
    expect(mergeQuestion(pull({
      label: 'checks_failing', label_text: 'Checks failing',
      summary: '1 passed, 1 failed', note: 'GitHub still allows merging.',
    }))).toBe('Checks failing. GitHub still allows merging.');
    // No note: the counts stand in for it.
    expect(mergeQuestion(pull({ label: 'running', label_text: 'Running', summary: '1 passed, 1 running' })))
      .toBe('Running. 1 passed, 1 running');
  });
});

describe('LABEL_TONE', () => {
  it('colours only what needs attention', () => {
    expect(LABEL_TONE.ready).toBe('success');
    expect(LABEL_TONE.checks_failing).toBe('danger');
    expect(LABEL_TONE.conflicts).toBe('danger');
    expect(LABEL_TONE.draft).toBe('muted');
  });
});

describe('safeUrl', () => {
  it('lets only absolute http(s) addresses be opened', () => {
    for (const good of ['https://github.com/acme/app/pull/42', 'http://ci.example.test/1', 'HTTPS://x.test/a']) {
      expect(safeUrl(good)).toBe(good);
    }
    for (const bad of [
      'javascript:alert(1)', ' javascript:alert(1)', 'JavaScript:alert(1)', 'data:text/html,x',
      'intent://scan/#Intent;scheme=zxing;end', 'tel:123', 'file:///etc/passwd', '//evil.test/x',
      '/relative', 'https://', 'https:', '', null, undefined,
    ]) {
      expect(safeUrl(bad as string | null | undefined)).toBeNull();
    }
  });
});

describe('checks_unknown', () => {
  const unknown = pull({
    label: 'checks_unknown', label_text: 'Checks unknown', summary: '',
    checks: { total: 0, items: [], truncated: false },
    error: { code: 'checks_denied', message: 'GitHub did not allow reading checks.', action: 'open' },
  });

  it('is never merged without asking', () => {
    expect(mergeQuestion(unknown)).toBe('Checks unknown');
    expect(approvalPlan({ url: 'https://github.com/acme/app/pull/42', merged: false, number: 42 }, 1, unknown).question)
      .toEqual({ title: 'Merge anyway?', message: 'Checks unknown', confirmLabel: 'Merge' });
  });

  it('is coloured as something to look at', () => {
    expect(LABEL_TONE.checks_unknown).toBe('warning');
  });
});

describe('checking', () => {
  const checking = pull({
    label: 'checking', label_text: 'Checking', summary: '',
    note: 'GitHub is still checking if this can merge.',
  });

  it('is never merged without asking', () => {
    expect(mergeQuestion(checking)).toBe('Checking. GitHub is still checking if this can merge.');
  });

  it('is coloured like running', () => {
    expect(LABEL_TONE.checking).toBe(LABEL_TONE.running);
  });
});

describe('permission_denied', () => {
  const denied = pullErrorFrom(apiError('GitHub did not allow reading this pull request.', 502, 'permission_denied'));

  it('offers to open the pull request on GitHub', () => {
    expect(denied.action).toBe('open');
    expect(pullErrorFrom(apiError('GitHub did not allow reading checks.', 502, 'checks_denied')).action).toBe('open');
  });

  it('is not final: a repository GitHub will not show may come back', () => {
    expect(isSettled(null, denied)).toBe(false);
  });
});

describe('pollDelayMs', () => {
  it('asks at the normal pace until something goes wrong', () => {
    expect(pollDelayMs(0)).toBe(0);
  });

  it('waits longer after each failure in a row, up to a cap', () => {
    const waits = [1, 2, 3, 4, 5, 6, 10, 50].map(pollDelayMs);
    expect(waits[0]).toBeGreaterThan(0);
    for (let i = 1; i < waits.length; i++) expect(waits[i]).toBeGreaterThanOrEqual(waits[i - 1]);
    expect(waits[waits.length - 1]).toBeLessThanOrEqual(5 * 60_000);
    expect(waits[waits.length - 1]).toBeGreaterThan(waits[0]);
  });
});

describe('approvalPlan', () => {
  const stored = { url: 'https://github.com/acme/app/pull/42', merged: false, number: 42 };

  it('merges an open PR, asking only when it is not ready', () => {
    const ready = approvalPlan(stored, 1, pull());
    expect(ready).toMatchObject({ mergePr: true, canApprove: true, label: 'Approve & Merge', question: null, closedNote: '' });
    expect(approvalPlan(stored, 0, pull()).label).toBe('Merge PR');
    expect(approvalPlan(stored, 1, null)).toMatchObject({ mergePr: true, question: null });
    expect(approvalPlan(stored, 1, pull({ label: 'checks_failing', label_text: 'Checks failing', summary: '1 failed' })).question)
      .toEqual({ title: 'Merge anyway?', message: 'Checks failing. 1 failed', confirmLabel: 'Merge' });
  });

  it('keeps merge_pr when GitHub says merged, so the server can close the item', () => {
    const merged = pull({ state: 'merged', label: 'merged', label_text: 'Merged', summary: '' });
    expect(approvalPlan(stored, 1, merged)).toMatchObject({
      mergePr: true, canApprove: true, label: 'Approve · PR merged', question: null,
    });
    // Nothing staged: still approvable, or close-on-merge never runs.
    expect(approvalPlan(stored, 0, merged)).toMatchObject({ mergePr: true, canApprove: true });
  });

  it('keeps merge_pr for a merged PR on a record saved before repo and head_sha were stored', () => {
    // The server asks GitHub for such a record (repo from the URL) and runs
    // close-on-merge when it is merged; a plain approval never would.
    const merged = pull({ state: 'merged', label: 'merged', label_text: 'Merged', summary: '' });
    const old = { url: 'https://github.com/acme/app/pull/42', merged: false, number: 42 };
    expect(approvalPlan(old, 1, merged)).toMatchObject({ mergePr: true, canApprove: true, question: null });
    expect(approvalPlan(old, 0, merged)).toMatchObject({ mergePr: true, canApprove: true });
    expect(approvalPlan({ ...old, number: null }, 0, merged).mergePr).toBe(true);
  });

  it('says a PR closed without merging, and asks before posting staged comments', () => {
    const closed = pull({ state: 'closed', label: 'closed', label_text: 'Closed', summary: '' });
    const plan = approvalPlan(stored, 1, closed);
    expect(plan.mergePr).toBe(false);
    expect(plan.label).toBe('Approve');
    expect(plan.closedNote).toContain('PR #42 was closed without merging');
    expect(plan.question?.title).toBe('Approve without a merged PR?');
    expect(plan.question?.confirmLabel).toBe('Approve anyway');
    // Nothing staged and nothing to merge: nothing to approve.
    expect(approvalPlan(stored, 0, closed).canApprove).toBe(false);
  });

  it('with no open PR on record, approves the staged actions as before', () => {
    expect(approvalPlan(null, 2, null)).toMatchObject({ mergePr: false, canApprove: true, label: 'Approve 2', question: null });
    expect(approvalPlan({ ...stored, merged: true }, 0, null)).toMatchObject({ mergePr: false, canApprove: false });
  });
});

const listed = (over: Partial<ListedPull> = {}): ListedPull => ({ ...pull(), origin: null, ...over });

describe('rowMeta', () => {
  it('leaves the repository out when there is only one', () => {
    expect(rowMeta(listed(), false, false)).toBe('#42 · 2 passed');
    expect(rowMeta(listed(), true, false)).toBe('acme/app #42 · 2 passed');
  });

  it('says where it was opened only in the list of everyone\'s', () => {
    const fromBuild = listed({ origin: { kind: 'build' } });
    expect(rowMeta(fromBuild, false, false)).toBe('#42 · 2 passed');
    expect(rowMeta(fromBuild, false, true)).toBe('#42 · 2 passed · Build');
    expect(rowMeta(listed({ origin: { kind: 'factory' }, summary: '' }), false, true)).toBe('#42 · Factory');
    // Not opened here: nothing to say.
    expect(rowMeta(listed(), false, true)).toBe('#42 · 2 passed');
  });
});

describe('listNotice', () => {
  const list = (over: Partial<PullList> = {}): PullList => ({
    scope: 'ours', groups: [], total: 1, more: 0, repos: ['acme/app'], stale: false, error: null, ...over,
  });
  const down = { code: 'github_unavailable', message: 'Could not reach GitHub.', action: 'retry' as const };

  it('says nothing when the list is whole and fresh', () => {
    expect(listNotice(list(), null)).toBeNull();
  });

  it('marks old rows as not updated', () => {
    // The read itself failed: what is on screen is the previous answer.
    expect(listNotice(list(), down)).toEqual({ error: down, prefix: 'Not updated.' });
    // The server sent its last good answer.
    expect(listNotice(list({ stale: true, error: down }), null)).toEqual({ error: down, prefix: 'Not updated.' });
  });

  it('says some are missing when only part of the list could be read', () => {
    const denied = { code: 'permission_denied', message: 'GitHub did not allow reading acme/app.', action: '' as const };
    expect(listNotice(list({ error: denied }), null)).toEqual({ error: denied, prefix: 'Some are missing.' });
  });
});
