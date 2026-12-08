import { render, screen } from '@testing-library/preact';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { TaskDetail } from './TaskDetail';
import { selectedTask, selectedTaskLoading } from '../../store/tasks';
import { serverMode } from '../../store/server-mode';
import type { TaskDetail as TaskDetailType } from '../../api/tasks';

// #955: a Build's Info tab lists every memory it used during the run, not just
// the ones handed over at creation (which is empty by default).

const finished = {
  task_id: 'b-1', name: 'Fix login', prompt: 'fix it', status: 'completed',
  created_at: 1796576790, finished_at: 1796577106, workdir: '/home/dev',
  memory_injected: [],
} as unknown as TaskDetailType;

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

const realFetch = globalThis.fetch;
let memoryReply: () => Response;

beforeEach(() => {
  memoryReply = () => json({ memories: [
    { namespace: 'project.kc', key: 'auth_flow', via: 'recall', uses: { recall: 2 },
      last_at: 1, deleted: false },
    { namespace: 'project.kc', key: 'notes', via: 'write', uses: { write: 1 },
      last_at: 1, deleted: false },
  ], total: 2 });
  globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.includes('/api/claude/tasks/b-1/memory')) return memoryReply();
    return json({ subagents: [] });
  }) as unknown as typeof fetch;
  selectedTaskLoading.value = false;
  serverMode.value = { readOnly: false, authed: true, authMode: 'basic' };
});

afterEach(() => {
  globalThis.fetch = realFetch;
  selectedTask.value = null;
});

describe('TaskDetail Memories row', () => {
  it('lists what the Build looked up and saved during its run', async () => {
    selectedTask.value = finished;
    render(<TaskDetail />);
    expect(screen.getByText('Memories')).toBeInTheDocument();
    const link = await screen.findByRole('link', { name: 'auth_flow' });
    expect(link.getAttribute('href')).toContain('/memory?namespace=project.kc&key=auth_flow');
    expect(screen.getByText('Looked up')).toBeInTheDocument();
    expect(screen.getByText('Saved')).toBeInTheDocument();
    expect(screen.queryByText('Memory injected')).toBeNull();
  });

  it('says plainly when none were used', async () => {
    memoryReply = () => json({ memories: [], total: 0 });
    selectedTask.value = finished;
    render(<TaskDetail />);
    expect(await screen.findByText('None used')).toBeInTheDocument();
  });

  it('shows one line and Retry when the list cannot load', async () => {
    memoryReply = () => json({ error: "Couldn't load memories.", code: 'internal' }, 500);
    selectedTask.value = finished;
    render(<TaskDetail />);
    expect((await screen.findByRole('alert')).textContent).toContain("Couldn't load memories.");
    expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument();
  });

  it('is left out for a bare terminal, which has no agent', () => {
    selectedTask.value = { ...finished, kind: 'terminal' } as TaskDetailType;
    render(<TaskDetail />);
    expect(screen.queryByText('Memories')).toBeNull();
  });
});
