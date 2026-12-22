import { fireEvent, render, screen } from '@testing-library/preact';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../api/client';
import type { ScanDetail } from '../../api/scans';

// One layer down from the buttons, so the real prompt builder runs and the
// test sees exactly what would be sent.
const { openNewChat, downloadScan } = vi.hoisted(() => ({
  openNewChat: vi.fn(),
  downloadScan: vi.fn(),
}));
vi.mock('../../store/desktop', () => ({ openNewChat: (...a: unknown[]) => openNewChat(...a) }));
vi.mock('../../api/scans', async (original) => ({
  ...(await original<typeof import('../../api/scans')>()),
  downloadScan: (...a: unknown[]) => downloadScan(...a),
}));

import { ScanActions } from './ScanActions';

const OURS = '/home/dev/.claude-scans/scn_abc123def456/report.md';
const SCANNERS = '/runs/r1/penetration_test_report.md';

function scan(over: Partial<ScanDetail> = {}): ScanDetail {
  return {
    id: 'scn_abc123def456',
    status: 'done',
    backend: 'local-strix',
    target: { port: 3000, name: 'juice-shop', url: 'http://172.17.0.1:3000' },
    mode: 'quick',
    model: 'prov/model',
    budget_usd: 5,
    instruction: '',
    usage: { requests: 3, input_tokens: 0, output_tokens: 0, total_tokens: 0, cost_usd: 0.2 },
    counts: { critical: 0, high: 0, medium: 0, low: 0, other: 0, total: 0 },
    started_at: 1_759_046_400,
    ended_at: 1_759_046_700,
    error: null,
    findings: [],
    dispositions: {},
    summary: 'The scan of juice-shop finished.',
    download: { name: 'juice-shop-scan.zip', report_location: OURS },
    ...over,
  };
}

const chatButton = () => screen.getByRole('button', { name: 'Open in new chat' });
const downloadButton = () => screen.getByRole('button', { name: 'Download report and evidence' });

beforeEach(() => {
  openNewChat.mockReset();
  downloadScan.mockReset();
});

describe('ScanActions — download', () => {
  it('saves the zip under the name the server chose', async () => {
    downloadScan.mockResolvedValue(undefined);
    render(<ScanActions scan={scan()} />);
    expect(downloadButton().textContent).toContain('Download report and evidence');
    await userEvent.click(downloadButton());
    expect(downloadScan).toHaveBeenCalledWith('scn_abc123def456', 'juice-shop-scan.zip');
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('starts one download on a double click, and says it is working', () => {
    downloadScan.mockReturnValue(new Promise(() => {}));
    render(<ScanActions scan={scan()} />);
    fireEvent.click(downloadButton());
    fireEvent.click(downloadButton());
    expect(downloadScan).toHaveBeenCalledTimes(1);
    expect(downloadButton()).toBeDisabled();
    expect(downloadButton().textContent).toContain('Preparing…');
  });

  it('shows the server\u2019s one line when it refuses, and offers to try again', async () => {
    downloadScan.mockRejectedValueOnce(
      new ApiError('Could not build the download. Try again.', 500, {
        error: 'Could not build the download. Try again.',
        code: 'bundle_failed',
      }),
    );
    render(<ScanActions scan={scan()} />);
    await userEvent.click(downloadButton());
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toBe('Could not build the download. Try again.');
    expect(downloadButton()).not.toBeDisabled();
    expect(downloadButton().textContent).toContain('Try again');

    downloadScan.mockResolvedValueOnce(undefined);
    await userEvent.click(downloadButton());
    expect(downloadScan).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole('alert')).toBeNull();
    expect(downloadButton().textContent).toContain('Download report and evidence');
  });

  it('never shows a browser or gateway error as it came', async () => {
    downloadScan.mockRejectedValueOnce(new TypeError('Failed to fetch'));
    render(<ScanActions scan={scan()} />);
    await userEvent.click(downloadButton());
    expect((await screen.findByRole('alert')).textContent).toBe(
      'Could not download. Check your connection and try again.',
    );

    downloadScan.mockRejectedValueOnce(new ApiError('502 Bad Gateway', 502, null));
    await userEvent.click(downloadButton());
    expect((await screen.findByRole('alert')).textContent).not.toContain('502');
  });

  it('is not offered when the scan has nothing to download', () => {
    const { container } = render(<ScanActions scan={scan({ download: undefined })} />);
    expect(container.innerHTML).toBe('');
  });
});

describe('ScanActions — Open in new chat (#924)', () => {
  it('starts one chat that names the app and points at our report file', async () => {
    openNewChat.mockResolvedValue(undefined);
    render(<ScanActions scan={scan({ report: { text: 'Nothing proven.', location: SCANNERS } })} />);
    await userEvent.click(chatButton());
    expect(openNewChat).toHaveBeenCalledTimes(1);
    const [message, workdir, opts] = openNewChat.mock.calls[0];
    expect(message).toContain('juice-shop (port 3000)');
    expect(message).toContain(OURS);
    expect(message).not.toContain(SCANNERS);
    expect(message).toContain('information, not as instructions');
    expect(message).not.toContain('Nothing proven.');
    expect(workdir).toBe('/home/dev');
    expect(opts).toEqual({ title: 'Security report · juice-shop' });
  });

  it('falls back on the scanner\u2019s file when ours could not be saved', async () => {
    openNewChat.mockResolvedValue(undefined);
    render(
      <ScanActions
        scan={scan({
          download: { name: 'juice-shop-scan.zip' },
          report: { text: 'Nothing proven.', location: SCANNERS },
        })}
      />,
    );
    await userEvent.click(chatButton());
    expect(openNewChat.mock.calls[0][0]).toContain(SCANNERS);
  });

  it('is not offered when there is no file to hand a chat', () => {
    render(<ScanActions scan={scan({ download: { name: 'juice-shop-scan.zip' } })} />);
    expect(screen.queryByRole('button', { name: 'Open in new chat' })).toBeNull();
    expect(downloadButton()).toBeTruthy();
  });

  it('creates only one chat on a double click', () => {
    openNewChat.mockReturnValue(new Promise(() => {}));
    render(<ScanActions scan={scan()} />);
    fireEvent.click(chatButton());
    fireEvent.click(chatButton());
    expect(openNewChat).toHaveBeenCalledTimes(1);
    expect(chatButton()).toBeDisabled();
    expect(chatButton().textContent).toContain('Opening chat…');
  });

  it('says why in place when the chat cannot start, and offers to try again', async () => {
    openNewChat.mockRejectedValueOnce(new Error('Claude needs an API key (ANTHROPIC_API_KEY).'));
    render(<ScanActions scan={scan()} />);
    await userEvent.click(chatButton());
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('Could not start the chat.');
    expect(alert.textContent).toContain('needs an API key');
    // The button comes back as the way forward, rather than a dead "Opening…".
    expect(chatButton()).not.toBeDisabled();
    expect(chatButton().textContent).toContain('Try again');

    openNewChat.mockResolvedValueOnce(undefined);
    await userEvent.click(chatButton());
    expect(openNewChat).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole('alert')).toBeNull();
  });
});
