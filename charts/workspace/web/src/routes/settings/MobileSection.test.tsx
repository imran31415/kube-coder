import { act, render, screen, waitFor, fireEvent } from '@testing-library/preact';
import { describe, expect, it, beforeEach, afterEach, vi } from 'vitest';
import type { ApiTokenResponse, PairingResponse } from '../../api/mobile';
import { toasts } from '../../store/ui';

let getToken: () => Promise<ApiTokenResponse>;
let pair: () => Promise<PairingResponse>;
const regenerated: number[] = [];
const copied: string[] = [];

vi.mock('../../api/mobile', async (orig) => ({
  ...(await orig<typeof import('../../api/mobile')>()),
  getApiToken: () => getToken(),
  createPairing: () => pair(),
  regenerateApiToken: () => {
    regenerated.push(1);
    return Promise.resolve({ token: 'tok-NEW-9999' });
  },
}));

import { MobileSection } from './MobileSection';

describe('MobileSection', () => {
  beforeEach(() => {
    getToken = () => Promise.resolve({ token: 'tok-SECRET-1234' });
    pair = () => Promise.resolve({ code: 'A'.repeat(31) + '-', expiresIn: 300 });
    toasts.value = [];
    regenerated.length = 0;
    copied.length = 0;
    // happy-dom has no window.confirm to spy on, so stub the global outright.
    vi.stubGlobal('confirm', vi.fn(() => true));
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: {
        writeText: (t: string) => {
          copied.push(t);
          return Promise.resolve();
        },
      },
    });
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    vi.useRealTimers();
  });

  it('opens the app with a one-time link carrying this host', async () => {
    const assign = vi.spyOn(window.location, 'assign').mockImplementation(() => {});
    render(<MobileSection />);
    fireEvent.click(screen.getByRole('button', { name: 'Open in app' }));
    await waitFor(() => expect(assign).toHaveBeenCalledTimes(1));
    expect(assign).toHaveBeenCalledWith(
      `kubecoder://connect?host=${encodeURIComponent(window.location.origin)}&code=${'A'.repeat(31)}-`);
    expect(screen.getByText(/Works once, expires in 5 minutes/)).toBeInTheDocument();
  });

  it('offers the manual way when the app did not open', async () => {
    vi.useFakeTimers();
    vi.spyOn(window.location, 'assign').mockImplementation(() => {});
    render(<MobileSection />);
    fireEvent.click(screen.getByRole('button', { name: 'Open in app' }));
    await act(async () => { await vi.advanceTimersByTimeAsync(1900); });
    expect(screen.queryByText(/Didn’t open\?/)).toBeNull();
    await act(async () => { await vi.advanceTimersByTimeAsync(200); });
    expect(screen.getByText('Didn’t open? Install the app, or use the host and token below.')).toBeInTheDocument();
  });

  it('says so in one line when no link could be made', async () => {
    const assign = vi.spyOn(window.location, 'assign').mockImplementation(() => {});
    pair = () => Promise.reject(new Error('HTTP 500'));
    render(<MobileSection />);
    fireEvent.click(screen.getByRole('button', { name: 'Open in app' }));
    await waitFor(() => expect(toasts.value.map((t) => t.message)).toEqual(["Couldn't create a link. Try again."]));
    expect(assign).not.toHaveBeenCalled();
    expect(screen.getByRole('button', { name: 'Open in app' })).toBeEnabled();
  });

  it('shows the workspace host and keeps the token masked until revealed', async () => {
    render(<MobileSection />);
    expect(screen.getByDisplayValue(window.location.origin)).toBeInTheDocument();
    // Wait for the token to load, then confirm it is NOT shown in the clear.
    await waitFor(() =>
      expect((screen.getByText('Reveal') as HTMLButtonElement).disabled).toBe(false),
    );
    expect(screen.queryByDisplayValue('tok-SECRET-1234')).not.toBeInTheDocument();
    fireEvent.click(screen.getByText('Reveal'));
    expect(screen.getByDisplayValue('tok-SECRET-1234')).toBeInTheDocument();
  });

  it('copies the token to the clipboard', async () => {
    render(<MobileSection />);
    await waitFor(() =>
      expect((screen.getByText('Reveal') as HTMLButtonElement).disabled).toBe(false),
    );
    const copyButtons = screen.getAllByText('Copy'); // [host, token]
    fireEvent.click(copyButtons[copyButtons.length - 1]);
    await waitFor(() => expect(copied).toContain('tok-SECRET-1234'));
  });

  it('regenerates the token on confirm and reveals the new one', async () => {
    render(<MobileSection />);
    await waitFor(() =>
      expect((screen.getByText('Regenerate token') as HTMLButtonElement).disabled).toBe(false),
    );
    fireEvent.click(screen.getByText('Regenerate token'));
    await waitFor(() => expect(regenerated).toEqual([1]));
    await waitFor(() => expect(screen.getByDisplayValue('tok-NEW-9999')).toBeInTheDocument());
  });

  it('shows Unavailable when the token cannot be fetched', async () => {
    getToken = () => Promise.reject(new Error('boom'));
    render(<MobileSection />);
    await waitFor(() => expect(screen.getByDisplayValue('Unavailable')).toBeInTheDocument());
    expect((screen.getByText('Reveal') as HTMLButtonElement).disabled).toBe(true);
  });
});
