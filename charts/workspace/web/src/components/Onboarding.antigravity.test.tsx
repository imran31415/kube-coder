import { render, screen, waitFor, fireEvent } from '@testing-library/preact';
import { describe, expect, it, beforeEach, vi } from 'vitest';

// Onboarding connects the DEFAULT agent (#958): an Antigravity-default
// workspace gets an Antigravity connect step; a Claude-default one is unchanged.

const h = vi.hoisted(() => ({
  defaultAssistant: 'antigravity',
  saved: [] as Array<[string, string]>,
}));

vi.mock('../api/github', () => ({
  githubStatus: () =>
    Promise.resolve({
      ssh_key_exists: true,
      gh_authenticated: true,
      git_user_name: 'Ada',
      git_user_email: 'ada@example.com',
    }),
  setGitConfig: vi.fn(),
  generateSshKey: vi.fn(),
}));

vi.mock('../api/hypervisor', () => ({
  getHypervisorConfig: () =>
    Promise.resolve({
      enabled: true,
      defaultAssistant: h.defaultAssistant,
      workdir: '/home/dev',
      readOnly: false,
      assistants: [
        { id: 'claude', label: 'Claude Code' },
        { id: 'antigravity', label: 'Antigravity' },
      ],
    }),
}));

vi.mock('../api/subscriptions', () => ({
  getSubscriptions: () => Promise.resolve({ subscriptions: {}, claude_ready: false, antigravity_ready: false }),
  startClaudeConnect: () => Promise.resolve({ url: 'https://claude.com/oauth', in_progress: true }),
  submitClaudeConnectCode: () => Promise.resolve({ ok: true as const }),
  pollClaudeConnect: () => Promise.resolve({ connected: false, in_progress: true }),
  cancelClaudeConnect: () => Promise.resolve({ ok: true as const }),
  startAntigravityConnect: () => Promise.resolve({ url: 'https://accounts.google.com/o', in_progress: true }),
  submitAntigravityConnectCode: () => Promise.resolve({ ok: true as const }),
  pollAntigravityConnect: () => Promise.resolve({ connected: false, in_progress: true }),
  cancelAntigravityConnect: () => Promise.resolve({ ok: true as const }),
}));
vi.mock('../api/providerKeys', () => ({
  setProviderKey: (provider: string, key: string) => {
    h.saved.push([provider, key]);
    return Promise.resolve({ ok: true as const, provider });
  },
}));

import { antigravityReady, claudeReady } from '../store/claude';
vi.mock('../store/claude', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../store/claude')>();
  return {
    ...actual,
    // The probes report whatever the test seeded on the signals.
    refreshClaudeReady: () => Promise.resolve(actual.claudeReady.value),
    refreshAntigravityReady: () => Promise.resolve(actual.antigravityReady.value),
  };
});

import { Onboarding } from './Onboarding';

describe('Onboarding connects the default agent (#958)', () => {
  beforeEach(() => {
    localStorage.clear();
    h.saved.length = 0;
    h.defaultAssistant = 'antigravity';
    claudeReady.value = null;
    antigravityReady.value = null;
  });

  it('opens on a Connect Antigravity step with Google sign-in and a Gemini key field', async () => {
    antigravityReady.value = false;
    // Claude being keyless must not matter on an Antigravity workspace.
    claudeReady.value = false;
    const { container } = render(<Onboarding />);
    await waitFor(() => expect(screen.getByText('Connect Antigravity')).toBeInTheDocument());
    expect(screen.getByText('Step 5 of 6')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Sign in with Google' })).toBeInTheDocument();
    expect(screen.getByLabelText('Gemini API key')).toBeInTheDocument();
    expect(screen.queryByText('Connect Claude account')).toBeNull();
    // Footer suppressed until connected, like the Claude step.
    expect(container.querySelector('.ob-footer')).toBeNull();

    antigravityReady.value = true;
    await waitFor(() => expect(container.querySelector('.ob-footer')).not.toBeNull());
    expect(screen.getByText(/Antigravity is connected/)).toBeInTheDocument();
  });

  it('saves a pasted Gemini key as GEMINI_API_KEY and advances', async () => {
    antigravityReady.value = false;
    render(<Onboarding />);
    await waitFor(() => expect(screen.getByText('Connect Antigravity')).toBeInTheDocument());
    fireEvent.input(screen.getByLabelText('Gemini API key'), { target: { value: 'gem-key-1' } });
    fireEvent.click(screen.getByRole('button', { name: /Save key/ }));
    await waitFor(() => expect(h.saved).toEqual([['GEMINI_API_KEY', 'gem-key-1']]));
    await waitFor(() => expect(screen.getByText('Meet your AI CTO')).toBeInTheDocument());
  });

  it('stays closed when Antigravity is already connected (and ignores Claude)', async () => {
    antigravityReady.value = true;
    claudeReady.value = false;
    render(<Onboarding />);
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('still connects Claude when Claude is the default', async () => {
    h.defaultAssistant = 'claude';
    claudeReady.value = false;
    antigravityReady.value = false;
    render(<Onboarding />);
    await waitFor(() => expect(screen.getByText('Connect Claude')).toBeInTheDocument());
    expect(screen.getByText('Connect Claude account')).toBeInTheDocument();
    expect(screen.queryByText('Connect Antigravity')).toBeNull();
  });
});
