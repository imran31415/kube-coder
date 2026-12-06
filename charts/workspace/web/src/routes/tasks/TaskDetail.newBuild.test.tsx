import { fireEvent, render, screen } from '@testing-library/preact';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { TaskDetail } from './TaskDetail';
import { selectedTask, selectedTaskLoading } from '../../store/tasks';
import { drawerOpen } from '../../store/ui';
import { serverMode } from '../../store/server-mode';
import type { TaskDetail as TaskDetailType } from '../../api/tasks';

// A finished Build's page used to offer no way to start another one: the only
// "New build" button lived in the list header, which is hidden while the list
// is collapsed. The Build bar now carries a labelled one.

const errored = {
  task_id: '1796576790-a346d95c',
  name: 'mighty-cipher-78',
  prompt: '',
  status: 'error',
  created_at: 1796576790,
  finished_at: 1796577106,
  workdir: '/home/dev',
  tmux_session: 'kube-coder-1796576790-a346d95c',
  error: 'the initial prompt was never delivered to the agent after 3 re-delivery attempt(s)',
} as unknown as TaskDetailType;

const realFetch = globalThis.fetch;

beforeEach(() => {
  globalThis.fetch = vi.fn(async () =>
    new Response(JSON.stringify({ subagents: [] }), {
      status: 200,
      headers: { 'Content-Type': 'application/json' },
    })) as typeof fetch;
  selectedTaskLoading.value = false;
  drawerOpen.value = null;
  // Writable workspace (the store defaults to read-only until /api/mode lands).
  serverMode.value = { readOnly: false, authed: true, authMode: 'basic' };
});

afterEach(() => {
  globalThis.fetch = realFetch;
  selectedTask.value = null;
  drawerOpen.value = null;
});

describe('TaskDetail "New build" button', () => {
  it('is a labelled accent button on a finished Build and opens the form', () => {
    selectedTask.value = errored;
    render(<TaskDetail />);
    const btn = screen.getByRole('button', { name: 'New build' });
    expect(btn.textContent).toContain('New build');
    expect(btn.className).toContain('btn-primary');
    fireEvent.click(btn);
    expect(drawerOpen.value).toBe('new-task');
  });

  it('shows why a finished Build errored', () => {
    selectedTask.value = errored;
    render(<TaskDetail />);
    expect(screen.getByText(/Reason: the initial prompt was never delivered/)).toBeTruthy();
  });

  it('is hidden on a read-only workspace', () => {
    serverMode.value = { readOnly: true, authed: true, authMode: 'none' };
    selectedTask.value = errored;
    render(<TaskDetail />);
    expect(screen.queryByRole('button', { name: 'New build' })).toBeNull();
  });
});
