import { afterEach, describe, expect, it } from 'vitest';
import {
  _resetProviderAuth,
  authHeadline,
  coerceProviderAuth,
  credentialState,
  isResolved,
  keyLabel,
  markSignedIn,
  refusedProviders,
  signInLabel,
  type ProviderAuth,
} from './providerAuth';
import { buildTurns } from './hvTranscript';

// #1142, the app's half: the same payload, copy and one-sign-in-clears-all
// rule as the web, so a phone and a laptop say the same thing.

const claude = (at: number): ProviderAuth => ({
  provider: 'claude', label: 'Claude', reason: 'expired', fixable_in: 'settings',
  connect: 'claude', key_var: 'ANTHROPIC_API_KEY', at,
});

afterEach(() => _resetProviderAuth());

describe('provider sign-in payload (mobile)', () => {
  it('keeps the masked fields and drops anything else', () => {
    expect(coerceProviderAuth({ provider: 'codex', label: 'Codex', reason: 'signed_out', fixable_in: 'terminal', command: 'codex login --device-auth', text: 'sk-leak' }))
      .toEqual({ provider: 'codex', label: 'Codex', reason: 'signed_out', fixable_in: 'terminal', command: 'codex login --device-auth' });
    expect(coerceProviderAuth(true)).toBeUndefined();
    expect(coerceProviderAuth({ reason: 'expired' })).toBeUndefined();
  });

  it('says the same words as the web card', () => {
    expect(authHeadline(claude(1))).toBe('Claude needs you to sign in again (your subscription login expired).');
    expect(signInLabel(claude(1))).toBe('Sign in to Claude');
    expect(keyLabel(claude(1))).toBe('Anthropic API key');
    expect(signInLabel({ provider: 'opencode-zen', label: 'OpenCode Zen', reason: 'invalid_key', fixable_in: 'settings', key_var: 'OPENCODE_API_KEY' }))
      .toBe('Add OpenCode Zen API key');
  });

  it('the chat transcript carries the payload on the auth block', () => {
    const turns = buildTurns([
      { seq: 1, ts: 1, role: 'user', type: 'message', text: 'go' },
      { seq: 2, ts: 7, role: 'system', type: 'error', auth_required: true, auth: { provider: 'claude', label: 'Claude', reason: 'expired', fixable_in: 'settings', connect: 'claude' }, text: 'x' },
    ]);
    const agent = turns[1];
    expect(agent.role === 'agent' && agent.blocks[0]).toMatchObject({ authRequired: true, auth: { provider: 'claude', at: 7 } });
  });

  it('six Builds refused by one login are one notice, cleared by one sign-in', () => {
    const builds = Array.from({ length: 6 }, (_, i) => ({ id: `b${i}`, auth_required: claude(100 + i) }));
    const mixed: { id: string; auth_required?: ProviderAuth }[] = [...builds, { id: 'ok' }];
    const groups = refusedProviders(mixed);
    expect(groups).toHaveLength(1);
    expect(groups[0].tasks).toHaveLength(6);
    markSignedIn(claude(1));
    expect(refusedProviders(builds)).toEqual([]);
    expect(builds.every((b) => isResolved(b.auth_required))).toBe(true);
  });

  it('a failure after the sign-in is a new one', () => {
    markSignedIn(claude(1));
    expect(isResolved(claude(Date.now() / 1000 + 3600))).toBe(false);
  });

  it('reads a sign-in done elsewhere from the masked status', () => {
    expect(credentialState(claude(1), { claude_ready: true }, null)).toEqual({ fp: 'true', good: true });
    expect(credentialState({ provider: 'codex', label: 'Codex', reason: 'signed_out', fixable_in: 'terminal' },
      { subscriptions: { codex: { logged_in: false } } }, null)).toEqual({ fp: 'false', good: false });
    expect(credentialState({ provider: 'opencode-openrouter', label: 'OpenRouter', reason: 'invalid_key', fixable_in: 'settings', key_var: 'OPENROUTER_API_KEY' },
      null, { OPENROUTER_API_KEY: { set: true, hint: '…ab12' } })).toEqual({ fp: 'true:…ab12', good: true });
  });
});
