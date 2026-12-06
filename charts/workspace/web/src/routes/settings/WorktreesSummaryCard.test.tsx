import { render, screen, fireEvent, waitFor } from '@testing-library/preact';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { WorktreesSummaryCard } from './WorktreesSummaryCard';
import {
  listWorktrees,
  sweepWorktrees,
  type WorktreeLeftover,
  type WorktreeList,
  type WorktreeRow,
} from '../../api/worktrees';
import { serverMode } from '../../store/server-mode';
import { currentPath } from '../../store/router';

vi.mock('../../api/worktrees', () => ({
  listWorktrees: vi.fn(),
  removeWorktree: vi.fn(),
  sweepWorktrees: vi.fn(),
  suggestWorktreeCleanup: vi.fn(),
  cleanupWorktrees: vi.fn(),
}));

const listMock = vi.mocked(listWorktrees);
const sweepMock = vi.mocked(sweepWorktrees);

const MB = 1024 ** 2;
const GB = 1024 ** 3;

function row(i: number, over: Partial<WorktreeRow> = {}): WorktreeRow {
  return {
    repo: 'app', slug: `t-${i}`, path: `/w/app/t-${i}`, branch: `kc/t-${i}`, port: 3100 + i,
    source_root: '/home/dev/app', task_id: `t${i}`, owner_name: `build ${i}`,
    owner_status: 'completed', live: false, created_by: 'server', created_at: 1,
    stat: null, keep_reason: '', size_bytes: 10 * MB, ...over,
  };
}

function list(rows: WorktreeRow[], over: Partial<WorktreeList> = {}): WorktreeList {
  return {
    worktrees: rows, count: rows.length, max: 20, root: '/w', available: true,
    disk: { total_bytes: 100 * GB, free_bytes: 60 * GB, used_bytes: 40 * GB },
    total_bytes: rows.reduce((a, r) => a + (r.size_bytes ?? 0), 0),
    sweep: { running: true, last_run_at: 1_700_000_000, removed: 0, kept: 0, error: '' },
    ...over,
  };
}

const leftover = (i: number): WorktreeLeftover => ({
  repo: 'app', slug: `gone-${i}`, path: `/w/app/gone-${i}`, has_git: false, modified_at: 1, live: false, size_bytes: MB,
});

const status = () => document.querySelector('.wtm-card-status')!;

beforeEach(() => {
  serverMode.value = { readOnly: false, authed: true, authMode: 'basic', demoShowAll: false };
  listMock.mockReset();
  sweepMock.mockReset();
  window.history.replaceState({}, '', '/settings/workspace');
  currentPath.value = '/settings/workspace';
});

describe('Worktrees summary card (#977)', () => {
  it('shows count/max, disk use, counts by state and an all-clear', async () => {
    listMock.mockResolvedValue(list([
      row(1, { live: true, owner_status: 'running' }),
      row(2, { live: true, owner_status: 'running' }),
      row(3, { live: true, owner_status: 'waiting-for-input' }),
      row(4),
      row(5, { task_id: '' }),
    ], { leftovers: [] }));
    render(<WorktreesSummaryCard />);
    expect(await screen.findByText('2 running · 1 idle · 1 finished · 1 made by hand')).toBeInTheDocument();
    expect(screen.getByText('5 / 20')).toBeInTheDocument();
    expect(screen.getByText('50 MB')).toHaveAttribute('title', '60 GB free on disk');
    expect(status()).toHaveTextContent('Nothing needs your attention.');
    expect(screen.getByText(/Last automatic cleanup/)).toBeInTheDocument();
  });

  it('keeps the same shape with 0 or 50 worktrees — it never lists them', async () => {
    const shape = () => Array.from(document.querySelector('.wtm-card')!.children)
      // Same elements in the same order; only the status line's tone may differ.
      .map((el) => `${el.tagName}.${el.className.replace(/ wtm-card-status-\w+/, '')}`);

    listMock.mockResolvedValueOnce(list([]));
    const empty = render(<WorktreesSummaryCard />);
    await screen.findByText('No worktrees yet.');
    const emptyShape = shape();
    empty.unmount();

    const many = Array.from({ length: 50 }, (_, i) => row(i));
    listMock.mockResolvedValueOnce(list(many, { max: 60, leftovers: [leftover(1), leftover(2)] }));
    render(<WorktreesSummaryCard />);
    await screen.findByText('50 finished · 2 leftovers');
    expect(shape()).toEqual(emptyShape);
    expect(document.querySelectorAll('.wtm-row, .settings-sub-row')).toHaveLength(0);
    expect(screen.queryByText('kc/t-1')).not.toBeInTheDocument();
  });

  it('warns at the cap, most urgent first, with the rest counted', async () => {
    const rows = Array.from({ length: 20 }, (_, i) => row(i, { size_bytes: 100 * MB }));
    listMock.mockResolvedValue(list(rows, { leftovers: [leftover(1)] }));
    render(<WorktreesSummaryCard />);
    await waitFor(() => expect(status()).toHaveTextContent(/At the worktree limit \(20 \/ 20\)/));
    expect(status()).toHaveClass('wtm-card-status-danger');
    // ~2 GB in finished worktrees is also worth saying — in the tooltip.
    expect(status()).toHaveTextContent('(+1 more)');
    expect(status().getAttribute('title')).toMatch(/~2\.0 GB sits in 21 worktrees nobody is using/);
  });

  it('warns near the cap, on low disk, and about leftovers — and not below the thresholds', async () => {
    listMock.mockResolvedValueOnce(list(Array.from({ length: 16 }, (_, i) => row(i, { live: true, owner_status: 'running' }))));
    const near = render(<WorktreesSummaryCard />);
    await waitFor(() => expect(status()).toHaveTextContent('Near the worktree limit (16 / 20).'));
    near.unmount();

    listMock.mockResolvedValueOnce(list(Array.from({ length: 15 }, (_, i) => row(i, { live: true, owner_status: 'running' }))));
    const under = render(<WorktreesSummaryCard />);
    await waitFor(() => expect(status()).toHaveTextContent('Nothing needs your attention.'));
    under.unmount();

    listMock.mockResolvedValueOnce(list([row(1)], { disk: { total_bytes: 100 * GB, free_bytes: 5 * GB, used_bytes: 95 * GB } }));
    const disk = render(<WorktreesSummaryCard />);
    await waitFor(() => expect(status()).toHaveTextContent('Low disk space: 5.0 GB free (5%).'));
    disk.unmount();

    listMock.mockResolvedValueOnce(list([], { leftovers: [leftover(1)] }));
    render(<WorktreesSummaryCard />);
    await waitFor(() => expect(status()).toHaveTextContent('1 leftover folder that automatic cleanup will not remove.'));
  });

  it('links to the Worktrees page and runs the safe sweep', async () => {
    listMock.mockResolvedValue(list([row(1)]));
    sweepMock.mockResolvedValue({ removed: [], kept: [], at: 1, dry_run: false });
    render(<WorktreesSummaryCard />);
    await screen.findByText('1 finished');
    fireEvent.click(screen.getByRole('button', { name: 'Clean up now' }));
    await waitFor(() => expect(sweepMock).toHaveBeenCalledWith());
    const manage = screen.getByRole('link', { name: /Manage worktrees/ });
    expect(manage.getAttribute('href')).toMatch(/\/settings\/workspace\/worktrees$/);
    fireEvent.click(manage);
    expect(currentPath.value).toBe('/settings/workspace/worktrees');
  });

  it('gives read-only viewers the summary and the link, but no Clean up now', async () => {
    serverMode.value = { readOnly: true, authed: true, authMode: 'basic', demoShowAll: false };
    listMock.mockResolvedValue(list([row(1)]));
    render(<WorktreesSummaryCard />);
    await screen.findByText('1 finished');
    expect(screen.getByRole('link', { name: /Manage worktrees/ })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Clean up now' })).not.toBeInTheDocument();
  });

  it('explains itself when the server has no worktree support or is unreachable', async () => {
    listMock.mockResolvedValueOnce(list([], { available: false }));
    const off = render(<WorktreesSummaryCard />);
    expect(await screen.findByText(/not available in this workspace/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Clean up now' })).not.toBeInTheDocument();
    off.unmount();

    listMock.mockRejectedValueOnce(new Error('down'));
    render(<WorktreesSummaryCard />);
    expect(await screen.findByText('Could not load worktrees.')).toBeInTheDocument();
  });
});
