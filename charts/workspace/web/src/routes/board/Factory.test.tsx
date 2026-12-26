import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/preact';
import { matchRoute, visibleNavGroups } from '../../store/router';
import { parseBoardRunPath } from './runLinks';
import { ReviewPanel } from './ReviewPanel';
import { BoardRoute } from './index';
import {
  boards,
  boardMetrics,
  reviewGroups,
  reviewBoardId,
  selectedBoardId,
  _resetBoardsForTest,
} from '../../store/boards';
import { serverMode } from '../../store/server-mode';
import type { Board, StagedRecord } from '../../api/boards';
import { getPull } from '../../api/pulls';
import { mkCheck, mkPull } from '../../test/pulls';

vi.mock('../../api/pulls', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/pulls')>()),
  getPull: vi.fn(),
}));

const realFetch = globalThis.fetch;

function mkBoard(over: Partial<Board> = {}): Board {
  return {
    id: 'gh-factory',
    vendor: 'github',
    display_name: 'acme/app',
    base_url: 'https://api.github.com',
    credential_ref: '@workspace-github',
    credential_set: true,
    ...over,
  };
}

function mkPrRecord(over: Partial<StagedRecord> = {}): StagedRecord {
  return {
    board_id: 'gh-factory',
    item_id: '101',
    item_key: '101',
    item_title: 'Fix auth timeout',
    item_url: 'https://github.com/acme/app/issues/101',
    content_hash: 'hash-101',
    run_id: 'run-1-abcd',
    task_id: 'task-101',
    state: 'pending',
    disposition: 'completed',
    reason: 'Implemented fix and added test.',
    evidence: {},
    verification: {
      state: 'passed',
      source: 'repo',
      attempt: 1,
      max_retries: 2,
      first_pass: true,
      results: [{ name: 'pytest', kind: 'test', required: true, status: 'passed' }],
    },
    pr: {
      number: 42,
      url: 'https://github.com/acme/app/pull/42',
      repo: 'acme/app',
      state: 'open',
      draft: false,
      head_sha: 'abc1234567890',
      merged: false,
    },
    actions: [
      {
        id: 'act-1',
        action: 'comment',
        params: { body: 'Fixed in #42' },
        preview: 'Fixed in #42',
        writes: 1,
        state: 'pending',
      },
    ],
    pending_actions: [
      {
        id: 'act-1',
        action: 'comment',
        params: { body: 'Fixed in #42' },
        preview: 'Fixed in #42',
        writes: 1,
        state: 'pending',
      },
    ],
    open: true,
    decided_by: '',
    result: null,
    created_at: 1700000000,
    updated_at: 1700000000,
    ...over,
  };
}

const MERGE = 'Approve & Merge PR';

/** One card with an open PR on screen, and a server that keeps answering with
 *  it, so the panel's own refresh cannot take the card away mid-test.
 *  Returns the URLs of the writes the page sends. */
function showPrCard(): string[] {
  const groups = [{ disposition: 'completed', count: 1, open: 1, items: [mkPrRecord()] }];
  const posts: string[] = [];
  globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === 'POST') posts.push(String(input));
    return {
      ok: true,
      status: 200,
      headers: { get: () => 'application/json' },
      json: async () => ({ replayed: false, result: { ok: true }, groups, runs: [] }),
      text: async () => '{}',
    };
  }) as unknown as typeof fetch;
  boards.value = [mkBoard()];
  selectedBoardId.value = 'gh-factory';
  reviewBoardId.value = 'gh-factory';
  reviewGroups.value = groups as never;
  return posts;
}

/** Like showPrCard, for any records, keeping each write's body. */
function captureWrites(items: StagedRecord[]): { url: string; body: Record<string, unknown> }[] {
  const groups = [{ disposition: 'completed', count: items.length, open: items.length, items }];
  const writes: { url: string; body: Record<string, unknown> }[] = [];
  globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    if (init?.method === 'POST') {
      writes.push({ url: String(input), body: JSON.parse(String(init.body ?? '{}')) });
    }
    return {
      ok: true,
      status: 200,
      headers: { get: () => 'application/json' },
      json: async () => ({ replayed: false, result: { ok: true }, groups, runs: [] }),
      text: async () => '{}',
    };
  }) as unknown as typeof fetch;
  boards.value = [mkBoard()];
  selectedBoardId.value = 'gh-factory';
  reviewBoardId.value = 'gh-factory';
  reviewGroups.value = groups as never;
  return writes;
}

describe('Software Factory v1 UI (#1030, #1031, #1032)', () => {
  beforeEach(() => {
    _resetBoardsForTest();
    serverMode.value = {
      readOnly: false,
      authed: true,
      authMode: 'basic',
      demoShowAll: false,
    };
  });

  afterEach(() => {
    _resetBoardsForTest();
    globalThis.fetch = realFetch;
    vi.restoreAllMocks();
  });

  it('registers /factory alias and labels nav item Factory while preserving /board path', () => {
    expect(matchRoute('/factory').path).toBe('/factory');
    expect(matchRoute('/factory').title).toBe('Factory');
    expect(matchRoute('/board').title).toBe('Factory');
    expect(parseBoardRunPath('/factory/gh-factory/runs/run-1-abcd')).toEqual({
      boardId: 'gh-factory',
      runId: 'run-1-abcd',
    });

    const mission = visibleNavGroups({}).find((g) => g.id === 'mission');
    const boardNav = mission?.items.find((i) => i.path === '/board');
    expect(boardNav?.label).toBe('Factory');
  });

  it('shows verification badge, PR link, and sends merge_pr + pr_head_sha on Approve & Merge PR', async () => {
    const calls: { url: string; body: Record<string, unknown> }[] = [];
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (init?.method === 'POST' && init.body) {
        calls.push({ url, body: JSON.parse(String(init.body)) });
      }
      return {
        ok: true,
        status: 200,
        headers: { get: () => 'application/json' },
        json: async () => ({ replayed: false, result: { ok: true }, groups: [], runs: [] }),
        text: async () => '{}',
      };
    }) as unknown as typeof fetch;

    boards.value = [mkBoard()];
    selectedBoardId.value = 'gh-factory';
    reviewBoardId.value = 'gh-factory';
    reviewGroups.value = [{ disposition: 'completed', count: 1, open: 1, items: [mkPrRecord()] }];

    vi.mocked(getPull).mockResolvedValue(mkPull());
    render(<ReviewPanel />);
    expect(screen.getByTestId('review-verification').textContent).toContain('Checks passed (1st pass)');
    expect(screen.getByTestId('review-pr').textContent).toContain('PR #42');
    // The PR is read live, so the reviewer sees GitHub's checks here.
    expect(await screen.findByText('Ready')).toBeInTheDocument();

    const mergeBtn = screen.getByRole('button', { name: 'Approve & Merge PR' });
    fireEvent.click(mergeBtn);

    await waitFor(() => expect(calls.length).toBe(1));
    expect(calls[0].url).toContain('/staged/101/approve');
    expect(calls[0].body.merge_pr).toBe(true);
    expect(calls[0].body.pr_head_sha).toBe('abc1234567890');
    expect(calls[0].body.content_hash).toBe('hash-101');
  });

  it('asks before merging a PR whose checks are failing, and says why', async () => {
    const calls = showPrCard();
    vi.mocked(getPull).mockResolvedValue(
      mkPull({
        label: 'checks_failing',
        label_text: 'Checks failing',
        summary: '1 passed, 1 failed',
        checks: { items: [mkCheck('unit-tests', 'failed'), mkCheck('lint')] } as never,
      }),
    );
    render(<ReviewPanel />);
    await screen.findByText('Checks failing');
    fireEvent.click(screen.getByRole('button', { name: MERGE }));

    // Nothing is sent until the reviewer has read why this is not ready.
    const dialog = await screen.findByRole('alertdialog');
    expect(dialog.textContent).toContain('Merge anyway?');
    expect(dialog.textContent).toContain('Checks failing. 1 passed, 1 failed');
    expect(calls).toEqual([]);

    fireEvent.click(screen.getByRole('button', { name: 'Merge' }));
    await waitFor(() => expect(calls.length).toBe(1));
    expect(calls[0]).toContain('/staged/101/approve');
  });

  it('keeps sending merge_pr once GitHub says the PR is merged, so the server can finish', async () => {
    vi.mocked(getPull).mockResolvedValue(
      mkPull({ state: 'merged', label: 'merged', label_text: 'Merged', summary: '' }),
    );
    // The stored record still says open: it was merged on GitHub directly.
    const writes = captureWrites([mkPrRecord()]);

    render(<ReviewPanel />);
    await screen.findByText('Merged');
    // No "merge anyway?": there is nothing left to merge. The server sees the
    // PR is already merged, posts "Fixed in" and runs close-on-merge.
    fireEvent.click(screen.getByRole('button', { name: 'Approve · PR merged' }));
    await waitFor(() => expect(writes.length).toBe(1));
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
    expect(writes[0].url).toContain('/staged/101/approve');
    expect(writes[0].body.merge_pr).toBe(true);
    expect(writes[0].body.pr_head_sha).toBe('abc1234567890');
  });

  it('sends merge_pr for a merged PR on a record saved before repo and head_sha were stored', async () => {
    // The server reads such a PR's state from GitHub (repo from the URL) and
    // runs close-on-merge when it is merged; a plain approval never would.
    vi.mocked(getPull).mockResolvedValue(
      mkPull({ state: 'merged', label: 'merged', label_text: 'Merged', summary: '' }),
    );
    const old = mkPrRecord();
    old.pr = { number: 42, url: 'https://github.com/acme/app/pull/42', state: 'open', draft: false, merged: false } as never;
    const writes = captureWrites([old]);

    render(<ReviewPanel />);
    await screen.findByText('Merged');
    // Read live with the repo taken from the URL.
    expect(getPull).toHaveBeenCalledWith('acme/app', 42, false);
    fireEvent.click(screen.getByRole('button', { name: 'Approve · PR merged' }));
    await waitFor(() => expect(writes.length).toBe(1));
    expect(writes[0].body.merge_pr).toBe(true);
    expect(writes[0].body.pr_head_sha).toBe('');
  });

  it('can approve a PR merged on GitHub even with nothing staged', async () => {
    vi.mocked(getPull).mockResolvedValue(
      mkPull({ state: 'merged', label: 'merged', label_text: 'Merged', summary: '' }),
    );
    const writes = captureWrites([mkPrRecord({ actions: [], pending_actions: [] })]);

    render(<ReviewPanel />);
    await screen.findByText('Merged');
    const approve = screen.getByRole('button', { name: 'Approve · PR merged' });
    expect(approve).not.toBeDisabled();
    fireEvent.click(approve);
    await waitFor(() => expect(writes.length).toBe(1));
    expect(writes[0].body.merge_pr).toBe(true);
  });

  it('says when the PR was closed without merging, and asks before posting "Fixed in"', async () => {
    vi.mocked(getPull).mockResolvedValue(
      mkPull({ state: 'closed', label: 'closed', label_text: 'Closed', summary: '' }),
    );
    const writes = captureWrites([mkPrRecord()]);

    render(<ReviewPanel />);
    expect(
      await screen.findByText(/PR #42 was closed without merging/),
    ).toBeInTheDocument();
    // There is nothing to merge, so no Merge button.
    expect(screen.queryByRole('button', { name: MERGE })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Approve' }));
    const dialog = await screen.findByRole('alertdialog');
    expect(dialog.textContent).toContain('closed without merging');
    expect(writes).toEqual([]);

    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(writes).toEqual([]);

    fireEvent.click(screen.getByRole('button', { name: 'Approve' }));
    fireEvent.click(await screen.findByRole('button', { name: 'Approve anyway' }));
    await waitFor(() => expect(writes.length).toBe(1));
    expect(writes[0].body.merge_pr).toBeUndefined();
  });

  it('asks before merging when not every check could be read', async () => {
    const calls = showPrCard();
    vi.mocked(getPull).mockResolvedValue(
      mkPull({
        label: 'checks_unknown',
        label_text: 'Checks unknown',
        summary: '',
        checks: { items: [] } as never,
        error: { code: 'checks_denied', message: 'GitHub did not allow reading checks.', action: 'open' },
      }),
    );
    render(<ReviewPanel />);
    await screen.findByText('Checks unknown');
    fireEvent.click(screen.getByRole('button', { name: MERGE }));
    const dialog = await screen.findByRole('alertdialog');
    expect(dialog.textContent).toContain('Merge anyway?');
    expect(dialog.textContent).toContain('Checks unknown');
    expect(calls).toEqual([]);
  });

  it('keeps the Merge button when the live read fails', async () => {
    vi.mocked(getPull).mockRejectedValue(new Error('Failed to fetch'));
    showPrCard();

    render(<ReviewPanel />);
    expect(await screen.findByText('Could not load this pull request.')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: MERGE })).toBeInTheDocument();
  });

  it('renders Factory heading and throughput strip with honest null omission', async () => {
    const metricsPayload = {
      board_id: 'gh-factory',
      dispositions: {},
      decisions: { approved: 3 },
      decided: 4,
      approved: 3,
      approval_rate: 0.75,
      edited_before_approval: 0,
      open: 1,
      in_flight: 2,
      shipped: 3,
      verified_total: 4,
      verified_first_pass: 3,
      first_pass_check_rate: 0.75,
      prs_opened: 3,
      prs_merged: 2,
    };
    globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      const payload = url.endsWith('/metrics')
        ? metricsPayload
        : url.endsWith('/boards')
          ? { boards: [mkBoard()] }
          : { groups: [], runs: [], items: [], complete: true, truncation_reason: '' };
      return {
        ok: true,
        status: 200,
        headers: { get: () => 'application/json' },
        json: async () => payload,
        text: async () => JSON.stringify(payload),
      };
    }) as unknown as typeof fetch;

    boards.value = [mkBoard()];
    selectedBoardId.value = 'gh-factory';
    boardMetrics.value = metricsPayload;

    render(<BoardRoute />);
    expect(screen.getByRole('heading', { level: 1 }).textContent).toBe('Factory');
    const strip = screen.getByTestId('factory-throughput');
    expect(strip.textContent).toContain('In flight');
    expect(strip.textContent).toContain('Shipped (2 PRs)');
    expect(strip.textContent).toContain('75%');
    expect(strip.textContent).toContain('1st-pass checks');
  });

  it('shows source-issue close status when connector has no set_status action (#1083)', () => {
    boards.value = [mkBoard()];
    selectedBoardId.value = 'gh-factory';
    reviewBoardId.value = 'gh-factory';
    const rec = mkPrRecord();
    rec.open = false;
    rec.state = 'approved';
    rec.pending_actions = [];
    rec.pr = { ...rec.pr!, merged: true, state: 'merged' };
    rec.result = {
      ok: true,
      status: 'done',
      pr_merge: { ok: true, merged: true, number: 42 },
      item_close: {
        attempted: false,
        closed: false,
        skipped_reason: 'no_set_status',
        message: 'PR merged — source issue was not closed because this connector has no set_status action.',
      },
    };
    reviewGroups.value = [{ disposition: 'completed', count: 1, open: 0, items: [rec] }];

    render(<ReviewPanel />);
    expect(screen.getByTestId('review-item-close').textContent).toContain(
      'source issue was not closed',
    );
  });

  it('shows source-issue closed indicator when merge closed the issue (#1083)', () => {
    boards.value = [mkBoard()];
    selectedBoardId.value = 'gh-factory';
    reviewBoardId.value = 'gh-factory';
    const rec = mkPrRecord();
    rec.open = false;
    rec.state = 'approved';
    rec.pending_actions = [];
    rec.pr = { ...rec.pr!, merged: true, state: 'merged' };
    rec.result = {
      ok: true,
      status: 'done',
      pr_merge: { ok: true, merged: true, number: 42 },
      item_close: {
        attempted: true,
        closed: true,
        action: 'set_status',
        message: 'Source issue closed.',
      },
    };
    reviewGroups.value = [{ disposition: 'completed', count: 1, open: 0, items: [rec] }];

    render(<ReviewPanel />);
    expect(screen.getByTestId('review-item-close').textContent).toContain(
      'source issue closed',
    );
  });
});
