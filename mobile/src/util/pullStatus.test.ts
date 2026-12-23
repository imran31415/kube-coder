import { describe, expect, it } from 'vitest';
import type { Pull, PullCheck } from '../api/pullTypes';
import {
  isSettled,
  LABEL_TONE,
  mergeQuestion,
  pullErrorFrom,
  repoFromPullUrl,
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
