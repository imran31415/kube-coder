import { describe, expect, it, vi } from 'vitest';
import type { UsageLimits } from '../api/usageTypes';
import { createUsageLoader } from './usageLoader';

const answer = (used: number, over: Partial<UsageLimits> = {}): UsageLimits => ({
  providers: [
    {
      provider: 'claude', label: 'Claude subscription', state: 'ok', plan: null, checked_at: null,
      windows: [{ name: '5-hour', scope: 'all models', used_percent: used, resets_at: null, window_minutes: 300, locked: false, note: '' }],
      balances: [], own_spend: null, source: 'provider', as_of: null, message: '', locked: false, in_use: false, console_url: null,
    },
  ],
  checked_at: 'now',
  refresh_in: 0,
  spend_days: 7,
  ...over,
});

function setup(get: (refresh: boolean) => Promise<UsageLimits>) {
  const onData = vi.fn();
  const onFailed = vi.fn();
  return { loader: createUsageLoader(get, { onData, onFailed }), onData, onFailed };
}

describe('createUsageLoader (#1164)', () => {
  it('a poll that succeeds never touches the failed state unless it was set (#833)', async () => {
    const { loader, onFailed } = setup(async () => answer(30));
    await loader.load();
    await loader.load();
    expect(onFailed).not.toHaveBeenCalled();
  });

  it('reports a failure once, and its end once', async () => {
    const get = vi.fn<(refresh: boolean) => Promise<UsageLimits>>()
      .mockRejectedValueOnce(new Error('offline'))
      .mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValue(answer(30));
    const { loader, onFailed } = setup(get);
    await loader.load();
    await loader.load();
    await loader.load();
    await loader.load();
    expect(onFailed.mock.calls).toEqual([[true], [false]]);
  });

  it('drops an answer that changes no card', async () => {
    const get = vi.fn<(refresh: boolean) => Promise<UsageLimits>>()
      .mockResolvedValueOnce(answer(30))
      .mockResolvedValueOnce(answer(30, { checked_at: 'later', refresh_in: 30 }))
      .mockResolvedValueOnce(answer(31));
    const { loader, onData } = setup(get);
    await loader.load();
    await loader.load();
    await loader.load();
    expect(onData.mock.calls.map(([d]) => d.providers[0].windows[0].used_percent)).toEqual([30, 31]);
  });

  it('a refresh inside the server throttle asks without refresh', async () => {
    const get = vi.fn<(refresh: boolean) => Promise<UsageLimits>>().mockResolvedValue(answer(30, { refresh_in: 60 }));
    const { loader } = setup(get);
    await loader.refresh(1_000);
    await loader.refresh(30_000);
    await loader.refresh(61_001);
    expect(get.mock.calls.map(([r]) => r)).toEqual([true, false, true]);
  });
});
