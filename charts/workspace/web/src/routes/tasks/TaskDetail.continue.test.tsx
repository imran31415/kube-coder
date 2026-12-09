import { fireEvent, render, screen, waitFor } from '@testing-library/preact';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { TaskDetail } from './TaskDetail';
import { selectedTask, selectedTaskLoading } from '../../store/tasks';
import { currentPath } from '../../store/router';
import { serverMode } from '../../store/server-mode';
import type { TaskDetail as TaskDetailType } from '../../api/tasks';

// #957: a Build a pod restart stopped gets one Continue button, which starts
// a new Build in the same folder and opens it. A refusal is one short line
// under the button, and the button turns into "Try again".

const stopped = {
  task_id: 'old-1',
  name: 'Login fix',
  prompt: 'Fix the login bug',
  status: 'terminated',
  created_at: 1796576790,
  finished_at: 1796577106,
  workdir: '/home/dev/app',
  can_continue: true,
} as unknown as TaskDetailType;

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

const realFetch = globalThis.fetch;
let continueReply: () => Promise<Response>;
let fetchMock: ReturnType<typeof vi.fn>;

beforeEach(() => {
  continueReply = async () => json({ task_id: 'new-1', status: 'running' }, 201);
  fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.includes('/continue')) return continueReply();
    if (url.includes('subagents')) return json({ subagents: [] });
    return json({ tasks: [] });
  });
  globalThis.fetch = fetchMock as unknown as typeof fetch;
  selectedTaskLoading.value = false;
  currentPath.value = '/tasks/old-1';
  serverMode.value = { readOnly: false, authed: true, authMode: 'basic' };
});

afterEach(() => {
  globalThis.fetch = realFetch;
  selectedTask.value = null;
});

const continueCalls = () =>
  fetchMock.mock.calls.filter(([u]) => String(u).includes('/api/claude/tasks/old-1/continue'));

describe('TaskDetail Continue (#957)', () => {
  it('says what happened in plain words and opens the new Build', async () => {
    selectedTask.value = stopped;
    render(<TaskDetail />);
    expect(screen.getByText('Stopped by a restart')).toBeInTheDocument();
    expect(screen.getByText(/Its work so far is kept\./)).toBeInTheDocument();
    expect(screen.queryByText(/pod|tmux|wiped/i)).toBeNull();

    fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
    await waitFor(() => expect(currentPath.value).toBe('/tasks/new-1'));
    expect(continueCalls()).toHaveLength(1);
    expect(continueCalls()[0][1]).toMatchObject({ method: 'POST' });
  });

  it('is one click: busy while the new Build starts', async () => {
    let release: (r: Response) => void = () => {};
    continueReply = () => new Promise((r) => { release = r; });
    selectedTask.value = stopped;
    render(<TaskDetail />);
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
    const busy = await screen.findByRole('button', { name: 'Continuing…' });
    expect(busy).toBeDisabled();
    fireEvent.click(busy);
    release(json({ task_id: 'new-1' }, 201));
    await waitFor(() => expect(currentPath.value).toBe('/tasks/new-1'));
    expect(continueCalls()).toHaveLength(1);
  });

  it('shows a refusal as one short line and offers Try again', async () => {
    const text = 'Too many builds are running. Try again when one finishes.';
    continueReply = async () => json({ error: text, code: 'at_capacity' }, 429);
    selectedTask.value = stopped;
    render(<TaskDetail />);
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
    expect((await screen.findByRole('alert')).textContent).toBe(text);
    expect(screen.getByRole('button', { name: 'Try again' })).toBeEnabled();
    expect(currentPath.value).toBe('/tasks/old-1');
  });

  it('says so when the workspace cannot be reached', async () => {
    // ("Failed to fetch" is read app-wide as an expired sign-in instead.)
    continueReply = async () => { throw new TypeError('The network connection was lost.'); };
    selectedTask.value = stopped;
    render(<TaskDetail />);
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
    expect((await screen.findByRole('alert')).textContent)
      .toBe("Couldn't reach the workspace. Try again.");
  });

  it('opens the continuation when someone else already continued it', async () => {
    continueReply = async () => json(
      { error: 'This build was already continued.', code: 'already_continued', task_id: 'new-9' }, 409);
    selectedTask.value = stopped;
    render(<TaskDetail />);
    fireEvent.click(screen.getByRole('button', { name: 'Continue' }));
    await waitFor(() => expect(currentPath.value).toBe('/tasks/new-9'));
  });

  it('points a continued Build at its continuation, for viewers too', () => {
    serverMode.value = { readOnly: true, authed: true, authMode: 'none' };
    selectedTask.value = { ...stopped, can_continue: false, continued_by: 'new-1' };
    render(<TaskDetail />);
    expect(screen.getByText('This build was continued.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Continue' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Open new build' }));
    expect(currentPath.value).toBe('/tasks/new-1');
  });

  it('offers no Continue on a read-only workspace or when the server says no', () => {
    serverMode.value = { readOnly: true, authed: true, authMode: 'none' };
    selectedTask.value = stopped;
    const { unmount } = render(<TaskDetail />);
    expect(screen.queryByRole('button', { name: 'Continue' })).toBeNull();
    unmount();
    serverMode.value = { readOnly: false, authed: true, authMode: 'basic' };
    selectedTask.value = { ...stopped, can_continue: false };
    render(<TaskDetail />);
    expect(screen.queryByRole('button', { name: 'Continue' })).toBeNull();
  });

  it('links a continuation back to the Build it picks up', () => {
    selectedTask.value = {
      ...stopped, task_id: 'new-1', status: 'completed', can_continue: false,
      continued_from: 'old-1',
      prompt: '[This build continues "Login fix" ...]\n## Original task\nFix the login bug',
      original_prompt: 'Fix the login bug',
    } as unknown as TaskDetailType;
    render(<TaskDetail />);
    // People see the task they asked for, not the generated prompt.
    expect(screen.getByText('Fix the login bug')).toBeInTheDocument();
    expect(screen.queryByText(/This build continues/)).toBeNull();
    const link = screen.getByRole('link', { name: 'the interrupted build' });
    fireEvent.click(link);
    expect(currentPath.value).toBe('/tasks/old-1');
  });
});
