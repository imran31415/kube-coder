import { render, screen, waitFor, fireEvent } from '@testing-library/preact';
import { describe, expect, it, afterEach, vi } from 'vitest';
import { ActivityPanel } from './ActivityPanel';

const realFetch = globalThis.fetch;

afterEach(() => {
  globalThis.fetch = realFetch;
  vi.restoreAllMocks();
});

describe('ActivityPanel for Builds (#950)', () => {
  it('fetches and renders Build activity in the same shape as chat activity', async () => {
    globalThis.fetch = vi.fn(async (url: RequestInfo | URL) => {
      expect(String(url)).toContain('/api/claude/tasks/t1/activity');
      return {
        ok: true,
        status: 200,
        headers: { get: () => 'application/json' },
        json: async () => ({
          task_id: 't1',
          trace: {
            coverage: 'measured',
            tool_calls: 2,
            tool_errors: 1,
            interrupted: 0,
            edits: 1,
            runs: 1,
            last_edit_at: 100,
            last_run_at: 105,
          },
          auto_approve: false,
          privileged_ops: [],
          counts: {
            tool_calls: 2,
            tool_results: 2,
            tool_errors: 1,
            errors: 0,
            messages: 0,
            builds: 0,
            subagents: 0,
          },
          timeline: [
            {
              kind: 'tool',
              seq: 1,
              ts: 100,
              tool: 'Edit',
              label: 'Edit',
              category: 'tool',
              input: 'src/a.ts',
              tool_id: 'c1',
              status: 'ok',
              duration_ms: 45,
            },
            {
              kind: 'tool',
              seq: 2,
              ts: 105,
              tool: 'Bash',
              label: 'Bash',
              category: 'tool',
              input: 'npm test',
              tool_id: 'c2',
              status: 'error',
              result_text: 'Exit code 1',
              duration_ms: 3400,
            },
          ],
        }),
      };
    }) as unknown as typeof fetch;

    render(<ActivityPanel taskId="t1" running={false} />);
    fireEvent.click(screen.getByRole('button', { name: /Activity/ }));
    await waitFor(() => {
      expect(screen.getByText('npm test')).toBeInTheDocument();
    });
    expect(screen.getByText('src/a.ts')).toBeInTheDocument();
    expect(screen.getByText('45ms')).toBeInTheDocument();
    expect(screen.getByText('3.4s')).toBeInTheDocument();
    expect(screen.getByText('Exit code 1')).toBeInTheDocument();
    expect(screen.getByText('2 tools')).toBeInTheDocument();
    expect(screen.getByText('1 error')).toBeInTheDocument();
  });

  it('has no "Memories used" section (a Build shows it on its Info tab)', async () => {
    globalThis.fetch = vi.fn(async () => ({
      ok: true, status: 200, headers: { get: () => 'application/json' },
      json: async () => ({ timeline: [], counts: {} }),
    })) as unknown as typeof fetch;
    render(<ActivityPanel taskId="t1" running={false} />);
    fireEvent.click(screen.getByRole('button', { name: /Activity/ }));
    await screen.findByText('No tool activity yet.');
    expect(screen.queryByText('Memories used')).toBeNull();
    expect((globalThis.fetch as unknown as ReturnType<typeof vi.fn>).mock.calls
      .some(([u]) => String(u).includes('/memory'))).toBe(false);
  });

  it('reports unavailable coverage honestly for non-Claude Builds', async () => {
    globalThis.fetch = vi.fn(async () => ({
      ok: true,
      status: 200,
      headers: { get: () => 'application/json' },
      json: async () => ({
        task_id: 't-codex',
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
        auto_approve: false,
        privileged_ops: [],
        counts: {
          tool_calls: 0,
          tool_results: 0,
          tool_errors: 0,
          errors: 0,
          messages: 0,
          builds: 0,
          subagents: 0,
        },
        timeline: [],
      }),
    })) as unknown as typeof fetch;

    render(<ActivityPanel taskId="t-codex" running={false} />);
    fireEvent.click(screen.getByRole('button', { name: /Activity/ }));
    await waitFor(() => {
      expect(screen.getByText('Tool trace unavailable for this assistant.')).toBeInTheDocument();
    });
  });
});

describe('ActivityPanel for chats: Memories used (#955)', () => {
  const chatFetch = (memories: unknown[]) => vi.fn(async (url: RequestInfo | URL) => ({
    ok: true, status: 200, headers: { get: () => 'application/json' },
    json: async () => (String(url).includes('/api/hypervisor/threads/c-1/memory')
      ? { memories, total: memories.length }
      : { thread: {}, timeline: [], counts: {}, runner_log: '' }),
  })) as unknown as typeof fetch;

  it('lists what the chat was given or looked up, with links', async () => {
    globalThis.fetch = chatFetch([
      { namespace: 'project.kc', key: 'goal-1', via: 'inject', uses: { inject: 1 },
        last_at: 1, deleted: false },
    ]);
    render(<ActivityPanel threadId="c-1" running={false} />);
    fireEvent.click(screen.getByRole('button', { name: /Activity/ }));
    expect(await screen.findByText('Memories used')).toBeInTheDocument();
    expect(screen.getByText('Given at start')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'goal-1' }).getAttribute('href'))
      .toContain('/memory?namespace=project.kc&key=goal-1');
  });

  it('stays out of the way when the chat used none', async () => {
    globalThis.fetch = chatFetch([]);
    render(<ActivityPanel threadId="c-1" running={false} />);
    fireEvent.click(screen.getByRole('button', { name: /Activity/ }));
    await screen.findByText('No tool activity yet.');
    await waitFor(() => expect((globalThis.fetch as unknown as ReturnType<typeof vi.fn>)
      .mock.calls.some(([u]) => String(u).includes('/memory'))).toBe(true));
    expect(screen.queryByText('Memories used')).toBeNull();
  });
});
