import { cleanup, render, screen } from '@testing-library/preact';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

// The AI CTO welcome gates on the agent the chat will use (#958), not always
// on Claude.

vi.mock('../../api/subscriptions', () => ({
  getSubscriptions: () => Promise.resolve({ subscriptions: {}, claude_ready: true, antigravity_ready: false }),
  startAntigravityConnect: vi.fn(),
  submitAntigravityConnectCode: vi.fn(),
  pollAntigravityConnect: vi.fn(),
  cancelAntigravityConnect: vi.fn(),
  startClaudeConnect: vi.fn(),
  submitClaudeConnectCode: vi.fn(),
  pollClaudeConnect: vi.fn(),
  cancelClaudeConnect: vi.fn(),
}));

import { CtoWelcome } from './CtoWelcome';
import { antigravityReady, claudeProbed, claudeReady } from '../../store/claude';
import { selectedAssistant } from '../../store/hypervisor';

beforeEach(() => {
  claudeProbed.value = true;
  claudeReady.value = false;
  antigravityReady.value = false;
});
afterEach(() => {
  cleanup();
  selectedAssistant.value = '';
});

describe('CtoWelcome gate (#958)', () => {
  it('asks to connect Antigravity when the chat runs on it and it is not ready', () => {
    selectedAssistant.value = 'antigravity';
    render(<CtoWelcome projectName={null} />);
    expect(screen.getByText(/Connect Antigravity and I'll start building/)).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Sign in with Google' })).toBeTruthy();
    expect(screen.queryByText('Connect Claude account')).toBeNull();
  });

  it('offers the chips once Antigravity is ready, regardless of Claude', () => {
    selectedAssistant.value = 'antigravity';
    antigravityReady.value = true;
    render(<CtoWelcome projectName={null} />);
    expect(screen.getByRole('button', { name: 'What should I focus on?' })).toBeTruthy();
  });

  it('keeps the Claude gate for Claude chats', () => {
    selectedAssistant.value = 'claude';
    render(<CtoWelcome projectName={null} />);
    expect(screen.getByText('Connect Claude account')).toBeTruthy();
  });
});
