import { afterEach, describe, expect, it } from 'vitest';
import {
  _resetProviderAuth,
  authHeadline,
  coerceProviderAuth,
  credentialState,
  isResolved,
  keyLabel,
  loadProviderAuth,
  markSignedIn,
  refusedProviders,
  retryPlan,
  setProviderAuthStorage,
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
    const builds = Array.from({ length: 6 }, (_, i) => ({ id: `b${i}`, status: 'waiting-for-input', auth_required: claude(100 + i) }));
    const mixed: { id: string; status: string; auth_required?: ProviderAuth }[] = [...builds, { id: 'ok', status: 'running' }];
    const groups = refusedProviders(mixed);
    expect(groups).toHaveLength(1);
    expect(groups[0].tasks).toHaveLength(6);
    markSignedIn(claude(1), 'connect');
    expect(refusedProviders(builds)).toEqual([]);
    expect(builds.every((b) => isResolved(b.auth_required))).toBe(true);
  });

  it('a failure after the sign-in is a new one', () => {
    markSignedIn(claude(1));
    expect(isResolved(claude(Date.now() / 1000 + 3600))).toBe(false);
  });

  it('reads a sign-in done elsewhere from the masked status', () => {
    expect(credentialState(claude(1), { claude_ready: true }, null)).toEqual({ fp: 'true', good: true, via: 'connect' });
    expect(credentialState({ provider: 'codex', label: 'Codex', reason: 'signed_out', fixable_in: 'terminal' },
      { subscriptions: { codex: { logged_in: false } } }, null)).toEqual({ fp: 'false', good: false, via: 'provider' });
    expect(credentialState({ provider: 'opencode-openrouter', label: 'OpenRouter', reason: 'invalid_key', fixable_in: 'settings', key_var: 'OPENROUTER_API_KEY' },
      null, { OPENROUTER_API_KEY: { set: true, hint: '…ab12' } })).toEqual({ fp: 'true:…ab12', good: true, via: 'key' });
  });
});

describe('#1149 review fixes (mobile)', () => {
  const ante = (at: number): ProviderAuth => ({
    provider: 'ante', label: 'Ante', reason: 'signed_out', fixable_in: 'settings', key_var: 'ANTHROPIC_API_KEY', at,
  });

  it('a Claude subscription sign-in does not resolve a card that needs the Anthropic key', () => {
    markSignedIn(claude(100), 'connect');
    expect(isResolved(ante(100))).toBe(false);
    markSignedIn(ante(100), 'key');
    expect(isResolved(ante(100))).toBe(true);
    expect(isResolved(claude(100))).toBe(true);
  });

  it('finished Builds are never "waiting on it"', () => {
    const list = ['completed', 'killed', 'parked', 'error', 'terminated', 'waiting-for-input']
      .map((status, i) => ({ id: `b${i}`, status, auth_required: claude(100) }));
    const groups = refusedProviders(list);
    expect(groups).toHaveLength(1);
    expect(groups[0].tasks.map((t) => t.status)).toEqual(['waiting-for-input']);
  });

  it('keeps the login-screen flag', () => {
    expect(coerceProviderAuth({ provider: 'codex', label: 'Codex', reason: 'signed_out', fixable_in: 'terminal', login_screen: true })?.login_screen).toBe(true);
  });

  it('a sign-in survives an app restart', async () => {
    const mem = new Map<string, string>();
    setProviderAuthStorage({ getItem: async (k) => mem.get(k) ?? null, setItem: async (k, v) => { mem.set(k, v); } });
    markSignedIn(claude(100), 'connect');
    await Promise.resolve();
    _resetProviderAuth();
    setProviderAuthStorage({ getItem: async (k) => mem.get(k) ?? null, setItem: async (k, v) => { mem.set(k, v); } });
    await loadProviderAuth();
    expect(isResolved(claude(100))).toBe(true);
  });

  describe('retryPlan', () => {
    const codex: ProviderAuth = { provider: 'codex', label: 'Codex', reason: 'signed_out', fixable_in: 'terminal', login_screen: true };
    const base = { id: 'b1', prompt: 'Fix the login bug', workdir: '/home/dev/app', assistant: 'codex' };

    it('nudges a live Build that is not on a sign-in menu', () => {
      expect(retryPlan({ ...base, status: 'waiting-for-input', auth_required: claude(1) })).toEqual({ kind: 'continue' });
    });

    it('never types into a sign-in menu: ends it and starts the task again in its worktree', () => {
      expect(retryPlan({
        ...base, status: 'waiting-for-input', auth_required: codex,
        workdir: '/home/dev/.worktrees/app/issue-7',
        worktree: { slug: 'issue-7', source_workdir: '/home/dev/app' },
      })).toEqual({
        kind: 'new', end: true,
        input: { prompt: 'Fix the login bug', workdir: '/home/dev/app', assistant: 'codex', isolate: true, worktree_slug: 'issue-7' },
      });
    });

    it('starts a Build that ended on the refusal again', () => {
      expect(retryPlan({ ...base, status: 'error', auth_required: claude(1), original_prompt: 'As asked' })).toEqual({
        kind: 'new', end: false, input: { prompt: 'As asked', workdir: '/home/dev/app', assistant: 'codex' },
      });
    });
  });
});
