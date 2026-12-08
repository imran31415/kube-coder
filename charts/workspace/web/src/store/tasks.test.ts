import { describe, expect, it, beforeEach, afterEach, vi } from 'vitest';
import {
  tasks,
  selectedTask,
  selectedTaskId,
  taskFilter,
  taskStatusFilter,
  filteredTasks,
  taskCounts,
  refreshTasks,
  selectTask,
  continueTask,
} from './tasks';
import { toasts } from './ui';
import type { TaskSummary } from '../api/tasks';

const realFetch = globalThis.fetch;
beforeEach(() => {
  tasks.value = [];
  selectedTaskId.value = null;
  selectedTask.value = null;
  taskFilter.value = '';
  // Most store-level tests exercise the text filter alone — default the
  // status filter to 'all' so killed/completed tasks aren't hidden.
  taskStatusFilter.value = 'all';
});
afterEach(() => {
  globalThis.fetch = realFetch;
});

const sample: TaskSummary[] = [
  {
    task_id: '1', name: 'alpha', prompt: 'Refactor auth module',
    status: 'running', created_at: 1700000000, finished_at: null, source: null,
    kind: 'claude', memory_injected: [], memory_injection_disabled: false,
  },
  {
    task_id: '2', name: null, prompt: 'Build the docs site',
    status: 'completed', created_at: 1699999999, finished_at: 1700000050, source: 'webhook',
    kind: 'claude', memory_injected: [], memory_injection_disabled: false,
  },
  {
    task_id: '3', name: null, prompt: 'Kill switch test',
    status: 'killed', created_at: 1699999000, finished_at: 1699999500, source: null,
    kind: 'claude', memory_injected: [], memory_injection_disabled: false,
  },
];

function mockTasks(list: TaskSummary[]) {
  globalThis.fetch = vi.fn(async () => ({
    ok: true,
    status: 200,
    headers: { get: () => 'application/json' },
    json: async () => ({ tasks: list }),
  })) as unknown as typeof fetch;
}

describe('tasks store', () => {
  it('refreshTasks() populates the list', async () => {
    mockTasks(sample);
    await refreshTasks();
    expect(tasks.value).toHaveLength(3);
    expect(tasks.value[0].name).toBe('alpha');
  });

  it('filteredTasks honors the filter signal', () => {
    tasks.value = sample;
    taskFilter.value = 'auth';
    expect(filteredTasks.value).toHaveLength(1);
    expect(filteredTasks.value[0].task_id).toBe('1');

    taskFilter.value = 'killed';
    expect(filteredTasks.value).toHaveLength(1);
    expect(filteredTasks.value[0].task_id).toBe('3');

    taskFilter.value = '';
    expect(filteredTasks.value).toHaveLength(3);
  });

  it('taskCounts buckets statuses', () => {
    tasks.value = sample;
    const c = taskCounts.value;
    expect(c.all).toBe(3);
    expect(c.running).toBe(1);
    expect(c.completed).toBe(1);
    expect(c.error).toBe(1); // killed counts as error
  });

  it('counts a restart-wiped task as a failure, never a completion', () => {
    // #792: `terminated` means the pod restart killed the task before it
    // finished. Bucketing it with `completed` is exactly the mistake that
    // made a mass wipe of 20 agents look like 20 clean finishes.
    tasks.value = [
      ...sample,
      {
        task_id: '4', name: null, prompt: 'Wiped mid-run',
        status: 'terminated', created_at: 1699998000, finished_at: 1699998600,
        source: null, kind: 'claude', memory_injected: [],
        memory_injection_disabled: false,
      },
    ];
    const c = taskCounts.value;
    expect(c.all).toBe(4);
    expect(c.completed).toBe(1);
    expect(c.error).toBe(2); // killed + terminated
    expect(c.running).toBe(1);
  });

  it('selectTask(null) clears the selected task', () => {
    selectedTaskId.value = '1';
    selectedTask.value = { ...sample[0] } as never;
    selectTask(null);
    expect(selectedTaskId.value).toBeNull();
    expect(selectedTask.value).toBeNull();
  });
});

describe('continueTask (#957)', () => {
  const reply = (body: unknown, status: number) => ({
    ok: status < 400, status, statusText: '',
    headers: { get: () => 'application/json' },
    json: async () => body,
  });
  afterEach(() => { toasts.value = []; });

  it('names the new Build, confirms it, and refreshes the list', async () => {
    const fetchMock = vi.fn(async (url: string) =>
      url.includes('/continue') ? reply({ task_id: 'new-1' }, 201) : reply({ tasks: [] }, 200));
    globalThis.fetch = fetchMock as unknown as typeof fetch;
    expect(await continueTask('old-1')).toEqual({ newId: 'new-1' });
    expect(toasts.value.map((t) => t.message)).toEqual(['Continuing in a new build']);
    await vi.waitFor(() => expect(fetchMock.mock.calls.some(([u]) => u.endsWith('/api/claude/tasks'))).toBe(true));
  });

  it('hands back the server sentence, or the existing continuation, never a toast', async () => {
    const text = 'No free worktree slots. Remove an old one, then try again.';
    globalThis.fetch = vi.fn(async () => reply({ error: text, code: 'worktree_cap' }, 429)) as unknown as typeof fetch;
    expect(await continueTask('old-1')).toEqual({ error: text });
    globalThis.fetch = vi.fn(async () => reply(
      { error: 'x', code: 'already_continued', task_id: 'new-9' }, 409)) as unknown as typeof fetch;
    expect(await continueTask('old-1')).toEqual({ existingId: 'new-9' });
    expect(toasts.value).toEqual([]);
  });
});
