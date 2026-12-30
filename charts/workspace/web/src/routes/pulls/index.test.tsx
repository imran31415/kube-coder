import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/preact';
import { PullsRoute } from './index';
import { getPull, getPullConversation, getPullFiles, getPulls } from '../../api/pulls';
import { ApiError } from '../../api/client';
import { pullList, pullListError, pullRepo, pullScope } from '../../store/pulls';
import { currentPath } from '../../store/router';
import { serverMode } from '../../store/server-mode';
import { mkCheck, mkListed, mkPull, mkPullList } from '../../test/pulls';

vi.mock('../../api/pulls', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/pulls')>()),
  getPull: vi.fn(),
  getPulls: vi.fn(),
  getPullConversation: vi.fn(),
  getPullFiles: vi.fn(),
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
  vi.mocked(getPullFiles).mockReset();
  vi.mocked(getPullConversation)
    .mockReset()
    .mockResolvedValue({ description: 'What this does.', description_html: '<p>What this does.</p>', comments: [], more: 0 });
  pullScope.value = 'ours';
  pullRepo.value = '';
  pullList.value = null;
  pullListError.value = null;
});
const readOnly = serverMode.value;
afterEach(() => {
  cleanup();
  serverMode.value = readOnly;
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

  it('shows one repository at a time when asked', async () => {
    const site = mkListed({ repo: 'Acme/Site', number: 3, title: 'New footer', summary: '' });
    vi.mocked(getPulls).mockResolvedValue(
      mkPullList(
        { needs_you: [failing], ready: [ready, site] },
        { repos: ['acme/app', 'acme/site', 'acme/empty'], more: 9, more_by_repo: { 'acme/app': 9, 'acme/site': 0, 'acme/empty': 0 } },
      ),
    );
    show();
    const filter = await screen.findByRole('combobox', { name: 'Repository' });
    expect(screen.getByText('9 more are open on GitHub.')).toBeInTheDocument();

    fireEvent.change(filter, { target: { value: 'acme/site' } });
    // The choice names the repository, so the row does not, and a group
    // with nothing in it goes.
    expect(await screen.findByText('#3')).toBeInTheDocument();
    expect(screen.queryByText('Add dark mode')).not.toBeInTheDocument();
    expect(screen.queryByRole('region', { name: /Needs you/ })).not.toBeInTheDocument();
    expect(screen.queryByText(/more are open on GitHub/)).not.toBeInTheDocument();

    fireEvent.change(filter, { target: { value: 'acme/empty' } });
    expect(await screen.findByText('Nothing is open in acme/empty.')).toBeInTheDocument();

    fireEvent.change(filter, { target: { value: '' } });
    expect(await screen.findByText('acme/app #9 · 5 passed')).toBeInTheDocument();
  });

  it('shows everything when the chosen repository is no longer in the list', async () => {
    pullRepo.value = 'acme/gone';
    vi.mocked(getPulls).mockResolvedValue(
      mkPullList({ ready: [ready, mkListed({ repo: 'acme/site', number: 3 })] }),
    );
    show();
    expect(await screen.findByRole('combobox', { name: 'Repository' })).toHaveValue('');
    expect(screen.getByText('Add dark mode')).toBeInTheDocument();
  });

  it('has no repository choice when there is only one', async () => {
    vi.mocked(getPulls).mockResolvedValue(mkPullList({ ready: [ready] }));
    show();
    await screen.findByText('Add dark mode');
    expect(screen.queryByRole('combobox')).not.toBeInTheDocument();
  });

  it('shows code in a title as code, without its backticks', async () => {
    vi.mocked(getPulls).mockResolvedValue(
      mkPullList({ ready: [mkListed({ title: 'Speed up `kc build` twice' })] }),
    );
    show();
    expect((await screen.findByText('kc build')).tagName).toBe('CODE');
    expect(screen.getByRole('link', { name: /Speed up kc build twice/ })).toBeInTheDocument();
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
  it('shows its title, the failed check already open, and the way back to its Build', async () => {
    pullList.value = mkPullList({ needs_you: [failing] });
    vi.mocked(getPulls).mockResolvedValue(pullList.value);
    vi.mocked(getPull).mockResolvedValue(
      mkPull({
        number: 7,
        title: 'Fix the login page',
        label: 'checks_failing',
        label_text: 'Checks failing',
        checks: { items: [mkCheck('lint', 'failed'), mkCheck('build')] } as never,
      }),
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

  it('keeps the checks folded when they all passed', async () => {
    vi.mocked(getPull).mockResolvedValue(mkPull());
    show('/pulls/acme/app/42');
    const line = await screen.findByRole('button', { name: /Ready/ });
    expect(line).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByText('lint')).not.toBeInTheDocument();
    // The heading has the number; the line does not say it again.
    expect(screen.getAllByText('#42')).toHaveLength(1);
    expect(screen.queryByText('PR #42')).not.toBeInTheDocument();
  });

  it('offers Fix with agent only when a check has failed', async () => {
    serverMode.value = { ...serverMode.value, readOnly: false };
    vi.mocked(getPull).mockResolvedValue(mkPull({ checks: { items: [mkCheck('lint', 'failed')] } as never }));
    show('/pulls/acme/app/42');
    expect(await screen.findByRole('button', { name: 'Fix with agent' })).toBeInTheDocument();

    cleanup();
    vi.mocked(getPull).mockResolvedValue(mkPull({ checks: { items: [mkCheck('lint', 'running')] } as never }));
    show('/pulls/acme/app/42');
    expect(await screen.findByText('lint')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Fix with agent' })).not.toBeInTheDocument();

    // Merged with a failed check: nothing left to fix.
    cleanup();
    vi.mocked(getPull).mockResolvedValue(
      mkPull({ state: 'merged', checks: { items: [mkCheck('lint', 'failed')] } as never }),
    );
    show('/pulls/acme/app/42');
    expect(await screen.findByText('lint')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Fix with agent' })).not.toBeInTheDocument();
  });

  it('opens from a link alone, without the list', async () => {
    vi.mocked(getPull).mockResolvedValue(mkPull({ title: 'Fix auth timeout' }));
    show('/pulls/acme/app/42');
    // The title's line is held by a placeholder until the read answers.
    expect(screen.getByRole('status', { name: 'Loading title' })).toBeInTheDocument();
    expect(await screen.findByText('Fix auth timeout')).toBeInTheDocument();
    expect(screen.queryByRole('status', { name: 'Loading title' })).not.toBeInTheDocument();
    expect(screen.getByText(/^acme\/app · kc\/fix into main · updated .+/)).toBeInTheDocument();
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
    // Said once: there is no description or change left to open.
    expect(screen.queryByRole('tab')).not.toBeInTheDocument();
  });

  it('falls back to the list for an address that names no pull request', async () => {
    vi.mocked(getPulls).mockResolvedValue(mkPullList());
    show('/pulls/acme/app/not-a-number');
    await waitFor(() => expect(getPulls).toHaveBeenCalled());
    expect(getPull).not.toHaveBeenCalled();
  });
});

describe('One pull request: description and changes', () => {
  function showPull() {
    vi.mocked(getPull).mockResolvedValue(mkPull());
    return show('/pulls/acme/app/42');
  }

  it('opens on the description, with comments and reviews under it', async () => {
    vi.mocked(getPullConversation).mockResolvedValue({
      description: 'Fixes the login timeout.',
      description_html: '<p>Fixes the login timeout.</p>',
      comments: [
        {
          author: 'bob',
          text: 'Please add a test',
          html: '<p>Please add a test</p>',
          note: 'Asked for changes',
          at: '2026-12-02T10:00:00Z',
          url: 'https://github.com/acme/app/pull/42#pullrequestreview-1',
        },
        { author: '', text: '', html: '', note: 'Approved', at: '2026-12-04T10:00:00Z', url: '' },
      ],
      more: 3,
    });
    showPull();

    expect(await screen.findByText('Fixes the login timeout.')).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: 'Description' })).toHaveAttribute('aria-selected', 'true');
    const comments = within(screen.getByRole('region', { name: /Comments/ }));
    expect(comments.getByText('bob')).toBeInTheDocument();
    expect(comments.getByText('Asked for changes')).toBeInTheDocument();
    expect(comments.getByText('Please add a test')).toBeInTheDocument();
    expect(comments.getByText('Someone')).toBeInTheDocument();
    expect(comments.getByText('3 older ones are on GitHub.')).toBeInTheDocument();
    expect(getPullConversation).toHaveBeenCalledWith('acme/app', 42, false);
    // The files are not read until someone asks for them.
    expect(getPullFiles).not.toHaveBeenCalled();
  });

  it('says when a description or comment was shortened, with a way to read it all', async () => {
    vi.mocked(getPullConversation).mockResolvedValue({
      description: 'Long',
      description_html: '<p>Long</p>',
      description_truncated: true,
      comments: [
        {
          author: 'ann',
          text: 'Also long',
          html: '<p>Also long</p>',
          note: '',
          at: '2026-12-02T10:00:00Z',
          url: 'https://github.com/acme/app/pull/42#issuecomment-7',
          truncated: true,
        },
        { author: 'bob', text: 'Short', html: '<p>Short</p>', note: '', at: '2026-12-03T10:00:00Z', url: '', truncated: false },
      ],
      more: 0,
    });
    showPull();
    expect(await screen.findByText('Long')).toBeInTheDocument();
    const links = screen.getAllByRole('link', { name: 'open on GitHub' });
    expect(links.map((a) => a.getAttribute('href'))).toEqual([
      'https://github.com/acme/app/pull/42',
      'https://github.com/acme/app/pull/42#issuecomment-7',
    ]);
    expect(screen.getAllByText(/shortened/)).toHaveLength(2);
  });

  it('says so when there is no description', async () => {
    vi.mocked(getPullConversation).mockResolvedValue({ description: '', description_html: '', comments: [], more: 0 });
    showPull();
    expect(await screen.findByText('No description.')).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: /Comments/ })).not.toBeInTheDocument();
  });

  it('lists the changed files and opens one to show its diff', async () => {
    vi.mocked(getPullFiles).mockResolvedValue({
      files: [
        { path: 'src/login.ts', status: 'modified', additions: 12, deletions: 3, patch: '@@ -1 +1 @@\n-old\n+new', patch_cut: true },
        { path: 'logo.png', status: 'added', additions: 0, deletions: 0, patch: '', patch_cut: false },
      ],
      truncated: false,
    });
    showPull();
    fireEvent.click(await screen.findByRole('tab', { name: 'Changes' }));

    const row = await screen.findByRole('button', { name: /src\/login\.ts/ });
    expect(row).toHaveTextContent('+12');
    expect(row).toHaveTextContent('−3');
    expect(screen.getByRole('button', { name: /logo\.png/ })).toHaveTextContent('New');
    expect(screen.queryByLabelText('Changes in src/login.ts')).not.toBeInTheDocument();

    fireEvent.click(row);
    const diff = screen.getByLabelText('Changes in src/login.ts');
    expect(diff).toHaveTextContent('+new');
    expect(diff).toHaveTextContent('[Diff truncated]');

    fireEvent.click(screen.getByRole('button', { name: /logo\.png/ }));
    expect(screen.getByText('No text changes to show for this file.')).toBeInTheDocument();
    expect(getPullFiles).toHaveBeenCalledWith('acme/app', 42, false);
  });

  it('says when only the first files are listed', async () => {
    vi.mocked(getPullFiles).mockResolvedValue({
      files: [{ path: 'a.ts', status: 'modified', additions: 1, deletions: 1, patch: '', patch_cut: true }],
      truncated: true,
    });
    showPull();
    fireEvent.click(await screen.findByRole('tab', { name: 'Changes' }));
    expect(await screen.findByText('Showing the first 1 files. The rest are on GitHub.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /a\.ts/ }));
    expect(screen.getByText('This diff is too large to show here.')).toBeInTheDocument();
  });

  it('gives one line and Retry when a tab cannot be loaded', async () => {
    vi.mocked(getPullFiles).mockRejectedValueOnce(new Error('network'));
    showPull();
    fireEvent.click(await screen.findByRole('tab', { name: 'Changes' }));
    expect(await screen.findByText('Could not load the changed files.')).toBeInTheDocument();

    vi.mocked(getPullFiles).mockResolvedValue({ files: [], truncated: false });
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByText('No changed files.')).toBeInTheDocument();
    expect(getPullFiles).toHaveBeenLastCalledWith('acme/app', 42, true);
  });

  it('keeps an old answer on screen and says it is old', async () => {
    vi.mocked(getPullConversation).mockResolvedValue({
      description: 'Fixes the login timeout.',
      description_html: '<p>Fixes the login timeout.</p>',
      comments: [],
      more: 0,
      stale: true,
      error: { code: 'github_unavailable', message: 'Could not reach GitHub.', action: 'retry' },
    });
    showPull();
    expect(await screen.findByText('Fixes the login timeout.')).toBeInTheDocument();
    expect(screen.getByText('Not updated. Could not reach GitHub.')).toBeInTheDocument();
  });
});
