import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/preact';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { AgentConnectPoll, SubscriptionsView } from '../../api/subscriptions';

// Antigravity in Settings → Providers (#958): the Gemini key row, the Google
// sign-in flow, and how-to-sign-out instructions (agy has no headless logout).

const api = vi.hoisted(() => ({
  save: vi.fn(),
  del: vi.fn(),
  start: vi.fn(),
  code: vi.fn(),
  poll: vi.fn(),
  cancel: vi.fn(),
  keys: {} as Record<string, { set: boolean; hint: string }>,
  subs: null as unknown,
}));

vi.mock('../../api/providerKeys', () => ({
  listProviderKeys: async () => ({ providers: api.keys }),
  setProviderKey: api.save,
  deleteProviderKey: api.del,
}));
vi.mock('../../api/subscriptions', () => ({
  getSubscriptions: async () => ({ subscriptions: api.subs, claude_ready: true }),
  logoutSubscription: vi.fn(),
  startAntigravityConnect: api.start,
  submitAntigravityConnectCode: api.code,
  pollAntigravityConnect: api.poll,
  cancelAntigravityConnect: api.cancel,
}));
vi.mock('../../api/hypervisor', () => ({
  getHypervisorConfig: async () => ({ authHelp: {} }),
}));

import { ProviderKeysSection } from './ProviderKeysSection';

function subs(antigravity: SubscriptionsView['antigravity']): SubscriptionsView {
  return {
    claude: { logged_in: true, kind: 'subscription', plan: 'max' },
    codex: { logged_in: false, available: false },
    antigravity,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  api.keys = {};
  api.subs = subs({ logged_in: false, available: true, kind: 'google', api_key: false, can_logout: false });
  api.save.mockResolvedValue({ ok: true });
  api.del.mockResolvedValue({ ok: true });
  api.start.mockResolvedValue({ url: 'https://accounts.google.com/o/oauth2/auth?x=1', in_progress: true });
  api.code.mockResolvedValue({ ok: true });
  api.cancel.mockResolvedValue({ ok: true });
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe('Gemini API key row', () => {
  it('saves GEMINI_API_KEY through the provider-key API', async () => {
    render(<ProviderKeysSection />);
    const input = screen.getByLabelText('Gemini (Antigravity) API key');
    fireEvent.input(input, { target: { value: 'gem-test-key' } });
    const row = input.closest('.settings-row') as HTMLElement;
    fireEvent.click(within(row).getByRole('button', { name: /Save/ }));
    await waitFor(() => expect(api.save).toHaveBeenCalledWith('GEMINI_API_KEY', 'gem-test-key'));
  });

  it('clears a saved Gemini key', async () => {
    api.keys = { GEMINI_API_KEY: { set: true, hint: '…abcd' } };
    render(<ProviderKeysSection />);
    const input = screen.getByLabelText('Gemini (Antigravity) API key');
    const row = input.closest('.settings-row') as HTMLElement;
    fireEvent.click(await within(row).findByRole('button', { name: 'Clear' }));
    await waitFor(() => expect(api.del).toHaveBeenCalledWith('GEMINI_API_KEY'));
  });
});

describe('Antigravity card', () => {
  it('is hidden when agy is not installed', async () => {
    api.subs = subs({ logged_in: false, available: false });
    render(<ProviderKeysSection />);
    await screen.findByText('Claude');
    expect(screen.queryByText('Antigravity')).toBeNull();
  });

  it('walks Google sign-in: start → paste code → poll connected', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const connected: AgentConnectPoll = {
      connected: true,
      in_progress: false,
      subscriptions: subs({ logged_in: true, available: true, kind: 'google' }),
    };
    api.poll.mockResolvedValue(connected);
    render(<ProviderKeysSection />);
    expect(await screen.findByText('Antigravity')).toBeTruthy();
    expect(screen.getByText('not signed in')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Sign in with Google' }));
    const link = (await screen.findByText(/Open Google to sign in/)).closest('a')!;
    expect(link.getAttribute('href')).toContain('accounts.google.com');
    expect(api.start).toHaveBeenCalledTimes(1);

    // The server takes either the code or the URL of the page it was shown on.
    fireEvent.input(screen.getByPlaceholderText('Paste code or URL'), {
      target: { value: ' https://antigravity.google/auth?code=4/abc ' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Connect' }));
    await waitFor(() =>
      expect(api.code).toHaveBeenCalledWith('https://antigravity.google/auth?code=4/abc'),
    );

    // The connected subscription view is re-fetched for the card.
    api.subs = subs({ logged_in: true, available: true, kind: 'google' });
    await vi.advanceTimersByTimeAsync(2000);
    await waitFor(() => expect(api.poll).toHaveBeenCalled());
    expect(await screen.findByText('Google · signed in')).toBeTruthy();
  });

  it('shows how to sign out instead of a Log out button when Google is connected', async () => {
    api.subs = subs({ logged_in: true, available: true, kind: 'google', can_logout: false });
    render(<ProviderKeysSection />);
    expect(await screen.findByText('Google · signed in')).toBeTruthy();
    expect(screen.getByText('How to sign out of Google')).toBeTruthy();
    const row = screen.getByText('Antigravity').closest('.settings-sub-row') as HTMLElement;
    expect(within(row).getByText('/logout')).toBeTruthy();
    expect(within(row).queryByRole('button', { name: 'Log out' })).toBeNull();
    expect(within(row).queryByRole('button', { name: 'Sign in with Google' })).toBeNull();
  });

  it('marks the API key in use and removes it from the card', async () => {
    api.subs = subs({ logged_in: false, available: true, kind: 'google', api_key: true });
    render(<ProviderKeysSection />);
    expect(await screen.findByText('API key in use')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Remove Gemini key' }));
    await waitFor(() => expect(api.del).toHaveBeenCalledWith('GEMINI_API_KEY'));
  });
});
