import { render, screen, fireEvent, waitFor } from '@testing-library/preact';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { WorktreesSection } from './WorktreesSection';
import { ApiError } from '../../api/client';
import {
  cleanupWorktrees,
  listWorktrees,
  removeWorktree,
  suggestWorktreeCleanup,
  sweepWorktrees,
  type WorktreeList,
  type WorktreeRow,
} from '../../api/worktrees';
import { serverMode } from '../../store/server-mode';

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
    repo: 'app', slug: 't-1', path: '/home/dev/.worktrees/app/t-1', branch: 'kc/t-1',
    port: 3101, source_root: '/home/dev/app', task_id: 't1', owner_name: 'fix login',
    owner_status: 'completed', live: false, created_by: 'server', created_at: 1,
    stat: null, keep_reason: '', ...over,
  };
}

function list(rows: WorktreeRow[], over: Partial<WorktreeList> = {}): WorktreeList {
  return {
    worktrees: rows, count: rows.length, max: 20, root: '/home/dev/.worktrees',
    available: true,
    sweep: { running: true, last_run_at: null, removed: 0, kept: 0, error: '' },
    ...over,
  };
}

beforeEach(() => {
  serverMode.value = { readOnly: false, authed: true, authMode: 'basic', demoShowAll: false };
  listMock.mockReset();
  removeMock.mockReset();
  sweepMock.mockReset();
  suggestMock.mockReset();
  cleanupMock.mockReset();
});

describe('Settings → Worktrees leftovers (#853)', () => {
  const item = {
    repo: 'app', slug: 't-gone', path: '/home/dev/.worktrees/app/t-gone', has_git: true,
    modified_at: 1, live: false,
  };

  it('offers nothing when the server reports no leftovers', async () => {
    listMock.mockResolvedValue(list([row()]));
    render(<WorktreesSection />);
    await screen.findByText('kc/t-1');
    expect(screen.queryByText('Leftover folders')).not.toBeInTheDocument();
  });

  it('removes a leftover with force, after warning that it is still a checkout', async () => {
    listMock.mockResolvedValue(list([], { leftovers: [item] }));
    removeMock.mockResolvedValue({ removed: true, path: item.path } as never);
    render(<WorktreesSection />);
    await screen.findByText('Leftover folders');
    fireEvent.click(screen.getByRole('button', { name: /Remove/ }));
    expect(await screen.findByText(/anything uncommitted in it is lost/)).toBeInTheDocument();
    expect(removeMock).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Delete folder' }));
    await waitFor(() => expect(removeMock).toHaveBeenCalledWith('app', 't-gone', true));
  });

  it('will not offer to remove a leftover a live task is working in', async () => {
    listMock.mockResolvedValue(list([], { leftovers: [{ ...item, live: true }] }));
    render(<WorktreesSection />);
    await screen.findByText('in use');
    expect(screen.getByRole('button', { name: /Remove/ })).toBeDisabled();
  });
});

describe('Settings → Worktrees (#701)', () => {
  it('lists every worktree with its owner, state and why it was kept', async () => {
    listMock.mockResolvedValue(list([
      row({ keep_reason: 'unpushed', stat: { files_changed: 2, insertions: 3, deletions: 1, ahead: 1, dirty: 0, untracked: 0, branch: 'kc/t-1', at: 1 } }),
      row({ slug: 't-2', path: '/p/2', branch: 'kc/t-2', task_id: 't2', owner_name: 'deploy', live: true, owner_status: 'running' }),
      row({ slug: 'manual', path: '/p/3', branch: 'kc/manual', task_id: '', owner_name: '' }),
    ]));
    render(<WorktreesSection />);
    expect(await screen.findByText('kc/t-1')).toBeInTheDocument();
    expect(screen.getByText('3 / 20')).toBeInTheDocument();
    expect(screen.getByText('finished')).toBeInTheDocument();
    expect(screen.getByText('running')).toBeInTheDocument();
    expect(screen.getByText('made by hand')).toBeInTheDocument();
    expect(screen.getByText('2 files changed (+3 −1)')).toBeInTheDocument();
    expect(screen.getByText(/kept: has commits not on any remote/)).toBeInTheDocument();
    expect(screen.getByText('fix login').getAttribute('href')).toMatch(/\/tasks\/t1\/changes$/);
    // A running Build's worktree cannot be removed from here.
    const removes = screen.getAllByText('Remove').map((el) => el.closest('button')!);
    expect(removes[1]).toBeDisabled();
    expect(removes[0]).not.toBeDisabled();
  });

  it('removes one, escalating to force only after the server says it is dirty', async () => {
    listMock.mockResolvedValue(list([row()]));
    removeMock
      .mockRejectedValueOnce(new ApiError('dirty', 409, { code: 'dirty' }))
      .mockResolvedValueOnce({ removed: true, branch: 'kc/t-1', branch_kept: true });
    render(<WorktreesSection />);
    fireEvent.click(await screen.findByText('Remove'));
    fireEvent.click(await screen.findByText('Remove worktree'));
    await waitFor(() => expect(removeMock).toHaveBeenCalledWith('app', 't-1', false));
    fireEvent.click(await screen.findByText('Discard and remove'));
    await waitFor(() => expect(removeMock).toHaveBeenLastCalledWith('app', 't-1', true));
    await waitFor(() => expect(listMock).toHaveBeenCalledTimes(2));
  });

  it('runs the cleanup on demand', async () => {
    listMock.mockResolvedValue(list([row()]));
    sweepMock.mockResolvedValue({ removed: [], kept: [], at: 1, dry_run: false });
    render(<WorktreesSection />);
    fireEvent.click(await screen.findByText('Clean up now', { selector: 'button' }));
    await waitFor(() => expect(sweepMock).toHaveBeenCalledWith());
  });

  it('explains itself when the server has no worktree support', async () => {
    listMock.mockResolvedValue(list([], { available: false }));
    render(<WorktreesSection />);
    expect(await screen.findByText(/not available in this workspace/)).toBeInTheDocument();
    expect(screen.queryByText('Clean up now', { selector: 'button' })).not.toBeInTheDocument();
  });

  it('shows idle status, disk size, dirty file names, and requires approval for cleanup suggestions', async () => {
    listMock.mockResolvedValue(list([
      row({
        slug: 't-idle', branch: 'kc/t-idle', live: true, owner_status: 'waiting-for-input',
        idle_seconds: 3720, size_bytes: 5 * 1024 * 1024,
      }),
      row({
        slug: 't-dirty', path: '/p/dirty', branch: 'kc/t-dirty', live: false,
        keep_reason: 'dirty', dirty_files: ['app.py', 'README.md'], size_bytes: 2 * 1024 * 1024,
      }),
    ], { total_bytes: 7 * 1024 * 1024 }));
    suggestMock.mockResolvedValue({
      candidates: [{
        repo: 'app', slug: 't-idle', path: '/home/dev/.worktrees/app/t-idle',
        branch: 'kc/t-idle', task_id: 't1', owner_name: 'fix login',
        state: 'idle', action: 'stop_and_remove', requires_stop: true,
        leftover: false, idle_seconds: 3720, waiting_reason: 'idle',
        size_bytes: 5 * 1024 * 1024, pristine: false, pushed: true,
        merged: true, merge_method: 'cherry', merge_target: 'main',
        reasons: ['idle for 1h 2m', 'merged into main (cherry)'],
        what: 'Stop idle Build session t1 and delete worktree folder (branch kc/t-idle kept)',
      }],
      kept: [],
      reclaimable_bytes: 5 * 1024 * 1024,
      total_bytes: 7 * 1024 * 1024,
      at: 100,
    });
    cleanupMock.mockResolvedValue({
      removed: [{
        repo: 'app', slug: 't-idle', path: '/home/dev/.worktrees/app/t-idle',
        branch: 'kc/t-idle', task_id: 't1', action: 'stop_and_remove',
        size_bytes: 5 * 1024 * 1024,
      }],
      skipped: [],
      freed_bytes: 5 * 1024 * 1024,
    });

    render(<WorktreesSection />);
    expect(await screen.findByText('idle')).toBeInTheDocument();
    expect(screen.getByText('7.0 MB')).toBeInTheDocument();
    expect(screen.getByText(/idle 1h 2m/)).toBeInTheDocument();
    expect(screen.getByText(/has uncommitted changes \(app\.py, README\.md\)/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Suggest cleanup' }));
    expect(await screen.findByText(/merged into main \(cherry\)/)).toBeInTheDocument();
    expect(cleanupMock).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: /Clean up 1 selected/ }));
    expect(await screen.findByText('Clean up 1 worktree?')).toBeInTheDocument();
    expect(cleanupMock).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: 'Approve and clean up' }));
    await waitFor(() => expect(cleanupMock).toHaveBeenCalledWith([{ repo: 'app', slug: 't-idle' }], true));
  });
});
