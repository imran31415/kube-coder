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
  fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.includes('subagents')) return json({ subagents: [] });
    if (url.includes('/api/subscriptions')) return json({ subscriptions: { claude: { logged_in: false }, codex: { logged_in: false } }, claude_ready: false });
    if (url.includes('/api/claude/tasks/b-1/message')) return json({ ok: true });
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
});
