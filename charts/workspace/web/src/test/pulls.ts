import type { ListedPull, Pull, PullCheck, PullGroup, PullList } from '../api/pulls';

/** A check as the server sends it. */
export function mkCheck(name: string, state: PullCheck['state'] = 'passed'): PullCheck {
  return { id: name, name, state, url: `https://github.com/acme/app/runs/${name}` };
}

/** An open pull request that is ready to merge, with two passed checks. */
export function mkPull(over: Partial<Pull> = {}): Pull {
  const items = over.checks?.items ?? [mkCheck('lint'), mkCheck('build')];
  const count = (state: PullCheck['state']) => items.filter((c) => c.state === state).length;
  return {
    repo: 'acme/app',
    number: 42,
    title: 'Fix auth timeout',
    url: 'https://github.com/acme/app/pull/42',
    author: 'someone',
    branch: 'kc/fix',
    base: 'main',
    head_sha: 'abc1234567890',
    updated_at: '2026-12-22T12:00:00Z',
    state: 'open',
    draft: false,
    label: 'ready',
    label_text: 'Ready',
    summary: `${items.length} passed`,
    note: '',
    review: 'none',
    merge: { can_merge: true, reason: 'ready', text: '' },
    stale: false,
    error: null,
    ...over,
    checks: {
      passed: count('passed'),
      failed: count('failed'),
      running: count('running'),
      skipped: count('skipped'),
      total: items.length,
      truncated: false,
      ...over.checks,
      items,
    },
  };
}

/** A pull request as the list sends it: `mkPull` plus where it came from. */
export function mkListed(over: Partial<ListedPull> = {}): ListedPull {
  return { ...mkPull(over), origin: over.origin ?? null };
}

const GROUP_TITLE: Record<PullGroup['id'], string> = {
  needs_you: 'Needs you',
  running: 'Running',
  ready: 'Ready',
  draft: 'Drafts',
};

/** The list answer for the given groups, with the totals worked out. */
export function mkPullList(
  groups: Partial<Record<PullGroup['id'], ListedPull[]>> = {},
  over: Partial<PullList> = {},
): PullList {
  const built = (Object.keys(GROUP_TITLE) as PullGroup['id'][])
    .filter((id) => groups[id]?.length)
    .map((id) => ({ id, title: GROUP_TITLE[id], pulls: groups[id]! }));
  const pulls = built.flatMap((g) => g.pulls);
  return {
    scope: 'ours',
    groups: built,
    total: pulls.length,
    more: 0,
    more_by_repo: {},
    repos: [...new Set(pulls.map((p) => p.repo))],
    stale: false,
    error: null,
    ...over,
  };
}
