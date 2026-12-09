import { fireEvent, render, screen, waitFor } from '@testing-library/preact';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cardHref, MissionCard } from './MissionCard';
import type { MissionCard as Card } from '../../api/mission';
import { currentPath } from '../../store/router';
import { serverMode } from '../../store/server-mode';
import { toasts } from '../../store/ui';

describe('cardHref (#467 CTO routing, merged in #683)', () => {
  it('routes a chat card to its own chat', () => {
    expect(cardHref('chat:abc123')).toBe('/hypervisor/abc123');
  });

  it('does so for a CTO chat too, instead of dropping the thread', () => {
    // It used to route to the /cto page, because Chat's list excluded CTO
    // threads and the thread URL had nothing to open. One list (#683) means a
    // card pointing at a conversation can finally open that conversation.
    expect(cardHref('chat:abc123')).toBe('/hypervisor/abc123');
  });

  it('routes build / subagent cards to the task detail', () => {
    expect(cardHref('build:t1')).toBe('/tasks/t1');
    expect(cardHref('subagent:s1')).toBe('/tasks/s1');
  });
});

describe('MissionCard waiting_reason', () => {
  const now = Math.floor(Date.now() / 1000);
  const card = (over: Partial<Card>): Card => ({
    id: 'build:1', ref_id: '1', kind: 'build', state: 'waiting',
    title: 'a build', headline: '', assistant: 'claude', model: '',
    workdir: '', repo: '', branch: '', created_at: now - 600, updated_at: now,
    finished_at: null, waiting_since: now - 120, waiting_prompt: null,
    outcome: null, evidence: [], parent_id: null, children: [],
    ...over,
  });
  const article = (container: Element) => container.querySelector('article') as HTMLElement;

  it('takes an idle card out of the attention treatment', () => {
    const { container } = render(<MissionCard card={card({ waiting_reason: 'idle' })} />);
    expect(article(container).className).toContain('mission-card-idle');
    expect(article(container).className).not.toContain('mission-card-attn');
    expect(screen.getByText('idle')).toBeInTheDocument();
    expect(screen.getByText('2m idle')).toBeInTheDocument();
    expect(article(container).textContent).not.toMatch(/\b(done|finished)\b/i);
  });

  it.each([
    ['question', 'question'],
    ['trust_dialog', 'trust dialog'],
    ['undelivered', 'prompt unsent'],
  ] as const)('keeps a %s card in the attention treatment', (reason, label) => {
    const { container } = render(<MissionCard card={card({ waiting_reason: reason })} />);
    expect(article(container).className).toContain('mission-card-attn');
    expect(screen.getByText(label)).toBeInTheDocument();
    expect(screen.getByText('2m waiting')).toBeInTheDocument();
  });

  it('leaves a waiting card with no reason exactly as it was', () => {
    const { container } = render(<MissionCard card={card({})} />);
    expect(article(container).className).toContain('mission-card-attn');
    expect(container.querySelector('.mission-reason')).toBeNull();
  });
});

describe('MissionCard privileged_ops (#950)', () => {
  const now = Math.floor(Date.now() / 1000);
  const baseCard = (over: Partial<Card>): Card => ({
    id: 'build:p1', ref_id: 'p1', kind: 'build', state: 'done',
    title: 'skip-perm build', headline: '', assistant: 'claude', model: '',
    workdir: '/home/dev/proj', repo: 'proj', branch: 'main',
    created_at: now - 300, updated_at: now - 10, finished_at: now - 10,
    waiting_since: null, waiting_prompt: null,
    outcome: { ok: true, detail: 'completed' }, evidence: [],
    parent_id: null, children: [],
    ...over,
  });

  it('shows a privileged-ops badge and list for rm -rf outside workdir under auto_approve', () => {
    render(
      <MissionCard
        card={baseCard({
          auto_approve: true,
          privileged_ops: [
            {
              id: 't1',
              tool: 'Bash',
              rule: 'rm_rf',
              rules: ['rm_rf', 'outside_workdir'],
              label: 'rm -rf · outside workdir',
              summary: 'rm -rf /var/cache/outside',
            },
          ],
        })}
      />,
    );
    expect(screen.getByText(/1 privileged op\b/)).toBeInTheDocument();
    expect(screen.getByText('auto-approve')).toBeInTheDocument();
    expect(screen.getByText('rm -rf · outside workdir')).toBeInTheDocument();
    expect(screen.getByText('rm -rf /var/cache/outside')).toBeInTheDocument();
  });

  it('caps the inline card list at 3 items with a +N more indicator', () => {
    const ops = [1, 2, 3, 4].map((i) => ({
      id: `op-${i}`,
      tool: 'Bash',
      rule: 'sudo',
      label: 'sudo',
      summary: `sudo cmd-${i}`,
    }));
    render(<MissionCard card={baseCard({ auto_approve: true, privileged_ops: ops })} />);
    expect(screen.getByText(/4 privileged ops/)).toBeInTheDocument();
    expect(screen.getByText('+1 more')).toBeInTheDocument();
  });

  it('renders no privileged-ops badge when the list is empty', () => {
    const { container } = render(
      <MissionCard card={baseCard({ auto_approve: true, privileged_ops: [] })} />,
    );
    expect(container.querySelector('.mission-priv')).toBeNull();
  });

  it('distinguishes unverified_success, verified, and failed outcomes (#951)', () => {
    const { container: c1 } = render(
      <MissionCard card={baseCard({
        outcome: { ok: false, label: 'unverified_success', detail: 'unverified' },
      })} />,
    );
    expect(c1.querySelector('.mission-outcome-warn')?.textContent).toContain('○ unverified');

    const { container: c2 } = render(
      <MissionCard card={baseCard({
        outcome: { ok: true, label: 'autonomous_verified_success', detail: 'verified' },
      })} />,
    );
    expect(c2.querySelector('.mission-outcome-ok')?.textContent).toContain('✓ verified');

    const { container: c3 } = render(
      <MissionCard card={baseCard({
        outcome: { ok: false, label: 'failed', failure_class: 'tool', detail: 'failed · tool · exit 1' },
      })} />,
    );
    expect(c3.querySelector('.mission-outcome-bad')?.textContent).toContain('✕ failed · tool · exit 1');
  });

  it('shows overlap vs predicted merge-conflict badges on parallel isolated Builds (#945)', () => {
    const { container: c1 } = render(
      <MissionCard card={baseCard({
        overlaps: {
          peers: [{
            task_id: 't-b',
            title: 'Build B',
            branch: 'kc/b',
            status: 'running',
            files: ['charts/workspace/server.py'],
            conflicting_files: [],
            conflict: false,
            severity: 'overlap',
          }],
          has_conflict: false,
          conflict_count: 0,
          overlap_count: 1,
          merge_order: [],
          computed_at: 1000,
        },
      })} />,
    );
    expect(c1.querySelector('.mission-overlap-row-warn')?.textContent).toContain('also edited by Build B: server.py');
    expect(c1.querySelector('.mission-overlap-conflict')).toBeNull();

    const { container: c2 } = render(
      <MissionCard card={baseCard({
        overlaps: {
          peers: [{
            task_id: 't-c',
            title: 'Build C',
            branch: 'kc/c',
            status: 'running',
            files: ['charts/workspace/server.py'],
            conflicting_files: ['charts/workspace/server.py'],
            conflict: true,
            severity: 'conflict',
          }],
          has_conflict: true,
          conflict_count: 1,
          overlap_count: 1,
          merge_order: [],
          computed_at: 1000,
        },
      })} />,
    );
    expect(c2.querySelector('.mission-overlap-conflict')).not.toBeNull();
    expect(c2.querySelector('.mission-overlap-row-conflict')?.textContent).toContain('will conflict with Build C: server.py');
  });

  it('shows entropy audit badge for severity-2+ findings on Build cards (#953)', () => {
    const { container } = render(
      <MissionCard card={baseCard({
        entropy_audit: {
          max_severity: 3,
          scores: { test_weakening: 3, file_residue: 0, dependency_churn: 0, workflow: 0, docs_drift: 0, code_residue: 0 },
          findings: [{ category: 'test_weakening', severity: 3, path: 'tests/a_test.py', summary: 'Deleted test file: tests/a_test.py' }],
          test_weakening: true,
          unsafe: true,
          acknowledged: false,
        },
      })} />,
    );
    expect(container.querySelector('.mission-audit-danger')?.textContent).toContain('⚠ test weakening');
  });

  it('shows interventions count chip on Build cards when > 0 (#954)', () => {
    render(<MissionCard card={baseCard({ interventions_count: 2 })} />);
    expect(screen.getByText('2 interventions')).toBeInTheDocument();
  });
});

describe('MissionCard Continue (#957)', () => {
  const card = (over: Partial<Card>): Card => ({
    id: 'build:old-1', ref_id: 'old-1', kind: 'build', state: 'done',
    title: 'Login fix', headline: '', assistant: 'claude', model: '',
    workdir: '', repo: '', branch: '', created_at: 1, updated_at: 2,
    finished_at: 2, waiting_since: null, waiting_prompt: null,
    outcome: null, evidence: [], parent_id: null, children: [],
    ...over,
  });
  const realFetch = globalThis.fetch;
  beforeEach(() => {
    serverMode.value = { readOnly: false, authed: true, authMode: 'basic' };
    currentPath.value = '/mission';
  });
  afterEach(() => {
    globalThis.fetch = realFetch;
    toasts.value = [];
  });

  it('is offered only when the server says the Build can continue', () => {
    const { unmount } = render(<MissionCard card={card({})} />);
    expect(screen.queryByRole('button', { name: 'Continue' })).toBeNull();
    unmount();
    render(<MissionCard card={card({ can_continue: true })} />);
    expect(screen.getByRole('button', { name: 'Continue' })).toBeInTheDocument();
  });

  it('opens the new Build, or toasts the one-line reason', async () => {
    let reply = new Response(JSON.stringify({ task_id: 'new-1' }), {
      status: 201, headers: { 'Content-Type': 'application/json' } });
    globalThis.fetch = vi.fn(async () => reply) as unknown as typeof fetch;
    const { unmount } = render(<MissionCard card={card({ can_continue: true })} />);
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
    await waitFor(() => expect(currentPath.value).toBe('/tasks/new-1'));
    unmount();

    const text = "Its folder is gone, so it can't continue there.";
    reply = new Response(JSON.stringify({ error: text, code: 'folder_missing' }), {
      status: 422, headers: { 'Content-Type': 'application/json' } });
    currentPath.value = '/mission';
    render(<MissionCard card={card({ can_continue: true })} />);
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
    await waitFor(() => expect(toasts.value.map((t) => t.message)).toContain(text));
    expect(currentPath.value).toBe('/mission');
  });

  it('links a continuation back to the interrupted Build', () => {
    render(<MissionCard card={card({ id: 'build:new-1', ref_id: 'new-1', continued_from: 'old-1' })} />);
    fireEvent.click(screen.getByRole('button', { name: 'continues an interrupted build' }));
    expect(currentPath.value).toBe('/tasks/old-1');
  });
});
