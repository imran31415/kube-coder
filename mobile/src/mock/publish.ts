import type { PublishStatus } from '../api/publishTypes';
import type { Pull, PullList, PullScope } from '../api/pullTypes';

const states = new Map<string, PublishStatus>();
export function mockPublish(id: string): PublishStatus {
  if (!states.has(id)) states.set(id, {
    supported: true, eligibility: { can_prepare: id === 'publish-demo', can_publish: false,
      reason: id === 'publish-demo' ? null : { code: 'writer_active', message: 'End the Build session before reviewing changes for publication.' } },
    preparing: null, preparation_error: null, preparation: null, operation: null, pr: null,
  });
  return JSON.parse(JSON.stringify(states.get(id)));
}
export function mockPublishAction(id: string, action: string, body: unknown): PublishStatus {
  const s = mockPublish(id);
  const b = body as Record<string, unknown>;
  if (action === 'prepare') {
    s.eligibility.can_publish = true;
    s.preparation = { id: 'prep-demo', fingerprint: 'demo-snapshot', draft_revision: 1,
      title: 'Add a health check endpoint', body: '## Changes\n\nAdd /healthz and a regression test.\n\n## Testing\n\nResults for this exact revision are unknown.',
      draft: false, summary_status: 'ready', author: { name: 'Demo developer', email: 'demo@example.test' }, checks: { state: 'unknown' },
      destination: { head_repo: 'demo/example', head_branch: 'kc/health-check', base_repo: 'demo/example', base_branch: 'develop', identity: 'personal:demo' },
      files: [{ path: 'server.py', added: 8, deleted: 0, binary: false }, { path: 'tests/health_test.py', added: 12, deleted: 0, binary: false }],
    };
  } else if (action === 'draft' && s.preparation) {
    if (b.draft_revision !== s.preparation.draft_revision) throw new Error('Description changed on another device.');
    s.preparation = { ...s.preparation, title: String(b.title), body: String(b.body), draft: b.draft === true, draft_revision: s.preparation.draft_revision + 1 };
  } else if (!action && s.preparation) {
    s.operation = { id: 'pub-demo', preparation_id: s.preparation.id, stage: 'published', commit_sha: 'a1b2c3d' };
    s.pr = { number: 42, url: 'https://github.com/demo/example/pull/42', state: 'open', draft: s.preparation.draft, head_sha: 'a1b2c3d' };
  }
  states.set(id, s);
  return mockPublish(id);
}

/** Demo mode: three pull requests, one for each thing a list can say. */
const DEMO_PULLS = [
  { number: 41, title: 'Fix the login timeout', label: 'checks_failing', label_text: 'Checks failing',
    group: 'needs_you', origin: 'build', checks: { 'unit tests': 'failed', lint: 'passed', build: 'passed' } },
  { number: 43, title: 'Add a dark mode toggle', label: 'running', label_text: 'Running',
    group: 'running', origin: 'factory', checks: { 'unit tests': 'running', lint: 'passed', build: 'passed' } },
  { number: 42, title: 'Add a health check endpoint', label: 'ready', label_text: 'Ready',
    group: 'ready', origin: 'build', checks: { lint: 'passed', 'unit tests': 'passed', build: 'passed' } },
] as const;
const GROUP_TITLE = { needs_you: 'Needs you', running: 'Running', ready: 'Ready' } as const;

/** Demo mode: a listed pull request, or a ready one for any other number. */
export function mockPull(repo: string, number: number): Pull {
  const demo = DEMO_PULLS.find((p) => p.number === number) ?? DEMO_PULLS[2];
  const items = Object.entries(demo.checks).map(([name, state]) => ({ id: '', name, state, url: '' }));
  const count = (state: string) => items.filter((c) => c.state === state).length;
  const summary = (['passed', 'failed', 'running'] as const)
    .filter((state) => count(state)).map((state) => `${count(state)} ${state}`).join(', ');
  return {
    repo, number, title: demo.title, url: `https://github.com/${repo}/pull/${number}`,
    state: 'open', draft: false, label: demo.label, label_text: demo.label_text, summary, note: '',
    checks: { total: items.length, items, truncated: false }, stale: false, error: null,
  };
}

/** Demo mode: the same three, grouped the way the server groups them. */
export function mockPullList(scope: PullScope): PullList {
  const repo = 'demo/example';
  const groups = DEMO_PULLS.map((p) => ({
    id: p.group, title: GROUP_TITLE[p.group],
    pulls: [{ ...mockPull(repo, p.number), origin: { kind: p.origin } }],
  }));
  return { scope, groups, total: groups.length, more: 0, repos: [repo], stale: false, error: null };
}
