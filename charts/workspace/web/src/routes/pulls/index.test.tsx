import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/preact';
import { PullsRoute } from './index';
import { getPull, getPulls } from '../../api/pulls';
import { ApiError } from '../../api/client';
import { pullList, pullListError, pullScope } from '../../store/pulls';
import { currentPath } from '../../store/router';
import { mkListed, mkPull, mkPullList } from '../../test/pulls';

vi.mock('../../api/pulls', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/pulls')>()),
  getPull: vi.fn(),
  getPulls: vi.fn(),
}));

const failing = mkListed({
  number: 7,
  title: 'Fix the login page',
  label: 'checks_failing',
  label_text: 'Checks failing',
  summary: '4 passed, 1 failed',
  origin: { kind: 'build', repo: 'acme/app', number: 7, task_id: 't1', title: 'Fix login' },
});
const ready = mkListed({ number: 9, title: 'Add dark mode', summary: '5 passed' });

function failure(code: string, message: string, action: string) {
  return new ApiError(message, 502, { error: message, code, action });
}

function show(path = '/pulls') {
  currentPath.value = path;
  return render(<PullsRoute />);
}

beforeEach(() => {
  vi.mocked(getPull).mockReset();
  vi.mocked(getPulls).mockReset();
  pullScope.value = 'ours';
  pullList.value = null;
  pullListError.value = null;
});
afterEach(() => {
  cleanup();
});

describe('Pull requests list', () => {
  it('groups the pull requests the way the server sent them', async () => {
    vi.mocked(getPulls).mockResolvedValue(mkPullList({ needs_you: [failing], ready: [ready] }));
    show();

    const needs = within(await screen.findByRole('region', { name: /Needs you/ }));
    expect(needs.getByText('Fix the login page')).toBeInTheDocument();
    expect(needs.getByText('Checks failing')).toBeInTheDocument();
    // One repository: the row gives the number, not the repository again.
    expect(needs.getByText('#7 · 4 passed, 1 failed')).toBeInTheDocument();
    expect(within(screen.getByRole('region', { name: /Ready/ })).getByText('Add dark mode')).toBeInTheDocument();
    expect(getPulls).toHaveBeenCalledWith('ours', false);
  });

  it('shows a placeholder while the first read is in flight', () => {
    vi.mocked(getPulls).mockReturnValue(new Promise(() => {}));
    show();
    expect(screen.getByRole('status', { name: 'Loading pull requests' })).toBeInTheDocument();
  });

  it('names the repository on each row when there is more than one', async () => {
    vi.mocked(getPulls).mockResolvedValue(
      mkPullList({ ready: [ready, mkListed({ repo: 'acme/site', number: 3, summary: '' })] }),
    );
    show();
    expect(await screen.findByText('acme/app #9 · 5 passed')).toBeInTheDocument();
    expect(screen.getByText('acme/site #3')).toBeInTheDocument();
  });

  it('links each row to that pull request inside KubeCoder', async () => {
    vi.mocked(getPulls).mockResolvedValue(mkPullList({ needs_you: [failing] }));
    show();
    const row = await screen.findByRole('link', { name: /Fix the login page/ });
    expect(row).toHaveAttribute('href', expect.stringMatching(/\/pulls\/acme\/app\/7$/));
  });

  it('says so plainly when nothing is open', async () => {
    vi.mocked(getPulls).mockResolvedValue(mkPullList());
    show();
    expect(await screen.findByText('No open pull requests')).toBeInTheDocument();
    expect(screen.getByText(/opened from a Build or the Factory/)).toBeInTheDocument();
  });

  it('switches to every open pull request and marks the ones opened here', async () => {
    vi.mocked(getPulls).mockImplementation(async (scope) =>
      scope === 'all'
        ? mkPullList({ needs_you: [failing], ready: [ready] }, { scope: 'all', more: 12 })
        : mkPullList({ needs_you: [failing] }),
    );
    show();
    await screen.findByText('Fix the login page');
    expect(screen.getByRole('button', { name: 'Opened here' })).toHaveAttribute('aria-pressed', 'true');

    fireEvent.click(screen.getByRole('button', { name: 'All open' }));
    expect(await screen.findByText('Add dark mode')).toBeInTheDocument();
    expect(getPulls).toHaveBeenLastCalledWith('all', false);
    expect(screen.getByText('#7 · 4 passed, 1 failed · Build')).toBeInTheDocument();
    expect(screen.getByText('12 more are open on GitHub.')).toBeInTheDocument();
  });

  it('folds a long group and opens it on request', async () => {
    const many = Array.from({ length: 11 }, (_, i) =>
      mkListed({ number: 100 + i, title: `Change ${i}` }),
    );
    vi.mocked(getPulls).mockResolvedValue(mkPullList({ ready: many }));
    show();
    await screen.findByText('Change 0');
    expect(screen.queryByText('Change 10')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Show 3 more' }));
    expect(screen.getByText('Change 10')).toBeInTheDocument();
  });

  it('gives one line and Retry when the list cannot be loaded', async () => {
    vi.mocked(getPulls).mockRejectedValueOnce(new Error('network'));
    show();
    expect(await screen.findByText('Could not load pull requests.')).toBeInTheDocument();

    vi.mocked(getPulls).mockResolvedValue(mkPullList({ ready: [ready] }));
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByText('Add dark mode')).toBeInTheDocument();
    expect(getPulls).toHaveBeenLastCalledWith('ours', true);
    expect(screen.queryByText('Could not load pull requests.')).not.toBeInTheDocument();
  });

  it('offers to connect GitHub when there is no login', async () => {
    vi.mocked(getPulls).mockRejectedValue(
      failure('auth_required', 'GitHub is not connected.', 'connect'),
    );
    show();
    expect(await screen.findByText('GitHub is not connected.')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Connect GitHub' })).toHaveAttribute(
      'href',
      expect.stringContaining('/settings/account#github'),
    );
  });

  it('keeps old rows on screen and says they are old', async () => {
    vi.mocked(getPulls).mockResolvedValue(
      mkPullList(
        { ready: [ready] },
        {
          stale: true,
          error: { code: 'github_unavailable', message: 'Could not reach GitHub.', action: 'retry' },
        },
      ),
    );
    show();
    expect(await screen.findByText('Add dark mode')).toBeInTheDocument();
    expect(screen.getByText('Not updated. Could not reach GitHub.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument();
  });

  it('says some are missing when one repository could not be read', async () => {
    vi.mocked(getPulls).mockResolvedValue(
      mkPullList(
        { ready: [ready] },
        { error: { code: 'github_unavailable', message: 'Could not reach GitHub.', action: 'retry' } },
      ),
    );
    show();
    expect(await screen.findByText('Some are missing. Could not reach GitHub.')).toBeInTheDocument();
  });

  it('shows the reason instead of "nothing open" when every repository failed', async () => {
    vi.mocked(getPulls).mockResolvedValue(
      mkPullList({}, { error: { code: 'rate_limited', message: 'GitHub is busy. Trying again soon.', action: '' } }),
    );
    show();
    expect(await screen.findByText('GitHub is busy. Trying again soon.')).toBeInTheDocument();
    expect(screen.queryByText('No open pull requests')).not.toBeInTheDocument();
  });
});

describe('One pull request', () => {
  it('shows its title, its checks already open, and the way back to its Build', async () => {
    pullList.value = mkPullList({ needs_you: [failing] });
    vi.mocked(getPulls).mockResolvedValue(pullList.value);
    vi.mocked(getPull).mockResolvedValue(
      mkPull({ number: 7, title: 'Fix the login page', label: 'checks_failing', label_text: 'Checks failing' }),
    );
    show('/pulls/acme/app/7');

    expect(await screen.findByText('Checks failing')).toBeInTheDocument();
    expect(screen.getByText('Fix the login page')).toBeInTheDocument();
    expect(screen.getByText('lint')).toBeInTheDocument();
    expect(getPull).toHaveBeenCalledWith('acme/app', 7, false);
    expect(screen.getByRole('link', { name: 'Fix login' })).toHaveAttribute(
      'href',
      expect.stringMatching(/\/tasks\/t1$/),
    );
    expect(screen.getByRole('link', { name: 'Pull requests' })).toHaveAttribute(
      'href',
      expect.stringMatching(/\/pulls$/),
    );
  });

  it('opens from a link alone, without the list', async () => {
    vi.mocked(getPull).mockResolvedValue(mkPull({ title: 'Fix auth timeout' }));
    show('/pulls/acme/app/42');
    // The title's line is held by a placeholder until the read answers.
    expect(screen.getByRole('status', { name: 'Loading title' })).toBeInTheDocument();
    expect(await screen.findByText('Fix auth timeout')).toBeInTheDocument();
    expect(screen.queryByRole('status', { name: 'Loading title' })).not.toBeInTheDocument();
    expect(screen.getByText('acme/app · kc/fix into main')).toBeInTheDocument();
    expect(getPulls).not.toHaveBeenCalled();
  });

  it('says so when the pull request is gone', async () => {
    vi.mocked(getPull).mockRejectedValue(
      new ApiError('gone', 404, {
        error: 'This pull request no longer exists.',
        code: 'not_found',
        action: '',
      }),
    );
    show('/pulls/acme/app/42');
    expect(await screen.findByText('This pull request no longer exists.')).toBeInTheDocument();
    // Nothing is loading any more, so nothing may look as if it were.
    expect(screen.queryByRole('status', { name: 'Loading title' })).not.toBeInTheDocument();
  });

  it('falls back to the list for an address that names no pull request', async () => {
    vi.mocked(getPulls).mockResolvedValue(mkPullList());
    show('/pulls/acme/app/not-a-number');
    await waitFor(() => expect(getPulls).toHaveBeenCalled());
    expect(getPull).not.toHaveBeenCalled();
  });
});
