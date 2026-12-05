import { describe, expect, it, beforeEach, vi } from 'vitest';

let subsResult: () => Promise<{ subscriptions: unknown; claude_ready: boolean; antigravity_ready?: boolean }>;

vi.mock('../api/subscriptions', () => ({
  getSubscriptions: () => subsResult(),
}));

import { antigravityReady, claudeReady, refreshAntigravityReady, refreshClaudeReady } from './claude';

describe('store/claude', () => {
  beforeEach(() => {
    claudeReady.value = null;
    subsResult = () => Promise.resolve({ subscriptions: {}, claude_ready: true });
  });

  it('sets claudeReady from the server flag', async () => {
    subsResult = () => Promise.resolve({ subscriptions: {}, claude_ready: true });
    await refreshClaudeReady();
    expect(claudeReady.value).toBe(true);

    subsResult = () => Promise.resolve({ subscriptions: {}, claude_ready: false });
    await refreshClaudeReady();
    expect(claudeReady.value).toBe(false);
  });

  it('keeps the last-known value on a transient error (never false-flashes)', async () => {
    claudeReady.value = true;
    subsResult = () => Promise.reject(new Error('network'));
    await refreshClaudeReady();
    expect(claudeReady.value).toBe(true);
  });

  it('sets antigravityReady from the same probe, and leaves it unknown on older servers (#958)', async () => {
    antigravityReady.value = null;
    subsResult = () => Promise.resolve({ subscriptions: {}, claude_ready: true });
    expect(await refreshAntigravityReady()).toBeNull();

    subsResult = () => Promise.resolve({ subscriptions: {}, claude_ready: true, antigravity_ready: false });
    expect(await refreshAntigravityReady()).toBe(false);
    expect(claudeReady.value).toBe(true);

    subsResult = () => Promise.resolve({ subscriptions: {}, claude_ready: false, antigravity_ready: true });
    await refreshClaudeReady();
    expect(antigravityReady.value).toBe(true);
  });
});
