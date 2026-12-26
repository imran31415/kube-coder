import { fireEvent, render, screen, waitFor } from '@testing-library/preact';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { TaskDetail } from './TaskDetail';
import { selectedTask, selectedTaskLoading } from '../../store/tasks';
import { currentPath } from '../../store/router';
import { serverMode } from '../../store/server-mode';
import { _resetProviderAuth } from '../../store/providerAuth';
import type { TaskDetail as TaskDetailType } from '../../api/tasks';

// #1142: a Build its provider refused shows the sign-in card at the top, and
// Retry sends "continue" to the same session once signed in.

const auth = {
  provider: 'claude', label: 'Claude', reason: 'expired', fixable_in: 'settings',
  connect: 'claude', key_var: 'ANTHROPIC_API_KEY', at: 100,
};
const waiting = {
  task_id: 'b-1', name: 'Login fix', prompt: 'Fix the login bug', status: 'waiting-for-input',
  created_at: 1, finished_at: null, workdir: '/home/dev/app', auth_required: auth,
} as unknown as TaskDetailType;

const json = (body: unknown) =>
  new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } });
const realFetch = globalThis.fetch;
let fetchMock: ReturnType<typeof vi.fn>;

beforeEach(() => {
  _resetProviderAuth();
  fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.includes('subagents')) return json({ subagents: [] });
    if (url.includes('/api/subscriptions')) return json({ subscriptions: { claude: { logged_in: false }, codex: { logged_in: false } }, claude_ready: false });
    if (url.includes('/api/claude/tasks/b-1/message')) return json({ ok: true });
    if (url.endsWith('/api/claude/tasks') && init?.method === 'POST') return json({ ...waiting, task_id: 'b-2' });
    if (url.includes('/api/claude/tasks/b-1') && init?.method === 'DELETE') return json({ ok: true });
    if (url.includes('/api/claude/tasks/b-1')) return json(waiting);
    return json({ tasks: [] });
  });
  globalThis.fetch = fetchMock as unknown as typeof fetch;
  selectedTaskLoading.value = false;
  currentPath.value = '/tasks/b-1';
  serverMode.value = { readOnly: false, authed: true, authMode: 'basic' };
});

afterEach(() => {
  globalThis.fetch = realFetch;
  selectedTask.value = null;
  _resetProviderAuth();
});

describe('TaskDetail sign-in card (#1142)', () => {
  it('shows the provider-specific card at the top of the Build', () => {
    selectedTask.value = waiting;
    render(<TaskDetail />);
    expect(screen.getByText('Claude needs you to sign in again (your subscription login expired).')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Sign in to Claude' })).toBeTruthy();
  });

  it('Retry continues the same session once signed in', async () => {
    selectedTask.value = waiting;
    render(<TaskDetail />);
    fireEvent.click(screen.getByRole('button', { name: "I've signed in" }));
    fireEvent.click(await screen.findByRole('button', { name: /Continue build/ }));
    await waitFor(() => {
      const sent = fetchMock.mock.calls.find(([u, init]) => String(u).includes('/api/claude/tasks/b-1/message') && init?.method === 'POST');
      expect(sent).toBeTruthy();
      expect(JSON.parse(String(sent![1].body)).prompt).toBe('continue');
    });
  });

  // Codex's first-run menu: "continue" + Enter picks "Sign in with ChatGPT"
  // and starts a browser login the pod cannot finish (seen with codex-cli
  // 0.179.0). On a sign-in screen the card offers a new Build instead.
  const codexMenu = {
    ...waiting,
    assistant: 'codex',
    workdir: '/home/dev/.worktrees/app/issue-7',
    worktree: { slug: 'issue-7', branch: 'kc/issue-7', path: '/home/dev/.worktrees/app/issue-7', source_workdir: '/home/dev/app' },
    auth_required: {
      provider: 'codex', label: 'Codex', reason: 'signed_out', fixable_in: 'terminal',
      command: 'codex login --device-auth', login_screen: true, at: 100,
    },
  } as unknown as TaskDetailType;

  const calls = (method: string, path: RegExp) =>
    fetchMock.mock.calls.filter(([u, init]) => path.test(String(u)) && (init?.method ?? 'GET') === method);

  it('never types continue into a sign-in menu; retries as a new Build instead', async () => {
    selectedTask.value = codexMenu;
    render(<TaskDetail />);
    fireEvent.click(screen.getByRole('button', { name: "I've signed in" }));
    expect(screen.queryByRole('button', { name: /Continue build/ })).toBeNull();
    fireEvent.click(await screen.findByRole('button', { name: /Retry as a new build/ }));
    await waitFor(() => expect(calls('POST', /\/api\/claude\/tasks$/)).toHaveLength(1));
    // The stuck one is ended first, so the new one can take its worktree.
    expect(calls('DELETE', /\/api\/claude\/tasks\/b-1$/)).toHaveLength(1);
    expect(calls('POST', /\/message$/)).toHaveLength(0);
    const body = JSON.parse(String(calls('POST', /\/api\/claude\/tasks$/)[0][1]!.body));
    // Same task, assistant and worktree (where the server's own continue
    // puts it: the source folder, isolated, by slug).
    expect(body).toEqual({ prompt: 'Fix the login bug', workdir: '/home/dev/app', assistant: 'codex', isolate: true, worktree_slug: 'issue-7' });
    await waitFor(() => expect(currentPath.value).toBe('/tasks/b-2'));
  });

  it('a Build that ended on the refusal retries as a new one', async () => {
    selectedTask.value = { ...waiting, status: 'error', can_continue: false } as unknown as TaskDetailType;
    render(<TaskDetail />);
    fireEvent.click(screen.getByRole('button', { name: "I've signed in" }));
    fireEvent.click(await screen.findByRole('button', { name: /Retry as a new build/ }));
    await waitFor(() => expect(calls('POST', /\/api\/claude\/tasks$/)).toHaveLength(1));
    expect(calls('DELETE', /\/api\/claude\/tasks\/b-1$/)).toHaveLength(0);
  });
});
