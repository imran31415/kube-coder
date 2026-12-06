import { render, screen, fireEvent, waitFor, within } from '@testing-library/preact';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { WorktreesPage } from './WorktreesPage';
import { ApiError } from '../../api/client';
import {
  cleanupWorktrees,
  listWorktrees,
  removeWorktree,
  suggestWorktreeCleanup,
  sweepWorktrees,
  type CleanupCandidate,
  type WorktreeLeftover,
  type WorktreeList,
  type WorktreeRow,
} from '../../api/worktrees';
import { serverMode } from '../../store/server-mode';
import { currentPath } from '../../store/router';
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

const MB = 1024 * 1024;

function row(over: Partial<WorktreeRow> = {}): WorktreeRow {
  return {
    repo: 'app', slug: 't-1', path: '/home/dev/.worktrees/app/t-1', branch: 'kc/t-1',
    port: 3101, source_root: '/home/dev/app', task_id: 't1', owner_name: 'fix login',
    owner_status: 'completed', live: false, created_by: 'server', created_at: 1,
    stat: null, keep_reason: '', ...over,
  };
}

const leftover = (over: Partial<WorktreeLeftover> = {}): WorktreeLeftover => ({
  repo: 'app', slug: 't-gone', path: '/home/dev/.worktrees/app/t-gone', has_git: true,
  modified_at: 1, live: false, size_bytes: 3 * MB, ...over,
});

function list(rows: WorktreeRow[], over: Partial<WorktreeList> = {}): WorktreeList {
  return {
    worktrees: rows, count: rows.length, max: 20, root: '/home/dev/.worktrees',
    available: true,
    sweep: { running: true, last_run_at: null, removed: 0, kept: 0, error: '' },
    ...over,
  };
}

/** A workspace with one of everything. */
function mixed(): WorktreeList {
  return list([
    row({ slug: 'run', path: '/p/run', branch: 'kc/run', task_id: 'r', owner_name: 'deploy', live: true, owner_status: 'running', size_bytes: 50 * MB }),
    row({ slug: 'idle', path: '/p/idle', branch: 'kc/idle', task_id: 'i', live: true, owner_status: 'waiting-for-input', idle_seconds: 7200, size_bytes: 1 * MB }),
    row({ slug: 'small', path: '/p/small', branch: 'kc/small', size_bytes: 2 * MB, idle_seconds: 60 }),
    row({ slug: 'big', path: '/p/big', branch: 'kc/big', size_bytes: 9 * MB, keep_reason: 'dirty', dirty_files: ['a.py'] }),
    row({ slug: 'orph', path: '/p/orph', branch: 'kc/orph', task_id: 'gone', owner_status: '', size_bytes: 5 * MB }),
    row({ slug: 'hand', path: '/p/hand', branch: 'kc/hand', task_id: '', owner_name: '', size_bytes: 4 * MB }),
  ], { leftovers: [leftover()] });
}

function cand(slug: string, over: Partial<CleanupCandidate> = {}): CleanupCandidate {
  return {
    repo: 'app', slug, path: `/p/${slug}`, branch: `kc/${slug}`, task_id: '', owner_name: '',
    state: 'finished', action: 'remove_worktree', requires_stop: false, leftover: false,
    idle_seconds: null, waiting_reason: '', size_bytes: 2 * MB, pristine: true, pushed: true,
    merged: true, merge_method: 'ancestor', merge_target: 'main', reasons: ['merged into main'],
    what: `Delete worktree folder (branch kc/${slug} kept)`, ...over,
  };
}

/** Branch names of the visible rows, top to bottom. */
const rowNames = () => Array.from(document.querySelectorAll('.wtm-row-name')).map((el) => el.textContent);

beforeEach(() => {
  serverMode.value = { readOnly: false, authed: true, authMode: 'basic', demoShowAll: false };
  for (const m of [listMock, removeMock, sweepMock, suggestMock, cleanupMock]) m.mockReset();
});

describe('Worktrees page (#977)', () => {
  it('shows the actionable groups first and keeps running Builds collapsed', async () => {
    listMock.mockResolvedValue(mixed());
    render(<WorktreesPage />);
    await screen.findByText('kc/big');
    expect(screen.getByText('1 running · 1 idle · 2 finished · 1 no Build · 1 made by hand · 1 leftover')).toBeInTheDocument();
    const groups = Array.from(document.querySelectorAll('.wtm-group')).map((g) => g.getAttribute('data-group'));
    expect(groups).toEqual(['review', 'leftover', 'manual', 'running']);
    // Finished and no-Build, biggest first; running ones hidden until opened.
    expect(rowNames()).toEqual(['kc/big', 'kc/orph', 'kc/small', 't-gone', 'kc/hand']);
    fireEvent.click(screen.getByRole('button', { name: /Running and idle Builds/ }));
    expect(rowNames()).toContain('kc/run');
    expect(rowNames()).toContain('kc/idle');
  });

  it('filters by state with a count on each chip', async () => {
    listMock.mockResolvedValue(mixed());
    render(<WorktreesPage />);
    await screen.findByText('kc/big');
    fireEvent.click(screen.getByRole('button', { name: 'Leftovers 1' }));
    expect(rowNames()).toEqual(['t-gone']);
    expect(screen.queryByText(/no worktree record/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Running 1' }));
    expect(rowNames()).toEqual(['kc/run']);
    fireEvent.click(screen.getByRole('button', { name: 'Finished 2' }));
    expect(rowNames()).toEqual(['kc/big', 'kc/small']);
    expect(screen.getByRole('button', { name: 'Finished 2' })).toHaveAttribute('aria-pressed', 'true');
  });

  it('sorts by size, idle time and name', async () => {
    listMock.mockResolvedValue(mixed());
    render(<WorktreesPage />);
    await screen.findByText('kc/big');
    fireEvent.click(screen.getByRole('button', { name: /^All/ }));
    fireEvent.click(screen.getByRole('button', { name: /Running and idle Builds/ }));
    const sort = screen.getByRole('combobox', { name: 'Sort worktrees' });

    fireEvent.change(sort, { target: { value: 'name' } });
    expect(rowNames()).toEqual(['kc/big', 'kc/orph', 'kc/small', 't-gone', 'kc/hand', 'kc/idle', 'kc/run']);

    fireEvent.click(screen.getByRole('button', { name: /^Idle 1/ }));
    expect(rowNames()).toEqual(['kc/idle']);
    fireEvent.click(screen.getByRole('button', { name: /^Finished/ }));
    fireEvent.change(sort, { target: { value: 'idle' } });
    // Only kc/small reports an idle time; the unknown one sorts last.
    expect(rowNames()).toEqual(['kc/small', 'kc/big']);
    fireEvent.change(sort, { target: { value: 'size' } });
    expect(rowNames()).toEqual(['kc/big', 'kc/small']);
  });

  it('expands a row to show its path, port, keep reason and dirty files', async () => {
    listMock.mockResolvedValue(mixed());
    render(<WorktreesPage />);
    await screen.findByText('kc/big');
    expect(screen.queryByText('/p/big')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Show details for kc/big' }));
    expect(screen.getByText('/p/big')).toBeInTheDocument();
    expect(screen.getByText('has uncommitted changes')).toBeInTheDocument();
    expect(screen.getByText('a.py')).toBeInTheDocument();
    expect(screen.getByText('3101', { selector: 'dd' })).toBeInTheDocument();
  });

  it('removes a worktree, escalating to force only after the server says it is dirty', async () => {
    listMock.mockResolvedValue(list([row()]));
    removeMock
      .mockRejectedValueOnce(new ApiError('dirty', 409, { code: 'dirty' }))
      .mockResolvedValueOnce({ removed: true, branch: 'kc/t-1', branch_kept: true });
    render(<WorktreesPage />);
    fireEvent.click(await screen.findByRole('button', { name: 'Remove kc/t-1' }));
    fireEvent.click(await screen.findByText('Remove worktree'));
    await waitFor(() => expect(removeMock).toHaveBeenCalledWith('app', 't-1', false));
    fireEvent.click(await screen.findByText('Discard and remove'));
    await waitFor(() => expect(removeMock).toHaveBeenLastCalledWith('app', 't-1', true));
    await waitFor(() => expect(listMock).toHaveBeenCalledTimes(2));
  });

  it('links each worktree to its Build and will not remove a running one', async () => {
    listMock.mockResolvedValue(mixed());
    render(<WorktreesPage />);
    await screen.findByText('kc/big');
    fireEvent.click(screen.getByRole('button', { name: /Running and idle Builds/ }));
    expect(screen.getByText('deploy').getAttribute('href')).toMatch(/\/tasks\/r\/changes$/);
    expect(screen.getByRole('button', { name: 'Remove kc/run' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Remove kc/big' })).not.toBeDisabled();
  });

  it('will not offer to remove a leftover a live task is working in', async () => {
    listMock.mockResolvedValue(list([], { leftovers: [leftover({ live: true })] }));
    render(<WorktreesPage />);
    await screen.findByText('in use');
    expect(screen.getByRole('button', { name: 'Remove t-gone' })).toBeDisabled();
  });

  it('explains itself when the server has no worktree support', async () => {
    listMock.mockResolvedValue(list([], { available: false }));
    render(<WorktreesPage />);
    expect(await screen.findByText(/not available in this workspace/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Clean up now' })).not.toBeInTheDocument();
    expect(screen.queryByRole('toolbar')).not.toBeInTheDocument();
  });

  it('removes a leftover with force after warning it is still a checkout', async () => {
    listMock.mockResolvedValue(list([], { leftovers: [leftover()] }));
    removeMock.mockResolvedValue({ removed: true } as never);
    render(<WorktreesPage />);
    fireEvent.click(await screen.findByRole('button', { name: 'Remove t-gone' }));
    expect(await screen.findByText(/anything uncommitted in it is lost/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Delete folder' }));
    await waitFor(() => expect(removeMock).toHaveBeenCalledWith('app', 't-gone', true));
  });

  it('reviews suggestions in a drawer and cleans up only after approval', async () => {
    listMock.mockResolvedValue(mixed());
    suggestMock.mockResolvedValue({
      candidates: [cand('small'), cand('orph', { size_bytes: 5 * MB })],
      kept: [], reclaimable_bytes: 7 * MB, total_bytes: 70 * MB, at: 1,
    });
    cleanupMock.mockResolvedValue({ removed: [], skipped: [], freed_bytes: 0 });
    render(<WorktreesPage />);
    await screen.findByText('kc/big');

    fireEvent.click(screen.getByRole('button', { name: 'Suggest cleanup' }));
    const drawer = await screen.findByRole('dialog', { name: 'Cleanup suggestions' });
    await within(drawer).findByText(/2 candidates \(7\.0 MB reclaimable\)/);
    fireEvent.click(within(drawer).getAllByRole('checkbox')[1]);
    fireEvent.click(within(drawer).getByRole('button', { name: 'Clean up 1 selected (2.0 MB)' }));
    expect(await screen.findByText('Clean up 1 worktree?')).toBeInTheDocument();
    expect(cleanupMock).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: 'Approve and clean up' }));
    await waitFor(() => expect(cleanupMock).toHaveBeenCalledWith([{ repo: 'app', slug: 'small' }], true));
    // The drawer closes on its own once the approved cleanup has run.
    await waitFor(() => expect(drawer).toHaveAttribute('aria-hidden', 'true'));
  });

  it('bulk-removes selected rows through the approved cleanup, reporting what it skipped', async () => {
    listMock.mockResolvedValue(mixed());
    cleanupMock.mockResolvedValue({
      removed: [{ repo: 'app', slug: 'small', path: '/p/small', branch: 'kc/small', task_id: 't1', action: 'remove_worktree', size_bytes: 2 * MB }],
      skipped: [{ repo: 'app', slug: 'big', reason: 'not_eligible' }],
      freed_bytes: 2 * MB,
    });
    render(<WorktreesPage />);
    await screen.findByText('kc/big');
    // Running rows can never be picked.
    fireEvent.click(screen.getByRole('button', { name: /Running and idle Builds/ }));
    expect(screen.queryByRole('checkbox', { name: 'Select kc/run' })).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Remove selected' })).toBeDisabled();

    fireEvent.click(screen.getByRole('checkbox', { name: 'Select kc/big' }));
    fireEvent.click(screen.getByRole('checkbox', { name: 'Select kc/small' }));
    expect(screen.getByText('2 selected (11 MB)')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Remove selected' }));
    expect(await screen.findByText('Remove 2 items (11 MB)?')).toBeInTheDocument();
    expect(cleanupMock).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: 'Approve and remove' }));
    await waitFor(() => expect(cleanupMock).toHaveBeenCalledWith(
      [{ repo: 'app', slug: 'big' }, { repo: 'app', slug: 'small' }], true,
    ));
    await waitFor(() => expect(toasts.value.at(-1)).toMatchObject({
      kind: 'warn',
      message: expect.stringMatching(/^Removed 1 item \(2\.0 MB freed\)\. Skipped 1 item: kc\/big \(cleanup cannot confirm it is safe/),
    }));
  });

  it('selects every removable row in view, and only those', async () => {
    listMock.mockResolvedValue(mixed());
    render(<WorktreesPage />);
    await screen.findByText('kc/big');
    fireEvent.click(screen.getByRole('button', { name: 'Finished 2' }));
    fireEvent.click(screen.getByRole('checkbox', { name: 'Select all 2 that can be removed' }));
    expect(screen.getByText('2 selected (11 MB)')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /^Leftovers/ }));
    // The finished picks are off screen now, so they are not counted.
    expect(screen.getByText('Select all 1 that can be removed')).toBeInTheDocument();
  });

  it('runs the safe sweep from the toolbar', async () => {
    listMock.mockResolvedValue(list([row()]));
    sweepMock.mockResolvedValue({ removed: [], kept: [], at: 1, dry_run: false });
    render(<WorktreesPage />);
    fireEvent.click(await screen.findByRole('button', { name: 'Clean up now' }));
    await waitFor(() => expect(sweepMock).toHaveBeenCalledWith());
  });

  it('shows read-only viewers the whole list but no destructive controls', async () => {
    serverMode.value = { readOnly: true, authed: true, authMode: 'basic', demoShowAll: false };
    listMock.mockResolvedValue(mixed());
    render(<WorktreesPage />);
    await screen.findByText('kc/big');
    expect(rowNames()).toContain('t-gone');
    expect(screen.queryByRole('button', { name: /^Remove/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Suggest cleanup' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Clean up now' })).not.toBeInTheDocument();
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Remove selected' })).not.toBeInTheDocument();
  });

  it('links back to Settings → Workspace', async () => {
    listMock.mockResolvedValue(list([]));
    render(<WorktreesPage />);
    expect(await screen.findByText('No worktrees yet.', { selector: '.wtm-empty' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('link', { name: /Workspace settings/ }));
    expect(currentPath.value).toBe('/settings/workspace');
  });
});
