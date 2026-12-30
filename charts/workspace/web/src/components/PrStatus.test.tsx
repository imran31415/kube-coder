import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/preact';
import { PrStatus } from './PrStatus';
import { getCheckLog, getPull, pullErrorFrom, repoFromPullUrl, safeHref } from '../api/pulls';
import { ApiError } from '../api/client';
import { mkCheck, mkPull } from '../test/pulls';

vi.mock('../api/pulls', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../api/pulls')>()),
  getPull: vi.fn(),
  getCheckLog: vi.fn(),
}));

const URL_42 = 'https://github.com/acme/app/pull/42';

function failure(code: string, message: string, action: string, status = 502) {
  return new ApiError(message, status, { error: message, code, action });
}

function show() {
  return render(<PrStatus repo="acme/app" number={42} url={URL_42} />);
}

beforeEach(() => {
  vi.mocked(getPull).mockReset();
  vi.mocked(getCheckLog).mockReset();
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe('PrStatus', () => {
  it('is one line: the label, the number and the counts', async () => {
    vi.mocked(getPull).mockResolvedValue(mkPull());
    show();
    expect(await screen.findByText('Ready')).toBeInTheDocument();
    expect(screen.getByText('PR #42')).toBeInTheDocument();
    expect(screen.getByText('2 passed')).toBeInTheDocument();
    // The checks stay folded until someone asks for them.
    expect(screen.queryByText('lint')).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: /Open on GitHub/ })).toHaveAttribute('href', URL_42);
  });

  it('opens the checks on click, failed ones first and passed ones folded', async () => {
    vi.mocked(getPull).mockResolvedValue(
      mkPull({
        label: 'checks_failing',
        label_text: 'Checks failing',
        summary: '2 passed, 1 failed',
        checks: {
          items: [mkCheck('unit-tests', 'failed'), mkCheck('lint'), mkCheck('build')],
        } as never,
      }),
    );
    show();
    fireEvent.click(await screen.findByRole('button', { name: /Checks failing/ }));
    expect(screen.getByText('unit-tests')).toBeInTheDocument();
    expect(screen.getByRole('img', { name: 'failed' })).toBeInTheDocument();
    expect(screen.queryByText('lint')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Show 2 more' }));
    expect(screen.getByText('lint')).toBeInTheDocument();
    expect(screen.getByText('build')).toBeInTheDocument();
  });

  it('shows the first ten of a long list, failed ones before passed ones', async () => {
    const failed = Array.from({ length: 12 }, (_, i) => mkCheck(`test-${i + 1}`, 'failed'));
    vi.mocked(getPull).mockResolvedValue(
      mkPull({
        label: 'checks_failing',
        label_text: 'Checks failing',
        summary: '1 passed, 12 failed',
        checks: { items: [mkCheck('lint'), ...failed] } as never,
      }),
    );
    show();
    fireEvent.click(await screen.findByRole('button', { name: /Checks failing/ }));
    expect(screen.getByText('test-10')).toBeInTheDocument();
    expect(screen.queryByText('test-11')).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Show 3 more' }));
    expect(screen.getByText('test-12')).toBeInTheDocument();
    expect(screen.getByText('lint')).toBeInTheDocument();
  });

  it('folds the end of a long list of passed checks too', async () => {
    const passed = Array.from({ length: 12 }, (_, i) => mkCheck(`job-${i + 1}`));
    vi.mocked(getPull).mockResolvedValue(mkPull({ checks: { items: passed } as never }));
    show();
    fireEvent.click(await screen.findByRole('button', { name: /Ready/ }));
    expect(screen.getByText('job-10')).toBeInTheDocument();
    expect(screen.queryByText('job-11')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Show 2 more' })).toBeInTheDocument();
  });

  it('shows every check at once when none failed or is running', async () => {
    vi.mocked(getPull).mockResolvedValue(mkPull());
    show();
    fireEvent.click(await screen.findByRole('button', { name: /Ready/ }));
    expect(screen.getByText('lint')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Show/ })).not.toBeInTheDocument();
  });

  it('opens by itself only for a check that needs a look, and then does as it is told', async () => {
    const failing = mkPull({ checks: { items: [mkCheck('unit-tests', 'failed')] } as never });
    vi.mocked(getPull).mockResolvedValue(failing);
    const { rerender } = render(<PrStatus repo="acme/app" number={42} defaultOpen reloadKey={0} />);
    expect(await screen.findByText('unit-tests')).toBeInTheDocument();

    // Closed by hand: the next read must not open it again.
    fireEvent.click(screen.getByRole('button', { expanded: true }));
    expect(screen.queryByText('unit-tests')).not.toBeInTheDocument();
    rerender(<PrStatus repo="acme/app" number={42} defaultOpen reloadKey={1} />);
    await waitFor(() => expect(getPull).toHaveBeenCalledTimes(2));
    expect(screen.queryByText('unit-tests')).not.toBeInTheDocument();

    cleanup();
    vi.mocked(getPull).mockResolvedValue(mkPull());
    render(<PrStatus repo="acme/app" number={42} defaultOpen />);
    expect(await screen.findByRole('button', { name: /Ready/ })).toHaveAttribute('aria-expanded', 'false');
  });

  it('leaves the number out where the page already has it', async () => {
    vi.mocked(getPull).mockRejectedValue(
      failure('not_found', 'This pull request no longer exists.', '', 404),
    );
    render(<PrStatus repo="acme/app" number={42} numbered={false} />);
    expect(await screen.findByText('This pull request no longer exists.')).toBeInTheDocument();
    expect(screen.queryByText('PR #42')).not.toBeInTheDocument();
  });

  it('says the one thing in the way, only when there is one', async () => {
    vi.mocked(getPull).mockResolvedValue(
      mkPull({ label: 'review_needed', label_text: 'Review needed', note: 'Waiting for a review.' }),
    );
    show();
    expect(await screen.findByText('Waiting for a review.')).toBeInTheDocument();
  });

  it('has nothing to open when there are no checks', async () => {
    vi.mocked(getPull).mockResolvedValue(
      mkPull({ label: 'no_checks', label_text: 'No checks', summary: '', checks: { items: [] } as never }),
    );
    show();
    expect(await screen.findByRole('button', { name: /No checks/ })).toBeDisabled();
  });

  it('holds its place while the first read is in flight', () => {
    vi.mocked(getPull).mockReturnValue(new Promise(() => {}));
    show();
    expect(screen.getByRole('status', { name: 'Loading pull request' })).toBeInTheDocument();
    // The link out works before anything has loaded.
    expect(screen.getByRole('link', { name: /Open on GitHub/ })).toHaveAttribute('href', URL_42);
  });

  it('shows one short line and Retry when GitHub cannot be reached', async () => {
    vi.mocked(getPull)
      .mockRejectedValueOnce(failure('github_unavailable', 'Could not reach GitHub.', 'retry'))
      .mockResolvedValue(mkPull());
    show();
    expect(await screen.findByText('Could not reach GitHub.')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByText('Ready')).toBeInTheDocument();
    // Retry asks the server to skip its cache.
    expect(vi.mocked(getPull).mock.calls[1]).toEqual(['acme/app', 42, true]);
    expect(screen.queryByText('Could not reach GitHub.')).not.toBeInTheDocument();
  });

  it('offers Connect GitHub when GitHub is not connected', async () => {
    vi.mocked(getPull).mockRejectedValue(failure('auth_required', 'GitHub is not connected.', 'connect'));
    show();
    expect(await screen.findByText('GitHub is not connected.')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Connect GitHub' }).getAttribute('href')).toContain(
      '/settings/account#github',
    );
  });

  it('keeps the last good read on screen, marked not updated', async () => {
    vi.mocked(getPull).mockResolvedValue(
      mkPull({
        stale: true,
        error: { code: 'github_unavailable', message: 'Could not reach GitHub.', action: 'retry' },
      }),
    );
    show();
    expect(await screen.findByText('Ready')).toBeInTheDocument();
    expect(screen.getByText('Not updated. Could not reach GitHub.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Retry' })).toBeInTheDocument();
  });

  it('shows the pull request even when checks were refused', async () => {
    vi.mocked(getPull).mockResolvedValue(
      mkPull({
        label: 'no_checks',
        label_text: 'No checks',
        summary: '',
        checks: { items: [] } as never,
        error: { code: 'checks_denied', message: 'GitHub did not allow reading checks.', action: 'open' },
      }),
    );
    show();
    expect(await screen.findByText('GitHub did not allow reading checks.')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Open on GitHub' })).toHaveAttribute('href', URL_42);
  });

  it('hands every read to the parent', async () => {
    const pull = mkPull();
    vi.mocked(getPull).mockResolvedValue(pull);
    const onPull = vi.fn();
    render(<PrStatus repo="acme/app" number={42} onPull={onPull} />);
    await waitFor(() => expect(onPull).toHaveBeenCalledWith(pull));
  });

  it('tells the parent when a read fails', async () => {
    vi.mocked(getPull).mockRejectedValue(failure('github_unavailable', 'Could not reach GitHub.', 'retry'));
    const onError = vi.fn();
    render(<PrStatus repo="acme/app" number={42} onError={onError} />);
    await waitFor(() => expect(onError).toHaveBeenCalledWith(expect.objectContaining({ code: 'github_unavailable' })));
  });

  it('reads again when the page says something changed, keeping what is on screen', async () => {
    vi.mocked(getPull).mockResolvedValue(mkPull());
    const { rerender } = render(<PrStatus repo="acme/app" number={42} reloadKey={0} />);
    expect(await screen.findByText('Ready')).toBeInTheDocument();
    expect(getPull).toHaveBeenCalledTimes(1);

    let answer: (pull: ReturnType<typeof mkPull>) => void = () => {};
    vi.mocked(getPull).mockReturnValue(new Promise((resolve) => (answer = resolve)));
    rerender(<PrStatus repo="acme/app" number={42} reloadKey={1} />);
    await waitFor(() => expect(getPull).toHaveBeenCalledTimes(2));
    // No placeholder in between: the old answer stays until the new one lands.
    expect(screen.getByText('Ready')).toBeInTheDocument();
    expect(screen.queryByRole('status', { name: 'Loading pull request' })).not.toBeInTheDocument();
    answer(mkPull({ state: 'merged', label: 'merged', label_text: 'Merged', summary: '' }));
    expect(await screen.findByText('Merged')).toBeInTheDocument();
  });

  it('refreshes an open pull request and leaves a merged one alone', async () => {
    vi.useFakeTimers();
    vi.mocked(getPull).mockResolvedValue(mkPull());
    const open = show();
    await vi.advanceTimersByTimeAsync(0);
    await vi.advanceTimersByTimeAsync(15_000);
    expect(getPull).toHaveBeenCalledTimes(2);
    open.unmount();

    vi.mocked(getPull).mockClear();
    vi.mocked(getPull).mockResolvedValue(mkPull({ state: 'merged', label: 'merged', label_text: 'Merged' }));
    show();
    await vi.advanceTimersByTimeAsync(0);
    await vi.advanceTimersByTimeAsync(60_000);
    expect(getPull).toHaveBeenCalledTimes(1);
  });

  it('stops asking about a pull request that no longer exists', async () => {
    vi.useFakeTimers();
    vi.mocked(getPull).mockRejectedValue(
      failure('not_found', 'This pull request no longer exists.', '', 404),
    );
    show();
    await vi.advanceTimersByTimeAsync(0);
    await vi.advanceTimersByTimeAsync(120_000);
    expect(getPull).toHaveBeenCalledTimes(1);
    expect(screen.getByText('This pull request no longer exists.')).toBeInTheDocument();
  });

  it('never turns a check or pull request link that is not a web address into a link', async () => {
    vi.mocked(getPull).mockResolvedValue(
      mkPull({
        url: 'javascript:alert(1)',
        label: 'checks_failing',
        label_text: 'Checks failing',
        checks: {
          items: [
            { ...mkCheck('evil', 'failed'), url: 'javascript:alert(document.cookie)' },
            { ...mkCheck('data', 'failed'), url: 'data:text/html,<script>1</script>' },
            { ...mkCheck('none', 'failed'), url: null },
            mkCheck('good', 'failed'),
          ],
        } as never,
      }),
    );
    show();
    fireEvent.click(await screen.findByRole('button', { name: /Checks failing/ }));
    for (const name of ['evil', 'data', 'none']) {
      expect(screen.getByText(name).tagName).toBe('SPAN');
    }
    expect(screen.getByRole('link', { name: 'good' })).toHaveAttribute(
      'href',
      'https://github.com/acme/app/runs/good',
    );
    // The bad pull request URL is dropped; the known-good one is used.
    expect(screen.getByRole('link', { name: /Open on GitHub/ })).toHaveAttribute('href', URL_42);
    for (const a of screen.getAllByRole('link')) {
      expect(a.getAttribute('href') ?? '').toMatch(/^https?:\/\//);
    }
  });

  it('has no link out at all when no URL is a web address', async () => {
    vi.mocked(getPull).mockResolvedValue(mkPull({ url: 'javascript:alert(1)' }));
    render(<PrStatus repo="acme/app" number={42} url="vbscript:x" />);
    expect(await screen.findByText('Ready')).toBeInTheDocument();
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
  });

  it('says plainly when not every check could be read', async () => {
    vi.mocked(getPull).mockResolvedValue(
      mkPull({
        label: 'checks_unknown',
        label_text: 'Checks unknown',
        summary: '',
        checks: { items: [] } as never,
        error: { code: 'checks_denied', message: 'GitHub did not allow reading checks.', action: 'open' },
      }),
    );
    show();
    expect(await screen.findByText('Checks unknown')).toBeInTheDocument();
    expect(screen.getByText('Not every check could be read.')).toBeInTheDocument();
    expect(screen.getByText('GitHub did not allow reading checks.')).toBeInTheDocument();
  });

  it('keeps asking, more slowly, when GitHub will not show the repository', async () => {
    vi.useFakeTimers();
    vi.mocked(getPull).mockRejectedValue(
      failure('permission_denied', 'GitHub did not allow reading this pull request.', 'open'),
    );
    show();
    await vi.advanceTimersByTimeAsync(0);
    expect(screen.getByText('GitHub did not allow reading this pull request.')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Open on GitHub' })).toHaveAttribute('href', URL_42);
    await vi.advanceTimersByTimeAsync(120_000);
    const calls = vi.mocked(getPull).mock.calls.length;
    // Not final like not_found: it is asked again...
    expect(calls).toBeGreaterThan(1);
    // ...but backing off, not every 15 s (9 reads in two minutes).
    expect(calls).toBeLessThan(6);
  });

  it('backs off while the server can only send an old answer', async () => {
    vi.useFakeTimers();
    vi.mocked(getPull).mockResolvedValue(
      mkPull({
        stale: true,
        error: { code: 'rate_limited', message: 'GitHub is busy. Trying again soon.', action: '' },
      }),
    );
    show();
    await vi.advanceTimersByTimeAsync(0);
    await vi.advanceTimersByTimeAsync(120_000);
    expect(vi.mocked(getPull).mock.calls.length).toBeLessThan(6);
    expect(screen.getByText('Ready')).toBeInTheDocument();
  });
});

describe('pull request helpers', () => {
  it('only lets http(s) addresses become links', () => {
    for (const good of [
      'https://github.com/acme/app/pull/42',
      'http://ci.example.test/job/1',
      'HTTPS://github.com/x',
    ]) {
      expect(safeHref(good)).toBe(good);
    }
    for (const bad of [
      'javascript:alert(1)',
      ' javascript:alert(1)',
      'JAVASCRIPT:alert(1)',
      'data:text/html,x',
      '//evil.test/x',
      '/relative',
      'https://',
      'ftp://example.test',
      '',
      null,
      undefined,
    ]) {
      expect(safeHref(bad as string | null | undefined)).toBeNull();
    }
  });

  it('reads the server error body, and falls back to a retry line', () => {
    expect(pullErrorFrom(failure('rate_limited', 'GitHub is busy. Trying again soon.', ''))).toEqual({
      code: 'rate_limited',
      message: 'GitHub is busy. Trying again soon.',
      action: '',
    });
    for (const e of [new Error('Failed to fetch'), new ApiError('500', 500, 'oops'), null]) {
      expect(pullErrorFrom(e)).toEqual({
        code: 'unreachable',
        message: 'Could not load this pull request.',
        action: 'retry',
      });
    }
  });

  it('finds the repo in a pull request URL', () => {
    expect(repoFromPullUrl('https://github.com/acme/app/pull/42')).toBe('acme/app');
    expect(repoFromPullUrl('https://github.com/acme/app/pull/42/files')).toBe('acme/app');
    expect(repoFromPullUrl('https://gitlab.com/acme/app/-/merge_requests/1')).toBe('');
    expect(repoFromPullUrl('')).toBe('');
  });
});

describe('PrStatus: why a check failed', () => {
  async function openChecks() {
    vi.mocked(getPull).mockResolvedValue(
      mkPull({
        label: 'checks_failing',
        label_text: 'Checks failing',
        checks: {
          items: [
            mkCheck('unit-tests', 'failed'),
            { ...mkCheck('legacy-status', 'failed'), id: '' },
            mkCheck('lint'),
          ],
        } as never,
      }),
    );
    show();
    fireEvent.click(await screen.findByRole('button', { name: /Checks failing/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Show 1 more' }));
  }

  it('offers the log only for a failed check that has one', async () => {
    await openChecks();
    expect(screen.getByRole('button', { name: 'Show log for unit-tests' })).toBeInTheDocument();
    // A failed status with no job behind it, and a passed check, have no log.
    expect(screen.queryByRole('button', { name: /log for legacy-status/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /log for lint/ })).not.toBeInTheDocument();
    expect(getCheckLog).not.toHaveBeenCalled();
  });

  it('shows the telling part of the log and the step that failed', async () => {
    vi.mocked(getCheckLog).mockResolvedValue({
      step: 'make test',
      excerpt: 'FAIL: test_login\nAssertionError: 1 != 2',
    });
    await openChecks();
    fireEvent.click(screen.getByRole('button', { name: 'Show log for unit-tests' }));

    const log = await screen.findByLabelText('Log for unit-tests');
    expect(log).toHaveTextContent('FAIL: test_login');
    expect(log).toHaveTextContent('AssertionError: 1 != 2');
    expect(screen.getByText('make test')).toBeInTheDocument();
    expect(getCheckLog).toHaveBeenCalledWith('acme/app', 42, 'unit-tests', false);

    fireEvent.click(screen.getByRole('button', { name: 'Hide log for unit-tests' }));
    expect(screen.queryByLabelText('Log for unit-tests')).not.toBeInTheDocument();
  });

  it('says so in one line when there is no log, with the way to GitHub', async () => {
    vi.mocked(getCheckLog).mockRejectedValue(failure('log_unavailable', 'No log for this check.', 'open', 404));
    await openChecks();
    fireEvent.click(screen.getByRole('button', { name: 'Show log for unit-tests' }));
    expect(await screen.findByText('No log for this check.')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Open on GitHub' })).toHaveAttribute(
      'href',
      'https://github.com/acme/app/runs/unit-tests',
    );
  });

  it('lets a failed read be tried again', async () => {
    vi.mocked(getCheckLog).mockRejectedValueOnce(new Error('network'));
    await openChecks();
    fireEvent.click(screen.getByRole('button', { name: 'Show log for unit-tests' }));
    expect(await screen.findByText('Could not load this log.')).toBeInTheDocument();

    vi.mocked(getCheckLog).mockResolvedValue({ step: '', excerpt: 'Error: boom' });
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByLabelText('Log for unit-tests')).toHaveTextContent('Error: boom');
    expect(getCheckLog).toHaveBeenLastCalledWith('acme/app', 42, 'unit-tests', true);
  });
});
