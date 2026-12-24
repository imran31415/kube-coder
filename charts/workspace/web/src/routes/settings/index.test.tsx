import { render, screen, within, fireEvent } from '@testing-library/preact';
import { describe, expect, it, beforeEach, vi } from 'vitest';
import { currentPath, navigate } from '../../store/router';

// The shell test only cares about composition/routing — stub every section so
// no store fetches fire. Section behavior is covered by their own test files.
vi.mock('./GitSection', () => ({ GitSection: () => <div data-testid="sec-git" /> }));
vi.mock('./MobileSection', () => ({ MobileSection: () => <div data-testid="sec-mobile" /> }));
vi.mock('./ProviderKeysSection', () => ({
  ProviderKeysSection: () => <div data-testid="sec-provider-keys" />,
}));
vi.mock('./VoiceSection', () => ({
  VoiceSection: () => <div data-testid="sec-voice" />,
}));
vi.mock('./DefaultAgentSection', () => ({
  DefaultAgentSection: () => <div data-testid="sec-default-agent" />,
}));
vi.mock('./HarnessesSection', () => ({
  HarnessesSection: () => <div data-testid="sec-harnesses" />,
}));
vi.mock('./McpServersSection', () => ({
  McpServersSection: () => <div data-testid="sec-mcp" />,
}));
vi.mock('./GpuServersSection', () => ({
  GpuServersSection: () => <div data-testid="sec-gpu" />,
}));
vi.mock('./MessagingSection', () => ({
  MessagingSection: () => <div data-testid="sec-messaging" />,
}));
vi.mock('./UpdatesSection', () => ({ UpdatesSection: () => <div data-testid="sec-updates" /> }));
vi.mock('./BrowserSection', () => ({ BrowserSection: () => <div data-testid="sec-browser" /> }));
vi.mock('./MetricsSection', () => ({ MetricsSection: () => <div data-testid="sec-metrics" /> }));
vi.mock('./WorktreesSummaryCard', () => ({
  WorktreesSummaryCard: () => <div data-testid="sec-worktrees" />,
}));
vi.mock('./WorktreesPage', () => ({ WorktreesPage: () => <div data-testid="page-worktrees" /> }));

import { SettingsRoute } from './index';

const ALL_SECTIONS = [
  'sec-git',
  'sec-mobile',
  'sec-default-agent',
  'sec-harnesses',
  'sec-provider-keys',
  'sec-voice',
  'sec-mcp',
  'sec-messaging',
  'sec-updates',
  'sec-browser',
  'sec-metrics',
  'sec-worktrees',
  'sec-gpu',
];

function renderAt(path: string) {
  window.history.replaceState({}, '', path);
  currentPath.value = path;
  return render(<SettingsRoute />);
}

function activePill(): string | null {
  const el = document.querySelector('.settings-nav-tab-active');
  return el ? el.textContent : null;
}

describe('SettingsRoute shell (#439)', () => {
  beforeEach(() => {
    window.history.replaceState({}, '', '/settings');
    currentPath.value = '/settings';
  });

  it('renders General at /settings: appearance, default agent, category cards, diagnostics', () => {
    renderAt('/settings');
    expect(screen.getByText('Appearance')).toBeInTheDocument();
    expect(screen.getByTestId('sec-default-agent')).toBeInTheDocument();
    expect(screen.getByText('Diagnostics')).toBeInTheDocument();
    // Category cards link to every sub-page.
    const cardTitles = Array.from(document.querySelectorAll('.settings-cat-title')).map(
      (el) => el.textContent,
    );
    expect(cardTitles).toEqual(['Account', 'Providers', 'Integrations', 'Workspace', 'GPU']);
    for (const id of ALL_SECTIONS.filter((s) => s !== 'sec-default-agent')) {
      expect(screen.queryByTestId(id)).not.toBeInTheDocument();
    }
    expect(activePill()).toBe('General');
  });

  it('renders GitHub + Mobile sections at /settings/account', () => {
    renderAt('/settings/account');
    expect(screen.getByTestId('sec-git')).toBeInTheDocument();
    expect(screen.getByTestId('sec-mobile')).toBeInTheDocument();
    expect(screen.queryByTestId('sec-messaging')).not.toBeInTheDocument();
    expect(activePill()).toBe('Account');
  });

  it('renders provider keys + harnesses + MCP sections at /settings/providers', () => {
    renderAt('/settings/providers');
    expect(screen.getByTestId('sec-default-agent')).toBeInTheDocument();
    expect(screen.getByTestId('sec-harnesses')).toBeInTheDocument();
    expect(screen.getByTestId('sec-provider-keys')).toBeInTheDocument();
    expect(screen.getByTestId('sec-voice')).toBeInTheDocument();
    expect(screen.getByTestId('sec-mcp')).toBeInTheDocument();
    expect(screen.queryByTestId('sec-git')).not.toBeInTheDocument();
    expect(activePill()).toBe('Providers');
  });

  it('renders the messaging section at /settings/integrations', () => {
    renderAt('/settings/integrations');
    expect(screen.getByTestId('sec-messaging')).toBeInTheDocument();
    expect(screen.queryByTestId('sec-updates')).not.toBeInTheDocument();
    expect(activePill()).toBe('Integrations');
  });

  it('renders updates + browser + metrics + worktrees sections at /settings/workspace', () => {
    renderAt('/settings/workspace');
    expect(screen.getByTestId('sec-updates')).toBeInTheDocument();
    expect(screen.getByTestId('sec-browser')).toBeInTheDocument();
    expect(screen.getByTestId('sec-metrics')).toBeInTheDocument();
    expect(screen.getByTestId('sec-worktrees')).toBeInTheDocument();
    expect(activePill()).toBe('Workspace');
  });

  it('renders the GPU servers sub-page at /settings/gpu (#1072)', () => {
    renderAt('/settings/gpu');
    expect(screen.getByTestId('sec-gpu')).toBeInTheDocument();
    expect(screen.queryByTestId('sec-updates')).not.toBeInTheDocument();
    expect(activePill()).toBe('GPU');
  });

  it('renders the Worktrees page at /settings/workspace/worktrees under the Workspace pill (#977)', () => {
    renderAt('/settings/workspace/worktrees');
    expect(screen.getByTestId('page-worktrees')).toBeInTheDocument();
    expect(activePill()).toBe('Workspace');
    for (const id of ALL_SECTIONS) {
      expect(screen.queryByTestId(id)).not.toBeInTheDocument();
    }
    // Not a pill of its own.
    expect(screen.queryByRole('link', { name: 'Worktrees' })).not.toBeInTheDocument();
  });

  it('does not treat an unknown nested path as a sub-page', () => {
    renderAt('/settings/workspace/nope');
    expect(screen.queryByTestId('page-worktrees')).not.toBeInTheDocument();
    expect(screen.getByText('Appearance')).toBeInTheDocument();
  });

  it('falls back to General for an unknown sub-route', () => {
    renderAt('/settings/nope');
    expect(screen.getByText('Appearance')).toBeInTheDocument();
    expect(screen.getByTestId('sec-default-agent')).toBeInTheDocument();
    for (const id of ALL_SECTIONS.filter((s) => s !== 'sec-default-agent')) {
      expect(screen.queryByTestId(id)).not.toBeInTheDocument();
    }
  });

  it('wraps sections in anchor ids for deep links', () => {
    renderAt('/settings/providers');
    expect(document.getElementById('mcp')).toContainElement(screen.getByTestId('sec-mcp'));
    expect(document.getElementById('providers')).toContainElement(
      screen.getByTestId('sec-provider-keys'),
    );
  });

  it('keeps the worktrees deep links landing on the card (#977)', () => {
    window.history.replaceState({}, '', '/settings#worktrees');
    currentPath.value = '/settings';
    render(<SettingsRoute />);
    expect(currentPath.value).toBe('/settings/workspace');
    expect(window.location.hash).toBe('#worktrees');
    expect(document.getElementById('worktrees')).toContainElement(screen.getByTestId('sec-worktrees'));
  });

  it('redirects legacy hash links: /settings#mcp → /settings/providers#mcp', () => {
    window.history.replaceState({}, '', '/settings#mcp');
    currentPath.value = '/settings';
    render(<SettingsRoute />);
    expect(currentPath.value).toBe('/settings/providers');
    expect(window.location.hash).toBe('#mcp');
  });

  it('navigates between groups when a pill is clicked', () => {
    renderAt('/settings');
    const pill = screen.getByRole('link', { name: 'Workspace' });
    pill.click();
    expect(currentPath.value).toBe('/settings/workspace');
  });

  it('keeps navigate() round-trips consistent with matchRoute', () => {
    navigate('/settings/providers');
    expect(currentPath.value).toBe('/settings/providers');
  });
});

describe('Appearance → Skin (#1119)', () => {
  beforeEach(async () => {
    const ui = await import('../../store/ui');
    ui.skin.value = 'default';
    ui.theme.value = 'system';
  });

  it('switches the skin from the Skin control, live and persisted', async () => {
    const ui = await import('../../store/ui');
    renderAt('/settings');
    const group = screen.getByRole('group', { name: 'Skin' });
    const retro = within(group).getByRole('button', { name: 'Retro' });
    expect(within(group).getByRole('button', { name: 'Default' })).toHaveAttribute('aria-pressed', 'true');
    fireEvent.click(retro);
    expect(ui.skin.value).toBe('retro');
    expect(document.documentElement.getAttribute('data-skin')).toBe('retro');
    expect(JSON.parse(localStorage.getItem('kube-coder.ui')!).skin).toBe('retro');
    expect(retro).toHaveAttribute('aria-pressed', 'true');
  });

  it('disables the light/dark Theme control while Retro is on, and explains why', async () => {
    const ui = await import('../../store/ui');
    ui.skin.value = 'retro';
    renderAt('/settings');
    const theme = screen.getByRole('group', { name: 'Theme' });
    for (const b of within(theme).getAllByRole('button')) expect(b).toBeDisabled();
    expect(screen.getByText(/single palette/)).toBeInTheDocument();
  });

  it('leaves the Theme control enabled in the default skin', () => {
    renderAt('/settings');
    const theme = screen.getByRole('group', { name: 'Theme' });
    for (const b of within(theme).getAllByRole('button')) expect(b).not.toBeDisabled();
    expect(screen.queryByText(/single palette/)).toBeNull();
  });
});
