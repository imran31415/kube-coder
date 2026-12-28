import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/preact';
import { UsageRoute } from './index';
import { getUsageLimits } from '../../api/usage';
import { loadUsage, refreshBlockedUntil, resetUsageStore, usageError, usageLimits } from '../../store/usage';
import { mkProvider, mkUsage, mkWindow } from '../../test/usage';

vi.mock('../../api/usage', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../api/usage')>()),
  getUsageLimits: vi.fn(),
}));

// Fixed once, so two answers built from allStates() are identical.
const SOON = new Date(Date.now() + (2 * 60 + 14) * 60_000 + 20_000).toISOString();
const soon = () => SOON;
const AS_OF = new Date().toISOString();

function allStates() {
  return mkUsage([
    mkProvider({
      provider: 'claude',
      label: 'Claude subscription',
      plan: 'Max 5x',
      windows: [
        mkWindow({ name: '5-hour', used_percent: 30, resets_at: soon() }),
        mkWindow({ name: 'Weekly', used_percent: 62, resets_at: soon() }),
      ],
      own_spend: { usd: 48.12, tokens: 18_400_000, days: 7 },
      console_url: 'https://claude.ai/settings/usage',
    }),
    mkProvider({
      provider: 'codex',
      label: 'Codex (ChatGPT plan)',
      source: 'last_run',
      as_of: AS_OF,
      windows: [mkWindow({ name: '5-hour', used_percent: 85, resets_at: soon() })],
    }),
    mkProvider({
      provider: 'openrouter',
      label: 'OpenRouter',
      locked: true,
      windows: [mkWindow({ name: 'Key limit', scope: 'this key', used_percent: 100, locked: true })],
      balances: [{ label: 'Credits left', kind: 'remaining', amount: 7.42, limit: 20, currency: 'USD' }],
    }),
    mkProvider({ provider: 'anthropic_api', label: 'Anthropic API key', state: 'stale', source: null, message: 'Open a Claude session to refresh the sign-in.' }),
    mkProvider({ provider: 'deepseek', label: 'DeepSeek', state: 'error', source: null, message: 'Could not reach the provider.' }),
    mkProvider({ provider: 'gemini', label: 'Gemini API key', state: 'unsupported', source: 'kubecoder', message: "Google doesn't report usage for Gemini API keys." }),
    mkProvider({ provider: 'x1', label: 'Hidden One', state: 'not_connected', message: 'No key for this provider in this workspace.' }),
  ]);
}

function card(name: string | RegExp) {
  return screen.getByRole('region', { name });
}

beforeEach(() => {
  resetUsageStore();
  vi.mocked(getUsageLimits).mockReset();
});
afterEach(() => cleanup());

describe('Usage page', () => {
  it('renders every state, most-used first', async () => {
    vi.mocked(getUsageLimits).mockResolvedValue(allStates());
    render(<UsageRoute />);
    await screen.findByRole('region', { name: 'Claude subscription' });

    const titles = screen.getAllByRole('heading', { level: 2 }).map((h) => h.textContent);
    expect(titles).toEqual([
      'OpenRouter',
      'Codex (ChatGPT plan)',
      'Claude subscription',
      'Anthropic API key',
      'DeepSeek',
      'Gemini API key',
    ]);

    // ok: bars with percent, reset time with the exact time on hover, plan, spend, source.
    const claude = within(card('Claude subscription'));
    expect(claude.getByText('30% used')).toBeTruthy();
    expect(claude.getByText('62% used')).toBeTruthy();
    const reset = claude.getAllByText('resets in 2h 14m')[0];
    expect(reset.getAttribute('title')).toBeTruthy();
    expect(claude.getByText('Max 5x')).toBeTruthy();
    expect(claude.getByText(/\$48\.12 · 18\.4M tokens in the last 7 days/)).toBeTruthy();
    expect(claude.getByText(/KubeCoder's own estimate/)).toBeTruthy();
    expect(claude.getByText('from Anthropic')).toBeTruthy();
    expect(claude.getByRole('link', { name: 'Open console' }).getAttribute('href')).toBe(
      'https://claude.ai/settings/usage',
    );
    expect(card('Claude subscription').className).toContain('usage-tone-ok');

    // warning: over 80%.
    expect(card('Codex (ChatGPT plan)').className).toContain('usage-tone-warn');
    expect(within(card('Codex (ChatGPT plan)')).getByText(/^from the last Codex run at/)).toBeTruthy();

    // full or locked: danger colour and the stop line, plus the balance.
    const or = within(card('OpenRouter'));
    expect(card('OpenRouter').className).toContain('usage-tone-danger');
    expect(or.getByRole('alert').textContent).toBe(
      'Agents on this account will stop until the limit resets.',
    );
    expect(or.getByText('$7.42')).toBeTruthy();
    expect(or.getByText('of $20.00')).toBeTruthy();

    // stale, error, unsupported: a pill and the server's line.
    expect(within(card('Anthropic API key')).getByText('Needs sign-in')).toBeTruthy();
    expect(within(card('Anthropic API key')).getByText(/refresh the sign-in/)).toBeTruthy();
    expect(within(card('DeepSeek')).getByText('Not available')).toBeTruthy();
    expect(within(card('Gemini API key')).getByText('No usage API')).toBeTruthy();
    expect(within(card('Gemini API key')).getByText('KubeCoder estimate')).toBeTruthy();

    // not connected: collapsed, listed by name.
    const rest = screen.getByText('Not connected').closest('details')!;
    expect(rest.open).toBe(false);
    expect(within(rest).getByText('Hidden One')).toBeTruthy();
  });

  it('a subscription-only workspace shows one Claude card; the API key card is collapsed', async () => {
    vi.mocked(getUsageLimits).mockResolvedValue(
      mkUsage([
        mkProvider({ windows: [mkWindow()] }),
        // An older server marked it in use; it is still not a card of its own.
        mkProvider({ provider: 'anthropic_api', label: 'Anthropic API key', state: 'not_connected', in_use: true, source: null }),
      ]),
    );
    render(<UsageRoute />);
    await screen.findByRole('region', { name: 'Claude subscription' });
    expect(screen.queryByRole('region', { name: 'Anthropic API key' })).toBeNull();
    const rest = screen.getByText('Not connected').closest('details')!;
    expect(within(rest).getByText('Anthropic API key')).toBeTruthy();
  });

  it('a provider still being read shows Checking…', async () => {
    vi.mocked(getUsageLimits).mockResolvedValue(
      mkUsage([mkProvider({ state: 'pending', source: null, message: 'Still asking the provider. Refresh in a moment.' })]),
    );
    render(<UsageRoute />);
    const c = within(await screen.findByRole('region', { name: 'Claude subscription' }));
    expect(c.getByText('Checking…')).toBeTruthy();
    expect(c.getByText(/Still asking the provider/)).toBeTruthy();
  });

  it('the bar is a progressbar capped at 100', async () => {
    vi.mocked(getUsageLimits).mockResolvedValue(
      mkUsage([mkProvider({ windows: [mkWindow({ used_percent: 130 })] })]),
    );
    render(<UsageRoute />);
    const bar = await screen.findByRole('progressbar');
    expect(bar.getAttribute('aria-valuenow')).toBe('100');
  });

  it('nothing connected says how to connect', async () => {
    vi.mocked(getUsageLimits).mockResolvedValue(
      mkUsage([mkProvider({ state: 'not_connected', provider: 'gemini', label: 'Gemini' })]),
    );
    render(<UsageRoute />);
    expect(await screen.findByText('No provider is connected')).toBeTruthy();
  });

  it('a failed first load is one line with Retry', async () => {
    vi.mocked(getUsageLimits).mockRejectedValueOnce(new Error('offline'));
    render(<UsageRoute />);
    expect(await screen.findByText(/Could not load usage/)).toBeTruthy();
    vi.mocked(getUsageLimits).mockResolvedValue(allStates());
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    await screen.findByRole('region', { name: 'Claude subscription' });
    expect(vi.mocked(getUsageLimits)).toHaveBeenLastCalledWith(true);
  });

  it('Refresh asks with refresh=1 and then waits out the throttle', async () => {
    vi.mocked(getUsageLimits).mockResolvedValue(allStates());
    render(<UsageRoute />);
    await screen.findByRole('region', { name: 'Claude subscription' });
    vi.mocked(getUsageLimits).mockResolvedValue({ ...allStates(), refresh_in: 60 });
    const btn = screen.getByRole('button', { name: 'Refresh' }) as HTMLButtonElement;
    fireEvent.click(btn);
    await waitFor(() => expect(vi.mocked(getUsageLimits)).toHaveBeenLastCalledWith(true));
    await waitFor(() => expect(btn.disabled).toBe(true));
    expect(refreshBlockedUntil.value).toBeGreaterThan(Date.now());
  });
});

describe('usage store', () => {
  it('a poll that changes nothing leaves the signal alone (#833)', async () => {
    vi.mocked(getUsageLimits).mockResolvedValue(allStates());
    await loadUsage();
    const first = usageLimits.value;
    expect(first).not.toBeNull();

    let writes = 0;
    const stop = usageLimits.subscribe(() => (writes += 1));
    writes = 0; // subscribe calls once with the current value
    // Same cards, new top-level stamp: not a change.
    vi.mocked(getUsageLimits).mockResolvedValue({ ...allStates(), checked_at: 'later', refresh_in: 30 });
    await loadUsage();
    expect(usageLimits.value).toBe(first);
    expect(writes).toBe(0);

    // A card that changed is.
    const changed = allStates();
    changed.providers[0].windows[0].used_percent = 31;
    vi.mocked(getUsageLimits).mockResolvedValue(changed);
    await loadUsage();
    expect(writes).toBe(1);
    stop();
  });

  it('keeps the last answer when a poll fails, and says it is not updated', async () => {
    vi.mocked(getUsageLimits).mockResolvedValue(allStates());
    await loadUsage();
    vi.mocked(getUsageLimits).mockRejectedValue(new Error('offline'));
    await expect(loadUsage()).rejects.toThrow();
    expect(usageLimits.value).not.toBeNull();
    expect(usageError.value).toMatch(/Could not load usage/);
  });

  it('a slower, older answer does not overwrite a newer one', async () => {
    let resolveOld: (v: ReturnType<typeof allStates>) => void = () => {};
    vi.mocked(getUsageLimits)
      .mockImplementationOnce(() => new Promise((r) => (resolveOld = r)))
      .mockResolvedValueOnce(mkUsage([mkProvider({ label: 'new' })]));
    const old = loadUsage();
    await loadUsage();
    resolveOld(allStates());
    await old;
    expect(usageLimits.value?.providers[0].label).toBe('new');
  });
});
