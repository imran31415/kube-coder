import type { UsageLimits, UsageProvider, UsageWindow } from '../api/usage';

/** Fixtures for the Usage page (#1164). */

export function mkWindow(over: Partial<UsageWindow> = {}): UsageWindow {
  return {
    name: '5-hour',
    scope: 'all models',
    used_percent: 30,
    resets_at: null,
    window_minutes: 300,
    locked: false,
    note: '',
    ...over,
  };
}

export function mkProvider(over: Partial<UsageProvider> = {}): UsageProvider {
  return {
    provider: 'claude',
    label: 'Claude subscription',
    state: 'ok',
    plan: null,
    checked_at: '2026-12-28T12:00:00Z',
    windows: [],
    balances: [],
    own_spend: null,
    source: 'provider',
    as_of: null,
    message: '',
    locked: false,
    in_use: false,
    console_url: null,
    ...over,
  };
}

export function mkUsage(providers: UsageProvider[], over: Partial<UsageLimits> = {}): UsageLimits {
  return { providers, checked_at: '2026-12-28T12:00:00Z', refresh_in: 0, spend_days: 7, ...over };
}
