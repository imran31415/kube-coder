import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  _resetProviderAuth,
  announceTaskAuth,
  credentialState,
  isResolved,
  markSignedIn,
} from './providerAuth';
import { toasts } from './ui';
import type { ProviderAuth } from '../util/providerAuth';

const claude = (at: number): ProviderAuth => ({
  provider: 'claude', label: 'Claude', reason: 'expired', fixable_in: 'settings',
  connect: 'claude', key_var: 'ANTHROPIC_API_KEY', at,
});
const deepseek = (provider: string, at: number): ProviderAuth => ({
  provider, label: 'DeepSeek', reason: 'invalid_key', fixable_in: 'settings', key_var: 'DEEPSEEK_API_KEY', at,
});

beforeEach(() => {
  _resetProviderAuth();
  toasts.value = [];
  vi.stubGlobal('fetch', vi.fn(async () => new Response('{}', { headers: { 'Content-Type': 'application/json' } })));
});
afterEach(() => {
  vi.unstubAllGlobals();
  _resetProviderAuth();
});

describe('one toast per provider (#1142)', () => {
  it('six Builds refused by one expired login give one toast', () => {
    const builds = Array.from({ length: 6 }, (_, i) => ({ auth_required: claude(100 + i) }));
    announceTaskAuth([...builds, {}]);
    expect(toasts.value).toHaveLength(1);
    expect(toasts.value[0].message).toContain('Claude needs you to sign in again');
    expect(toasts.value[0].message).toContain('6 Builds are waiting on it.');
    // The next poll sees the same Builds: no second toast.
    announceTaskAuth(builds);
    expect(toasts.value).toHaveLength(1);
  });

  it('each provider gets its own toast', () => {
    announceTaskAuth([{ auth_required: claude(100) }, { auth_required: deepseek('opencode-deepseek', 100) }]);
    expect(toasts.value).toHaveLength(2);
  });

  it('toasts again only for a failure after a sign-in', () => {
    announceTaskAuth([{ auth_required: claude(100) }]);
    markSignedIn(claude(100));
    announceTaskAuth([{ auth_required: claude(100) }]); // resolved: silent
    expect(toasts.value).toHaveLength(1);
    announceTaskAuth([{ auth_required: claude(Date.now() / 1000 + 60) }]);
    expect(toasts.value).toHaveLength(2);
  });
});

describe('resolution', () => {
  it('one saved key resolves every runtime that uses it', () => {
    markSignedIn(deepseek('opencode-deepseek', 100));
    expect(isResolved(deepseek('deepseek-harness', 100))).toBe(true);
  });

  it('a browser clock behind the pod still resolves what was shown', () => {
    const future = Date.now() / 1000 + 3600; // pod clock an hour ahead
    announceTaskAuth([{ auth_required: claude(future) }]);
    markSignedIn(claude(future));
    expect(isResolved(claude(future))).toBe(true);
  });

  it('reads the masked status for each kind of provider', () => {
    const subs = {
      subscriptions: { claude: { logged_in: true }, codex: { logged_in: true } },
      claude_ready: true,
      antigravity_ready: false,
    };
    const keys = { OPENROUTER_API_KEY: { set: true, hint: '…ab12' } } as never;
    expect(credentialState(claude(1), subs as never, null)).toEqual({ fp: 'true', good: true });
    expect(credentialState({ ...claude(1), provider: 'codex', connect: undefined, key_var: undefined }, subs as never, null))
      .toEqual({ fp: 'true', good: true });
    expect(credentialState({ provider: 'opencode-openrouter', label: 'OpenRouter', reason: 'invalid_key', fixable_in: 'settings', key_var: 'OPENROUTER_API_KEY' }, null, keys))
      .toEqual({ fp: 'true:…ab12', good: true });
    expect(credentialState({ provider: 'ante', label: 'Ante', reason: 'signed_out', fixable_in: 'terminal', command: 'ante' }, subs as never, keys))
      .toBeNull();
  });
});
