import { render, screen, fireEvent, waitFor, cleanup } from '@testing-library/preact';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { PublishPanel } from './PublishPanel';
import { getPublish, publishAction, type PublishStatus } from '../../api/publish';
import { ApiError } from '../../api/client';
import { getPull } from '../../api/pulls';
import { mkPull } from '../../test/pulls';

vi.mock('../../api/publish', async importOriginal => ({
  ...await importOriginal<typeof import('../../api/publish')>(),
  getPublish: vi.fn(), publishAction: vi.fn(), getPublishDiff: vi.fn(),
}));
vi.mock('../../api/pulls', async importOriginal => ({
  ...await importOriginal<typeof import('../../api/pulls')>(),
  getPull: vi.fn(),
}));
function prepared(): PublishStatus {
  return { supported: true, eligibility: { can_prepare: true, can_publish: true, reason: null },
    preparing: null, preparation_error: null, operation: null, pr: null,
    preparation: { id: 'prep-1', fingerprint: 'fingerprint', draft_revision: 1, title: 'Fix app', body: 'Summary', draft: false,
      summary_status: 'ready', author: { name: 'Developer', email: 'dev@example.test' }, checks: { state: 'unknown' },
      files: [{ path: 'app.ts', added: 1, deleted: 0, binary: false }],
      destination: { head_repo: 'me/app', head_branch: 'kc/change', base_repo: 'team/app', base_branch: 'develop', identity: 'personal:1' } } };
}
beforeEach(() => {
  vi.mocked(getPublish).mockReset(); vi.mocked(publishAction).mockReset();
  vi.mocked(getPull).mockReset().mockResolvedValue(mkPull({ number: 7, url: 'https://github.com/team/app/pull/7' }));
});
afterEach(() => { cleanup(); vi.useRealTimers(); });

describe('Build publication', () => {
  it('hides publishing on an older server', async () => {
    vi.mocked(getPublish).mockRejectedValue(new ApiError('Not found', 404, {}));
    const { container } = render(<PublishPanel taskId="t1" />);
    await waitFor(() => expect(getPublish).toHaveBeenCalled());
    expect(container.textContent).toBe('');
  });

  it('saves edits before publishing and suppresses double taps', async () => {
    const s = prepared();
    vi.mocked(getPublish).mockResolvedValue(s);
    let finish: (v: PublishStatus) => void = () => {};
    vi.mocked(publishAction).mockImplementation(async (_id, action) => {
      if (action === 'draft') return { ...s, preparation: { ...s.preparation!, title: 'My title', draft_revision: 2 } };
      return new Promise(resolve => { finish = resolve; });
    });
    render(<PublishPanel taskId="t1" />);
    await screen.findByLabelText('PR title');
    fireEvent.input(screen.getByLabelText('PR title'), { target: { value: 'My title' } });
    fireEvent.click(screen.getByText('Push & Open PR'));
    fireEvent.click(screen.getByText('Push & Open PR'));
    await waitFor(() => expect(publishAction).toHaveBeenCalledTimes(2));
    expect(vi.mocked(publishAction).mock.calls[0][1]).toBe('draft');
    expect(vi.mocked(publishAction).mock.calls[1][2]).toMatchObject({ preparation_id: 'prep-1', draft_revision: 2, fingerprint: 'fingerprint' });
    finish({ ...s, operation: { id: 'pub-1', stage: 'pushing' } });
    await screen.findByText('Publishing…');
    expect(screen.getByText('Publishing…')).toBeDisabled();
  });

  it('keeps user text when saving loses connection', async () => {
    vi.mocked(getPublish).mockResolvedValue(prepared());
    vi.mocked(publishAction).mockRejectedValue(new Error('Connection lost'));
    render(<PublishPanel taskId="t1" />);
    await screen.findByLabelText('PR title');
    fireEvent.input(screen.getByLabelText('PR title'), { target: { value: 'Keep my edit' } });
    fireEvent.click(screen.getByText('Save description'));
    await screen.findByText('Connection lost');
    expect(screen.getByLabelText('PR title')).toHaveValue('Keep my edit');
  });

  it('does not put an old Build response into a newly selected Build', async () => {
    let old: (v: PublishStatus) => void = () => {};
    vi.mocked(getPublish).mockImplementation(id => id === 'old' ? new Promise(r => { old = r; }) : Promise.resolve(prepared()));
    const { rerender } = render(<PublishPanel taskId="old" />);
    rerender(<PublishPanel taskId="new" />);
    await screen.findByLabelText('PR title');
    const stale = prepared(); stale.preparation!.title = 'Wrong Build';
    old(stale);
    await Promise.resolve();
    expect(screen.getByLabelText('PR title')).toHaveValue('Fix app');
  });

  it('offers updates to the existing PR after a fresh review', async () => {
    const s = prepared();
    s.operation = { id: 'pub-old', preparation_id: 'prep-old', stage: 'published' };
    s.pr = { number: 7, url: 'https://github.com/team/app/pull/7', state: 'open', draft: false, head_sha: 'sha' };
    vi.mocked(getPublish).mockResolvedValue(s);
    render(<PublishPanel taskId="t1" />);
    expect(await screen.findByText('Push updates')).toBeEnabled();
    // The PR is shown live (label and checks), not as a link with a stale state.
    expect(await screen.findByText('Ready')).toBeInTheDocument();
    expect(getPull).toHaveBeenCalledWith('team/app', 7, false);
    expect(screen.getByRole('link', { name: /Open on GitHub/ })).toHaveAttribute('href', s.pr.url);
    expect(screen.getByText(/Tests: unknown/)).toBeInTheDocument();
  });

  it('has nothing left to press once this review is published, and one link to the PR', async () => {
    const s = prepared();
    s.operation = { id: 'pub-done', preparation_id: s.preparation!.id, stage: 'published' };
    s.pr = { number: 7, url: 'https://github.com/team/app/pull/7', state: 'open', draft: false, head_sha: 'sha' };
    vi.mocked(getPublish).mockResolvedValue(s);
    render(<PublishPanel taskId="t1" />);
    expect(await screen.findByRole('link', { name: /Open on GitHub/ })).toHaveAttribute('href', s.pr.url);
    expect(screen.getAllByRole('link')).toHaveLength(1);
    expect(screen.queryByText('Push updates')).not.toBeInTheDocument();
  });

  it('shows failing check tail and explicit override action when verifying fails (#952)', async () => {
    const s = prepared();
    s.operation = {
      id: 'pub-fail',
      preparation_id: s.preparation!.id,
      stage: 'failed',
      error: { code: 'checks_failed', message: 'Required checks failed: unit.' },
      checks: {
        state: 'failed',
        revision_match: true,
        results: [
          { name: 'unit', status: 'failed', exit_code: 1, timed_out: false, tail: 'FAIL src/app.test.ts' },
        ],
      },
    };
    vi.mocked(getPublish).mockResolvedValue(s);
    vi.mocked(publishAction).mockResolvedValue({ ...s, operation: { id: 'pub-over', stage: 'pushing' } });
    render(<PublishPanel taskId="t1" />);
    expect(await screen.findByText('FAIL src/app.test.ts')).toBeInTheDocument();
    fireEvent.click(screen.getByText('Override checks & publish'));
    await waitFor(() => expect(publishAction).toHaveBeenCalledTimes(1));
    expect(vi.mocked(publishAction).mock.calls[0][2]).toMatchObject({ override_checks: true });
  });

  it('lists severity-2+ entropy findings, drops residue files, and gates publish on severity-3 ack (#953)', async () => {
    const s = prepared();
    s.preparation!.entropy_audit = {
      max_severity: 3,
      scores: { test_weakening: 3, file_residue: 2, dependency_churn: 0, workflow: 0, docs_drift: 0, code_residue: 0 },
      findings: [
        { category: 'test_weakening', severity: 3, path: 'src/app.test.ts', summary: 'Test skip/only added in src/app.test.ts: it.skip', excludable: false },
        { category: 'file_residue', severity: 2, path: 'debug.log', summary: 'Stray file debug.log (matches residue pattern)', excludable: true },
      ],
      test_weakening: true,
      unsafe: true,
      acknowledged: false,
    };
    vi.mocked(getPublish).mockResolvedValue(s);
    vi.mocked(publishAction).mockResolvedValue(s);
    render(<PublishPanel taskId="t1" />);

    expect(await screen.findByText(/Stray file debug\.log/)).toBeInTheDocument();
    const pushBtn = screen.getByRole('button', { name: 'Push & Open PR' });
    expect(pushBtn).toBeDisabled();

    // Dropping a residue file calls the exclude endpoint.
    fireEvent.click(screen.getByRole('button', { name: 'Drop from snapshot' }));
    await waitFor(() => expect(publishAction).toHaveBeenCalledWith('t1', 'exclude', { path: 'debug.log' }));

    // Acknowledging test weakening enables Push & Open PR and sends acknowledge_entropy: true.
    fireEvent.click(screen.getByLabelText(/Acknowledge severity-3 test weakening/));
    expect(pushBtn).toBeEnabled();
    fireEvent.click(pushBtn);
    await waitFor(() => expect(publishAction).toHaveBeenCalledTimes(2));
    expect(vi.mocked(publishAction).mock.calls[1][2]).toMatchObject({ acknowledge_entropy: true });
  });
});
