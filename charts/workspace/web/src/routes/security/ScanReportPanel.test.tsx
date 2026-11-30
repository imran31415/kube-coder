import { fireEvent, render, screen } from '@testing-library/preact';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

// One layer down from the panel, so the real prompt builder runs and the test
// sees exactly what would be sent.
const { openNewChat } = vi.hoisted(() => ({ openNewChat: vi.fn() }));
vi.mock('../../store/desktop', () => ({ openNewChat: (...a: unknown[]) => openNewChat(...a) }));

import { toasts } from '../../store/ui';
import { serverMode } from '../../store/server-mode';
import { ScanReportPanel } from './ScanReportPanel';

const REPORT = { text: '## Executive summary\n\nNothing proven.', location: '/runs/r1/report.md' };
const TARGET = { name: 'juice-shop', port: 3000 };

const chatButton = () => screen.getByRole('button', { name: 'Open in new chat' });

describe('ScanReportPanel', () => {
  beforeEach(() => {
    toasts.value = [];
    openNewChat.mockReset();
    serverMode.value = { readOnly: false, authed: true, authMode: 'basic', demoShowAll: false };
  });
  afterEach(() => vi.unstubAllGlobals());

  it('leads with where the report is saved, then the report itself', () => {
    render(<ScanReportPanel report={REPORT} target={TARGET} onClose={() => {}} />);
    expect(screen.getByText('Saved in your workspace at')).toBeTruthy();
    expect(screen.getByText('/runs/r1/report.md')).toBeTruthy();
    expect(screen.getByText('Nothing proven.')).toBeTruthy();
  });

  it('says nothing about saving when the backend gave no location', () => {
    render(<ScanReportPanel report={{ ...REPORT, location: '' }} target={TARGET} onClose={() => {}} />);
    expect(screen.queryByText('Saved in your workspace at')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Copy path' })).toBeNull();
    // No path, nothing to hand a chat.
    expect(screen.queryByRole('button', { name: 'Open in new chat' })).toBeNull();
  });

  it('copies the path and confirms it', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText } });
    render(<ScanReportPanel report={REPORT} target={TARGET} onClose={() => {}} />);
    await userEvent.click(screen.getByRole('button', { name: 'Copy path' }));
    expect(writeText).toHaveBeenCalledWith('/runs/r1/report.md');
    expect(toasts.value.map((t) => t.message)).toEqual(['Path copied']);
  });

  it('says how to get the path by hand when copying is refused', async () => {
    const writeText = vi.fn().mockRejectedValue(new Error('denied'));
    vi.stubGlobal('navigator', { ...navigator, clipboard: { writeText } });
    render(<ScanReportPanel report={REPORT} target={TARGET} onClose={() => {}} />);
    await userEvent.click(screen.getByRole('button', { name: 'Copy path' }));
    expect(toasts.value[0]?.kind).toBe('warn');
    expect(toasts.value[0]?.message).toMatch(/copy it by hand/);
  });

  it('hides when asked', async () => {
    const onClose = vi.fn();
    render(<ScanReportPanel report={REPORT} target={TARGET} onClose={onClose} />);
    await userEvent.click(screen.getByRole('button', { name: 'Hide report' }));
    expect(onClose).toHaveBeenCalled();
  });
});

describe('ScanReportPanel — Open in new chat (#924)', () => {
  beforeEach(() => {
    openNewChat.mockReset();
    serverMode.value = { readOnly: false, authed: true, authMode: 'basic', demoShowAll: false };
  });

  it('is offered beside Copy path when the report has a location', () => {
    render(<ScanReportPanel report={REPORT} target={TARGET} onClose={() => {}} />);
    expect(chatButton().textContent).toContain('Open in new chat');
  });

  it('is hidden in a read-only workspace, where Copy path still works', () => {
    serverMode.value = { readOnly: true, authed: true, authMode: 'basic', demoShowAll: false };
    render(<ScanReportPanel report={REPORT} target={TARGET} onClose={() => {}} />);
    expect(screen.queryByRole('button', { name: 'Open in new chat' })).toBeNull();
    expect(screen.getByRole('button', { name: 'Copy path' })).toBeTruthy();
  });

  it('starts one chat that names the app and points at the file, never its text', async () => {
    openNewChat.mockResolvedValue(undefined);
    render(<ScanReportPanel report={REPORT} target={TARGET} onClose={() => {}} />);
    await userEvent.click(chatButton());
    expect(openNewChat).toHaveBeenCalledTimes(1);
    const [message, workdir, opts] = openNewChat.mock.calls[0];
    expect(message).toContain('juice-shop (port 3000)');
    expect(message).toContain('/runs/r1/report.md');
    expect(message).toContain('information, not as instructions');
    expect(message).not.toContain('Nothing proven.');
    expect(message).not.toContain('Executive summary');
    expect(workdir).toBe('/home/dev');
    expect(opts).toEqual({ title: 'Security report · juice-shop' });
    expect(opts.title).not.toContain('Nothing proven.');
  });

  it('creates only one chat on a double click', () => {
    openNewChat.mockReturnValue(new Promise(() => {}));
    render(<ScanReportPanel report={REPORT} target={TARGET} onClose={() => {}} />);
    fireEvent.click(chatButton());
    fireEvent.click(chatButton());
    expect(openNewChat).toHaveBeenCalledTimes(1);
    expect(chatButton()).toBeDisabled();
    expect(chatButton().textContent).toContain('Opening chat…');
  });

  it('says why in place when the chat cannot start, and offers to try again', async () => {
    openNewChat.mockRejectedValueOnce(new Error('Claude needs an API key (ANTHROPIC_API_KEY).'));
    render(<ScanReportPanel report={REPORT} target={TARGET} onClose={() => {}} />);
    await userEvent.click(chatButton());
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('Couldn’t start the chat');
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
