import { act, renderHook, waitFor } from '@testing-library/preact';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { useWorktrees } from './useWorktrees';
import { ApiError } from '../../api/client';
import {
  cleanupWorktrees,
  listWorktrees,
  removeWorktree,
  suggestWorktreeCleanup,
  sweepWorktrees,
  type CleanupCandidate,
  type WorktreeList,
  type WorktreeRow,
} from '../../api/worktrees';
import { toasts } from '../../store/ui';

vi.mock('../../api/worktrees', () => ({
  listWorktrees: vi.fn(),
  removeWorktree: vi.fn(),
  sweepWorktrees: vi.fn(),
  suggestWorktreeCleanup: vi.fn(),
  cleanupWorktrees: vi.fn(),
}));

const listMock = vi.mocked(listWorktrees);
const removeMock = vi.mocked(removeWorktree);
const sweepMock = vi.mocked(sweepWorktrees);
const suggestMock = vi.mocked(suggestWorktreeCleanup);
const cleanupMock = vi.mocked(cleanupWorktrees);

function row(over: Partial<WorktreeRow> = {}): WorktreeRow {
  return {
    repo: 'app', slug: 't-1', path: '/w/app/t-1', branch: 'kc/t-1', port: 3101,
    source_root: '/home/dev/app', task_id: 't1', owner_name: 'fix login',
    owner_status: 'completed', live: false, created_by: 'server', created_at: 1,
    stat: null, keep_reason: '', ...over,
  };
}

function list(rows: WorktreeRow[], over: Partial<WorktreeList> = {}): WorktreeList {
  return {
    worktrees: rows, count: rows.length, max: 20, root: '/w', available: true,
    sweep: { running: true, last_run_at: null, removed: 0, kept: 0, error: '' }, ...over,
  };
}

function cand(slug: string, size: number | null): CleanupCandidate {
  return {
    repo: 'app', slug, path: `/w/app/${slug}`, branch: `kc/${slug}`, task_id: '', owner_name: '',
    state: 'finished', action: 'remove_worktree', requires_stop: false, leftover: false,
    idle_seconds: null, waiting_reason: '', size_bytes: size, pristine: true, pushed: true,
    merged: false, merge_method: '', merge_target: '', reasons: ['pristine'], what: 'delete',
  };
}

const lastToast = () => toasts.value[toasts.value.length - 1];

beforeEach(() => {
  for (const m of [listMock, removeMock, sweepMock, suggestMock, cleanupMock]) m.mockReset();
  toasts.value = [];
});

describe('useWorktrees (#977)', () => {
  it('loads the list on mount and marks itself loaded even when the server fails', async () => {
    listMock.mockResolvedValueOnce(list([row()]));
    const ok = renderHook(() => useWorktrees());
    await waitFor(() => expect(ok.result.current.data?.count).toBe(1));
    expect(ok.result.current.loaded).toBe(true);

    listMock.mockRejectedValueOnce(new Error('down'));
    const bad = renderHook(() => useWorktrees());
    await waitFor(() => expect(bad.result.current.loaded).toBe(true));
    expect(bad.result.current.data).toBeNull();
  });

  it('escalates a dirty removal to a force confirm instead of failing', async () => {
    listMock.mockResolvedValue(list([row()]));
    removeMock.mockRejectedValueOnce(new ApiError('dirty', 409, { code: 'dirty' }));
    const { result } = renderHook(() => useWorktrees());
    await waitFor(() => expect(result.current.loaded).toBe(true));

    act(() => result.current.askRemove(row()));
    expect(result.current.removeTarget).toEqual({ row: row(), force: false });
    await act(() => result.current.remove(row(), false));
    expect(result.current.removeTarget).toEqual({ row: row(), force: true });
    expect(toasts.value).toHaveLength(0);
  });

  it('toasts any other removal error and clears the target', async () => {
    listMock.mockResolvedValue(list([row()]));
    removeMock.mockRejectedValueOnce(new ApiError('owned by a running task', 409, { code: 'live' }));
    const { result } = renderHook(() => useWorktrees());
    await waitFor(() => expect(result.current.loaded).toBe(true));
    await act(() => result.current.remove(row(), false));
    expect(result.current.removeTarget).toBeNull();
    expect(lastToast()).toMatchObject({ kind: 'danger', message: 'owned by a running task' });
  });

  it('preselects every suggestion, sums the chosen size, and cleans up only what stays ticked', async () => {
    listMock.mockResolvedValue(list([]));
    suggestMock.mockResolvedValue({
      candidates: [cand('a', 1024 * 1024), cand('b', 2 * 1024 * 1024), cand('c', null)],
      kept: [], reclaimable_bytes: 3 * 1024 * 1024, total_bytes: 0, at: 1,
    });
    cleanupMock.mockResolvedValue({ removed: [], skipped: [], freed_bytes: 0 });
    const { result } = renderHook(() => useWorktrees());
    await waitFor(() => expect(result.current.loaded).toBe(true));

    await act(async () => { await result.current.loadSuggestions(); });
    expect(result.current.chosenCandidates.map((c) => c.slug)).toEqual(['a', 'b', 'c']);
    expect(result.current.chosenBytes).toBe(3 * 1024 * 1024);

    act(() => result.current.toggleCandidate(cand('b', 0)));
    expect(result.current.chosenBytes).toBe(1024 * 1024);

    await act(() => result.current.executeCleanup());
    expect(cleanupMock).toHaveBeenCalledWith([{ repo: 'app', slug: 'a' }, { repo: 'app', slug: 'c' }], true);
    expect(result.current.suggestions).toBeNull();
    expect(listMock).toHaveBeenCalledTimes(2);
  });

  it('bulk removal confirms first, then reports a total failure as danger', async () => {
    listMock.mockResolvedValue(list([row()]));
    cleanupMock.mockResolvedValue({ removed: [], skipped: [{ repo: 'app', slug: 't-1', reason: 'not_eligible' }], freed_bytes: 0 });
    const { result } = renderHook(() => useWorktrees());
    await waitFor(() => expect(result.current.loaded).toBe(true));
    const target = { repo: 'app', slug: 't-1', name: 'kc/t-1', size_bytes: null };

    act(() => result.current.askRemoveMany([]));
    expect(result.current.bulkTargets).toBeNull();
    act(() => result.current.askRemoveMany([target]));
    expect(result.current.bulkTargets).toEqual([target]);
    expect(cleanupMock).not.toHaveBeenCalled();

    let ok = true;
    await act(async () => { ok = await result.current.removeMany([target]); });
    expect(ok).toBe(false);
    expect(cleanupMock).toHaveBeenCalledWith([{ repo: 'app', slug: 't-1' }], true);
    expect(result.current.bulkTargets).toBeNull();
    expect(lastToast()).toMatchObject({ kind: 'danger', message: expect.stringMatching(/^Skipped 1 item: kc\/t-1/) });
  });

  it('says so when the sweep finds nothing to take', async () => {
    listMock.mockResolvedValue(list([]));
    sweepMock.mockResolvedValue({ removed: [], kept: [], at: 1, dry_run: false });
    const { result } = renderHook(() => useWorktrees());
    await waitFor(() => expect(result.current.loaded).toBe(true));
    await act(() => result.current.sweep());
    expect(lastToast()).toMatchObject({ kind: 'info', message: expect.stringMatching(/Nothing to clean up/) });
    expect(result.current.busy).toBeNull();
  });
});
