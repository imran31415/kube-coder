import { render, screen, waitFor, fireEvent } from '@testing-library/preact';
import { describe, expect, it, beforeEach, afterEach, vi } from 'vitest';
import { MissionDrawer, knownFailureDraft } from './MissionDrawer';
import { serverMode } from '../../store/server-mode';
import { memoryDraft } from '../../store/memory';
import { currentPath, currentSearch } from '../../store/router';
import type { MissionCard, MissionDetail } from '../../api/mission';

const now = Math.floor(Date.now() / 1000);

function card(over: Partial<MissionCard>): MissionCard {
  return {
    id: 'build:t1', ref_id: 't1', kind: 'build', state: 'running',
    title: 'a build', headline: 'doing things',
    assistant: 'claude', model: '', workdir: '/home/dev/kube-coder',
    repo: 'kube-coder', branch: 'kc/issue-425',
    created_at: now - 60, updated_at: now, finished_at: null,
    waiting_since: null, waiting_prompt: null, outcome: null,
    evidence: [], parent_id: null, children: [],
    ...over,
  };
}

function detail(over: Partial<MissionDetail> = {}): MissionDetail {
  return {
    card: card({}),
    timeline: [
      { at: now - 60, kind: 'start', text: 'Started', detail: 'fix the bug', link: null, status: 'ok' },
      {
        at: now - 30, kind: 'subagent', text: 'Spawned sub-agent — task t2',
        detail: 'explore', link: 'subagent:t2', status: 'ok',
      },
    ],
    output_tail: 'All tests green',
    ...over,
  };
}

/** URL-aware fetch stub: GET detail returns `payload`; every request is
 *  recorded so tests can assert on the POSTs the composer fires. */
function stubFetch(payload: MissionDetail) {
  const calls: { url: string; init?: RequestInit }[] = [];
  globalThis.fetch = vi.fn(async (url: RequestInfo | URL, init?: RequestInit) => {
    calls.push({ url: String(url), init });
    return {
      ok: true, status: 200,
      headers: { get: () => 'application/json' },
      json: async () => (String(url).includes('/missioncontrol/cards/') ? payload : {}),
    };
  }) as unknown as typeof fetch;
  return calls;
}

const realFetch = globalThis.fetch;

beforeEach(() => {
  serverMode.value = { readOnly: false, authed: true, authMode: 'basic' };
});
afterEach(() => {
  globalThis.fetch = realFetch;
  vi.restoreAllMocks();
});

describe('MissionDrawer', () => {
  it('renders nothing fetched when closed', () => {
    const calls = stubFetch(detail());
    render(<MissionDrawer cardId={null} onClose={() => {}} />);
    expect(calls).toHaveLength(0);
  });

  it('loads and renders timeline, output tail and composer for a live build', async () => {
    stubFetch(detail());
    render(<MissionDrawer cardId="build:t1" onClose={() => {}} />);
    await waitFor(() => {
      expect(screen.getByText('Started')).toBeInTheDocument();
    });
    // Timeline cross-link renders as a button; output tail and composer show.
    expect(screen.getByRole('button', { name: 'Spawned sub-agent — task t2' })).toBeInTheDocument();
    expect(screen.getByText('All tests green')).toBeInTheDocument();
    expect(screen.getByLabelText('Follow-up message')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Open full session' })).toBeInTheDocument();
  });

  it('carries the same label as the card it was opened from', async () => {
    const board = { id: 'splitpot', item_id: '8' };
    const labelOf = async (over: Partial<MissionCard>) => {
      stubFetch(detail({ card: card(over) }));
      const drawer = render(<MissionDrawer cardId="build:t1" onClose={() => {}} />);
      await screen.findByText('Started');
      const text = document.querySelector('.mission-drawer-meta .mission-kind')?.textContent;
      drawer.unmount();
      return text;
    };
    expect(await labelOf({ board })).toBe('FACTORY');
    expect(await labelOf({})).toBe('BUILD');
    expect(await labelOf({ kind: 'subagent' })).toBe('SUB-AGENT');
    // Without the Factory there is no source to open, so it is a plain Build.
    serverMode.value = { ...serverMode.value, boardEnabled: false };
    expect(await labelOf({ board })).toBe('BUILD');
  });

  it('opens the source from the FACTORY label', async () => {
    stubFetch(detail({ card: card({ board: { id: 'splitpot', item_id: '8' } }) }));
    render(<MissionDrawer cardId="build:t1" onClose={() => {}} />);
    (await screen.findByRole('button', { name: 'FACTORY' })).click();
    expect(currentPath.value).toBe('/board');
    expect(currentSearch.value).toBe('?board=splitpot');
  });

  it('sends a follow-up to the task message endpoint', async () => {
    const calls = stubFetch(detail());
    render(<MissionDrawer cardId="build:t1" onClose={() => {}} />);
    await waitFor(() => {
      expect(screen.getByLabelText('Follow-up message')).toBeInTheDocument();
    });
    fireEvent.input(screen.getByLabelText('Follow-up message'), {
      target: { value: 'also update the docs' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    await waitFor(() => {
      expect(calls.some(
        (c) => c.url.includes('/api/claude/tasks/t1/message') && c.init?.method === 'POST',
      )).toBe(true);
    });
  });

  it('sends chat follow-ups to the hypervisor thread endpoint', async () => {
    const chat = card({ id: 'chat:h1', ref_id: 'h1', kind: 'chat', state: 'done' });
    const calls = stubFetch(detail({ card: chat, output_tail: '' }));
    render(<MissionDrawer cardId="chat:h1" onClose={() => {}} />);
    await waitFor(() => {
      expect(screen.getByLabelText('Follow-up message')).toBeInTheDocument();
    });
    fireEvent.input(screen.getByLabelText('Follow-up message'), {
      target: { value: 'resume and summarize' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Send' }));
    await waitFor(() => {
      expect(calls.some(
        (c) => c.url.includes('/api/hypervisor/threads/h1/messages') && c.init?.method === 'POST',
      )).toBe(true);
    });
  });

  it('hides the composer for a finished build', async () => {
    const done = card({ state: 'done', finished_at: now - 100, outcome: { ok: true, detail: 'completed' } });
    stubFetch(detail({ card: done }));
    render(<MissionDrawer cardId="build:t1" onClose={() => {}} />);
    await waitFor(() => {
      expect(screen.getByText('Started')).toBeInTheDocument();
    });
    expect(screen.queryByLabelText('Follow-up message')).toBeNull();
  });

  it('shows an error when the card has aged off the board', async () => {
    globalThis.fetch = vi.fn(async () => ({
      ok: false, status: 404,
      headers: { get: () => 'application/json' },
      json: async () => ({ error: 'Card not found' }),
    })) as unknown as typeof fetch;
    render(<MissionDrawer cardId="build:gone" onClose={() => {}} />);
    await waitFor(() => {
      expect(screen.getByRole('alert')).toBeInTheDocument();
    });
  });

  it('renders build tool calls with durations, exit codes, errors, and privileged ops (#950)', async () => {
    const buildCard = card({
      state: 'done',
      finished_at: now - 5,
      auto_approve: true,
      trace: {
        coverage: 'measured',
        tool_calls: 2,
        tool_errors: 1,
        interrupted: 0,
        edits: 1,
        runs: 1,
        last_edit_at: now - 30,
        last_run_at: now - 10,
      },
      privileged_ops: [
        {
          id: 'c2',
          tool: 'Bash',
          rule: 'rm_rf',
          label: 'rm -rf · outside workdir',
          summary: 'rm -rf /outside/dir',
        },
      ],
    });
    stubFetch(detail({
      card: buildCard,
      timeline: [
        { at: now - 60, kind: 'start', text: 'Started', detail: 'fix bug', link: null, status: 'ok' },
        {
          at: now - 30, kind: 'tool', text: 'Using Edit', detail: 'src/a.ts',
          link: null, status: 'ok', duration_ms: 120, action: 'edit',
        },
        {
          at: now - 10, kind: 'tool', text: 'Using Bash', detail: 'rm -rf /outside/dir',
          link: null, status: 'error', duration_ms: 8123, action: 'run',
          exit_code: 1, error: 'Exit code 1: permission denied',
          privileged: { rule: 'rm_rf', label: 'rm -rf · outside workdir' },
        },
      ],
    }));
    render(<MissionDrawer cardId="build:t1" onClose={() => {}} />);
    await waitFor(() => {
      expect(screen.getByText('Using Bash')).toBeInTheDocument();
    });
    expect(screen.getByText('120ms')).toBeInTheDocument();
    expect(screen.getByText('8.1s')).toBeInTheDocument();
    expect(screen.getByText('exit 1')).toBeInTheDocument();
    expect(screen.getByText('Exit code 1: permission denied')).toBeInTheDocument();
    expect(screen.getByText(/1 privileged op\b/)).toBeInTheDocument();
    expect(screen.getByText(/2 tools/)).toBeInTheDocument();
  });

  it('shows honest coverage notice for non-Claude assistants (#950)', async () => {
    const codexCard = card({
      assistant: 'codex',
      trace: {
        coverage: 'none',
        tool_calls: 0,
        tool_errors: 0,
        interrupted: 0,
        edits: 0,
        runs: 0,
        last_edit_at: null,
        last_run_at: null,
      },
    });
    stubFetch(detail({ card: codexCard }));
    render(<MissionDrawer cardId="build:t1" onClose={() => {}} />);
    await waitFor(() => {
      expect(screen.getByText(/No tool trace \(codex is not instrumented\)/)).toBeInTheDocument();
    });
  });

  it('displays outcome attribution and unverified reasons in the drawer (#951)', async () => {
    const failedCard = card({
      state: 'done',
      finished_at: now - 10,
      outcome: {
        ok: false,
        label: 'failed',
        failure_class: 'verify',
        detail: 'failed · verify',
        attribution: 'observed 500, expected 200, because auth header missing',
      },
    });
    stubFetch(detail({ card: failedCard }));
    render(<MissionDrawer cardId="build:t1" onClose={() => {}} />);
    await waitFor(() => {
      expect(screen.getByText(/failed · verify/)).toBeInTheDocument();
    });
    expect(screen.getByText('observed 500, expected 200, because auth header missing')).toBeInTheDocument();
  });

  it('shows intervention log with Avoidable? and Harness gap pickers on finished Builds (#954)', async () => {
    const doneCard = card({ state: 'done', finished_at: now - 10, interventions_count: 1 });
    const calls = stubFetch(detail({
      card: doneCard,
      interventions: [
        {
          id: 'int-1',
          ts: '2026-12-07T00:00:00Z',
          ts_epoch: now - 40,
          kind: 'approval',
          actor: 'user',
          detail: { prompt: '1' },
          answers_prompt: 'Allow Bash?',
          avoidable: null,
          harness_gap: null,
          labelled_at: null,
        },
      ],
    }));
    render(<MissionDrawer cardId="build:t1" onClose={() => {}} />);
    await waitFor(() => {
      expect(screen.getByText(/Interventions \(1\)/)).toBeInTheDocument();
    });
    expect(screen.getByText(/M-HIR is computed only over labelled finished Builds/i)).toBeInTheDocument();
    expect(screen.getByText(/Allow Bash\?/)).toBeInTheDocument();

    const avoidSelect = screen.getByLabelText('Avoidable for approval by user') as HTMLSelectElement;
    const gapSelect = screen.getByLabelText('Harness gap for approval by user') as HTMLSelectElement;
    fireEvent.change(avoidSelect, { target: { value: 'yes' } });
    await waitFor(() => {
      const post = calls.find((c) => c.url.includes('/api/claude/tasks/t1/interventions/int-1/label'));
      expect(post).toBeTruthy();
      expect(post?.init?.method).toBe('POST');
      expect(JSON.parse(String(post?.init?.body))).toEqual({ avoidable: 'yes', harness_gap: null });
      expect(avoidSelect.value).toBe('yes');
      expect(gapSelect.disabled).toBe(false);
    });

    fireEvent.change(gapSelect, { target: { value: 'missing tool/permission' } });
    await waitFor(() => {
      const posts = calls.filter((c) => c.url.includes('/api/claude/tasks/t1/interventions/int-1/label'));
      expect(posts.length).toBe(2);
      expect(JSON.parse(String(posts[1]?.init?.body))).toEqual({
        avoidable: 'yes',
        harness_gap: 'missing tool/permission',
      });
    });
  });
});

describe('Save as known failure (#956)', () => {
  const failed = (over: Partial<MissionCard> = {}) => card({
    state: 'done', title: 'Fix the Login Flow!', project_id: 'kc',
    outcome: { ok: false, detail: 'tests failed (3)', label: 'failed',
               attribution: 'gh token expired: git push 401' },
    ...over,
  });

  afterEach(() => {
    memoryDraft.value = null;
    currentPath.value = '/';
  });

  it('builds a Symptom/Cause/Fix draft under the Build\'s project', () => {
    expect(knownFailureDraft(failed())).toEqual({
      namespace: 'project.kc.failures',
      key: 'fix-the-login-flow',
      // The attribution is what was observed; `detail` is only a status label.
      value: 'Symptom: gh token expired: git push 401\nCause: \nFix: ',
      kind: 'semantic',
      importance: 0.7,
      tags: ['failure'],
    });
    const noProject = knownFailureDraft(failed({ project_id: '', title: '!!!' }));
    expect(noProject?.namespace).toBe('user.failures');
    expect(noProject?.key).toBe('build-t1');
  });

  it('offers nothing unless the Build failed with a known cause', () => {
    expect(knownFailureDraft(card({}))).toBeNull();
    expect(knownFailureDraft(failed({ outcome: { ok: true, detail: 'ok' } }))).toBeNull();
    expect(knownFailureDraft(failed({ outcome: { ok: false, detail: 'failed' } }))).toBeNull();
    // A person stopped it: nothing about the environment to remember.
    expect(knownFailureDraft(failed({ outcome: { ok: false, detail: 'killed',
      failure_class: 'intervention', attribution: 'status: killed' } }))).toBeNull();
  });

  it('hands the draft to the Memory tab and goes there', async () => {
    stubFetch(detail({ card: failed() }));
    const onClose = vi.fn();
    render(<MissionDrawer cardId="build:t1" onClose={onClose} />);
    const btn = await screen.findByRole('button', { name: 'Save as known failure' });
    fireEvent.click(btn);
    expect(memoryDraft.value?.namespace).toBe('project.kc.failures');
    expect(onClose).toHaveBeenCalled();
    expect(currentPath.value).toBe('/memory');
  });

  it('is hidden on a succeeded Build and in read-only mode', async () => {
    stubFetch(detail({ card: card({ state: 'done', outcome: { ok: true, detail: 'done' } }) }));
    const { unmount } = render(<MissionDrawer cardId="build:t1" onClose={() => {}} />);
    await screen.findByRole('button', { name: 'Open full session' });
    expect(screen.queryByRole('button', { name: 'Save as known failure' })).toBeNull();
    unmount();

    serverMode.value = { readOnly: true, authed: true, authMode: 'basic' };
    stubFetch(detail({ card: failed() }));
    render(<MissionDrawer cardId="build:t1" onClose={() => {}} />);
    await screen.findByRole('button', { name: 'Open full session' });
    expect(screen.getByText('tests failed (3)', { exact: false })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Save as known failure' })).toBeNull();
  });
});
