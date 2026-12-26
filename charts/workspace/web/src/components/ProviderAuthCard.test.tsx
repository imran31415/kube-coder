import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/preact';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ProviderAuthBadge, ProviderAuthCard } from './ProviderAuthCard';
import { _resetProviderAuth, markSignedIn } from '../store/providerAuth';
import type { ProviderAuth } from '../util/providerAuth';

// #1142: when a provider refuses a run for want of a sign-in, the card names
// it, opens its own fix in place, and turns into Retry once it is signed in.

const claude: ProviderAuth = {
  provider: 'claude', label: 'Claude', reason: 'expired', fixable_in: 'settings',
  connect: 'claude', key_var: 'ANTHROPIC_API_KEY', help: 'Connect Claude below.', at: 100,
};
const openrouter: ProviderAuth = {
  provider: 'opencode-openrouter', label: 'OpenRouter', reason: 'invalid_key',
  fixable_in: 'settings', key_var: 'OPENROUTER_API_KEY', at: 100,
};
const codex: ProviderAuth = {
  provider: 'codex', label: 'Codex', reason: 'signed_out', fixable_in: 'terminal',
  command: 'codex login --device-auth', help: 'Open the workspace terminal and run codex login.', at: 100,
};
const harness: ProviderAuth = {
  provider: 'kc-harness', label: 'Opensource GPU', reason: 'invalid_key', fixable_in: 'admin', at: 100,
};

const json = (body: unknown) =>
  new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } });
let fetchMock: ReturnType<typeof vi.fn>;

beforeEach(() => {
  _resetProviderAuth();
  fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.includes('/api/subscriptions')) {
      return json({ subscriptions: { claude: { logged_in: false }, codex: { logged_in: false } }, claude_ready: false });
    }
    if (url.includes('/api/provider-keys')) return json({ ok: true, providers: {} });
    return json({});
  });
  vi.stubGlobal('fetch', fetchMock);
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  _resetProviderAuth();
});

describe('ProviderAuthCard (#1142)', () => {
  it('names the provider and why, with its sign-in one tap away', async () => {
    render(<ProviderAuthCard auth={claude} />);
    expect(screen.getByText('Claude needs you to sign in again (your subscription login expired).')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Sign in to Claude' }));
    // In place: the Claude connect flow opens in a dialog on this page (its
    // module loads on first open, so wait for it).
    expect(await screen.findByRole('dialog')).toBeTruthy();
    expect(screen.getByRole('button', { name: /Connect Claude account/ })).toBeTruthy();
  });

  it('offers an API key instead, with its field focused', async () => {
    render(<ProviderAuthCard auth={claude} />);
    fireEvent.click(screen.getByRole('button', { name: 'Use an API key instead' }));
    const field = await screen.findByLabelText('Anthropic API key');
    await waitFor(() => expect(document.activeElement).toBe(field));
  });

  it('lands a key provider on its key field, and a saved key resolves the card', async () => {
    const onRetry = vi.fn();
    render(<ProviderAuthCard auth={openrouter} onRetry={onRetry} />);
    fireEvent.click(screen.getByRole('button', { name: 'Add OpenRouter API key' }));
    const field = (await screen.findByLabelText('OpenRouter API key')) as HTMLInputElement;
    await waitFor(() => expect(document.activeElement).toBe(field));
    fireEvent.input(field, { target: { value: 'sk-or-new' } });
    fireEvent.click(screen.getByRole('button', { name: /Save key/ }));
    await screen.findByText('OpenRouter is signed in.');
    const save = fetchMock.mock.calls.find(([u, init]) => String(u).includes('/api/provider-keys') && init?.method === 'POST');
    expect(JSON.parse(String(save![1].body))).toEqual({ provider: 'OPENROUTER_API_KEY', key: 'sk-or-new' });
    expect(onRetry).not.toHaveBeenCalled(); // never on its own
    fireEvent.click(screen.getByRole('button', { name: /Retry/ }));
    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  it('gives a terminal-only provider its exact command, a Copy and a terminal', async () => {
    const writeText = vi.fn(async () => undefined);
    vi.stubGlobal('navigator', { clipboard: { writeText } });
    const open = vi.spyOn(window, 'open').mockImplementation(() => null);
    render(<ProviderAuthCard auth={codex} />);
    expect(screen.getByText('codex login --device-auth')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Copy command' }));
    await waitFor(() => expect(writeText).toHaveBeenCalledWith('codex login --device-auth'));
    fireEvent.click(screen.getByRole('button', { name: /Open terminal/ }));
    expect(String(open.mock.calls[0][0])).toContain('/terminal/');
    open.mockRestore();
  });

  it('says plainly when only an administrator can fix it', () => {
    render(<ProviderAuthCard auth={harness} />);
    expect(screen.getByText(/Only the workspace administrator can fix/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: /Sign in/ })).toBeNull();
  });

  it('deep-links Settings with the provider pre-selected', () => {
    render(<ProviderAuthCard auth={openrouter} />);
    const link = screen.getByRole('link', { name: 'Provider settings' });
    expect(link.getAttribute('href')).toContain('/settings/providers?provider=OPENROUTER_API_KEY#providers');
  });

  it('one sign-in clears every card and badge for that provider, and no other', () => {
    render(
      <div>
        <ProviderAuthCard auth={claude} />
        <ProviderAuthCard auth={{ ...claude, at: 150 }} />
        <ProviderAuthBadge auth={claude} />
        <ProviderAuthCard auth={codex} />
      </div>,
    );
    expect(screen.getByText('Sign in to Claude', { selector: '.pac-badge' })).toBeTruthy();
    fireEvent.click(screen.getAllByRole('button', { name: "I've signed in" })[0]);
    expect(screen.getAllByText('Claude is signed in.')).toHaveLength(2);
    expect(screen.getByText('Signed in · retry')).toBeTruthy();
    expect(screen.getByText("Codex isn't signed in, so it can't run.")).toBeTruthy();
  });

  it('a failure after the sign-in is a new one', () => {
    markSignedIn(claude);
    render(<ProviderAuthCard auth={{ ...claude, at: Date.now() / 1000 + 3600 }} />);
    expect(screen.getByRole('button', { name: 'Sign in to Claude' })).toBeTruthy();
  });

  it('retries by itself only when the box is ticked', async () => {
    const onRetry = vi.fn();
    render(<ProviderAuthCard auth={codex} onRetry={onRetry} />);
    fireEvent.click(screen.getByLabelText('Retry automatically after I sign in'));
    act(() => markSignedIn(codex));
    await waitFor(() => expect(onRetry).toHaveBeenCalledTimes(1));
  });

  it('resolves when the provider flips to signed in elsewhere (terminal login)', async () => {
    vi.useFakeTimers();
    let loggedIn = false;
    fetchMock.mockImplementation(async (input: RequestInfo | URL) => {
      if (String(input).includes('/api/subscriptions')) {
        return json({ subscriptions: { claude: { logged_in: false }, codex: { logged_in: loggedIn } }, claude_ready: false });
      }
      return json({});
    });
    render(<ProviderAuthCard auth={codex} />);
    await act(async () => { await vi.advanceTimersByTimeAsync(10); });
    loggedIn = true;
    await act(async () => { await vi.advanceTimersByTimeAsync(4100); });
    vi.useRealTimers();
    await screen.findByText('Codex is signed in.');
  });
});
