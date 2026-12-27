import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/preact';
import { PullActions } from './PullActions';
import { ApiError } from '../../api/client';
import { mergePull, rerunFailedChecks, type Pull } from '../../api/pulls';
import { serverMode } from '../../store/server-mode';
import { mkCheck, mkPull } from '../../test/pulls';

vi.mock('../../api/pulls', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/pulls')>()),
  mergePull: vi.fn(),
  rerunFailedChecks: vi.fn(),
}));

const failing = () =>
  mkPull({
    label: 'checks_failing',
    label_text: 'Checks failing',
    summary: '1 passed, 1 failed',
    note: 'GitHub still allows merging.',
    checks: { items: [mkCheck('lint'), mkCheck('unit tests', 'failed')] } as never,
  });

const readOnly = serverMode.value;
const onChanged = vi.fn();
const show = (pull: Pull) => render(<PullActions pull={pull} onChanged={onChanged} />);
const button = (name: string) => screen.getByRole('button', { name });

beforeEach(() => {
  vi.mocked(mergePull).mockReset().mockResolvedValue({ pull: null });
  vi.mocked(rerunFailedChecks).mockReset().mockResolvedValue({ pull: null });
  onChanged.mockReset();
  serverMode.value = { ...readOnly, readOnly: false };
});
afterEach(() => {
  cleanup();
  serverMode.value = readOnly;
});

describe('Pull request actions', () => {
  it('offers only what can do something', () => {
    show(mkPull());
    expect(button('Merge')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Run failed checks again' })).not.toBeInTheDocument();

    cleanup();
    // Conflicts: GitHub will not merge it, and nothing failed to run again.
    const { container } = show(
      mkPull({ label: 'conflicts', merge: { can_merge: false, reason: 'conflicts', text: '' } }),
    );
    expect(container).toBeEmptyDOMElement();
  });

  it('runs the failed checks again and says so', async () => {
    show(failing());
    fireEvent.click(button('Run failed checks again'));
    expect(await screen.findByText('Started again.')).toBeInTheDocument();
    expect(rerunFailedChecks).toHaveBeenCalledWith('acme/app', 42);
    expect(onChanged).toHaveBeenCalledTimes(1);
  });

  it('says so when only some of the failed runs started again', async () => {
    vi.mocked(rerunFailedChecks).mockResolvedValue({ pull: null, started: 1, total: 3 });
    show(failing());
    fireEvent.click(button('Run failed checks again'));
    expect(
      await screen.findByText('Started 1 of 3 again. GitHub did not start the rest.'),
    ).toBeInTheDocument();
  });

  it('merges a ready pull request with the method that was chosen', async () => {
    show(mkPull());
    fireEvent.click(button('Merge'));
    const dialog = within(screen.getByRole('dialog', { name: 'Merge #42 into main' }));
    // Squash is the default; nothing is merged by opening the dialog.
    expect(dialog.getByRole('radio', { name: /Squash and merge/ })).toBeChecked();
    expect(mergePull).not.toHaveBeenCalled();

    fireEvent.click(dialog.getByRole('radio', { name: /Rebase and merge/ }));
    fireEvent.click(dialog.getByRole('button', { name: 'Merge' }));
    await waitFor(() =>
      expect(mergePull).toHaveBeenCalledWith('acme/app', 42, 'abc1234567890', 'rebase'),
    );
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    await waitFor(() => expect(onChanged).toHaveBeenCalledTimes(1));
  });

  it('says what is in the way before merging over it', () => {
    show(failing());
    fireEvent.click(button('Merge'));
    const dialog = within(screen.getByRole('dialog'));
    expect(dialog.getByText('Checks failing. GitHub still allows merging.')).toBeInTheDocument();
    expect(dialog.getByRole('button', { name: 'Merge anyway' })).toBeInTheDocument();

    fireEvent.click(dialog.getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(mergePull).not.toHaveBeenCalled();
  });

  it('asks before merging one GitHub is still checking', () => {
    show(
      mkPull({
        label: 'checking',
        label_text: 'Checking',
        summary: '',
        note: 'GitHub is still checking if this can merge.',
        merge: { can_merge: null, reason: 'checking', text: 'GitHub is still checking if this can merge.' },
      }),
    );
    fireEvent.click(button('Merge'));
    const dialog = within(screen.getByRole('dialog'));
    expect(dialog.getByText('Checking. GitHub is still checking if this can merge.')).toBeInTheDocument();
    expect(dialog.getByRole('button', { name: 'Merge anyway' })).toBeInTheDocument();
  });

  it('shows a refusal as one line and reads the status again', async () => {
    vi.mocked(mergePull).mockRejectedValue(
      new ApiError('x', 409, {
        error: 'It changed since you looked. Check it again.',
        code: 'stale',
        action: '',
      }),
    );
    show(mkPull());
    fireEvent.click(button('Merge'));
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Merge' }));

    expect(await screen.findByText('It changed since you looked. Check it again.')).toBeInTheDocument();
    expect(screen.queryByText('Merged.')).not.toBeInTheDocument();
    expect(onChanged).toHaveBeenCalledTimes(1);
  });

  it('links to GitHub when GitHub is where it has to be done', async () => {
    vi.mocked(rerunFailedChecks).mockRejectedValue(
      new ApiError('x', 409, {
        error: 'These checks cannot be run again from here.',
        code: 'rerun_unavailable',
        action: 'open',
      }),
    );
    show(failing());
    fireEvent.click(button('Run failed checks again'));
    expect(await screen.findByText('These checks cannot be run again from here.')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Open on GitHub' })).toHaveAttribute(
      'href',
      'https://github.com/acme/app/pull/42',
    );
  });

  it('never calls a lost connection "could not load", and Retry tries the same thing again', async () => {
    vi.mocked(rerunFailedChecks).mockRejectedValueOnce(new Error('Failed to fetch'));
    show(failing());
    fireEvent.click(button('Run failed checks again'));
    expect(await screen.findByText('It did not go through.')).toBeInTheDocument();

    fireEvent.click(button('Retry'));
    expect(await screen.findByText('Started again.')).toBeInTheDocument();
    expect(rerunFailedChecks).toHaveBeenCalledTimes(2);
  });

  it('is not offered on a read-only workspace', () => {
    serverMode.value = { ...readOnly, readOnly: true, demoShowAll: false };
    show(failing());
    expect(screen.queryByRole('button', { name: 'Merge' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Run failed checks again' })).not.toBeInTheDocument();
  });
});
