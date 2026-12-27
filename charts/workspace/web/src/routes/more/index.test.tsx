import { render, screen } from '@testing-library/preact';
import { describe, expect, it, beforeEach } from 'vitest';
import { MoreSheet } from './index';
import { currentPath, navigate } from '../../store/router';
import { sheetOpen, skin, theme } from '../../store/ui';
import { serverMode } from '../../store/server-mode';

beforeEach(() => {
  sheetOpen.value = 'more';
  theme.value = 'system';
  skin.value = 'default';
  serverMode.value = { readOnly: false, authed: true, authMode: 'basic', demoShowAll: false };
  navigate('/desktop', true);
});

describe('MoreSheet categories (#267)', () => {
  it('renders System Apps, Quick actions, and Workspace sections (Mission Control, Machine, Knowledge)', () => {
    render(<MoreSheet />);
    for (const title of ['System Apps', 'Quick actions', 'Mission Control', 'Machine', 'Knowledge']) {
      expect(screen.getByRole('heading', { name: title })).toBeInTheDocument();
    }
    // System Apps shows built-in workspace tools.
    expect(screen.getByText('Terminal')).toBeInTheDocument();
    expect(screen.getByText('VS Code')).toBeInTheDocument();
    expect(screen.getByText('Browser (VNC)')).toBeInTheDocument();
    // Quick actions keeps non-mutating preferences.
    expect(screen.getByText('Switch to light')).toBeInTheDocument();
    // Display labels from the shared source of truth.
    expect(screen.getByText('Builds')).toBeInTheDocument();
    // Chat is the bottom bar's other slot, not a Workspace entry.
    expect(screen.queryByText('Chat')).toBeNull();
    // Settings closes Workspace as a standalone entry with no category.
    expect(screen.getByText('Settings')).toBeInTheDocument();
  });

  it('hides System Apps in read-only mode', () => {
    serverMode.value = { readOnly: true, authed: true, authMode: 'basic', demoShowAll: false };
    render(<MoreSheet />);
    expect(screen.queryByRole('heading', { name: 'System Apps' })).toBeNull();
    expect(screen.queryByText('Terminal')).toBeNull();
    expect(screen.queryByText('VS Code')).toBeNull();
    // Theme toggle survives — it's not a mutation.
    expect(screen.getByText('Switch to light')).toBeInTheDocument();
  });

  it('the overview is reached through Factory, which closes the sheet', () => {
    localStorage.clear();
    render(<MoreSheet />);
    expect(screen.queryByText('Overview')).toBeNull();
    screen.getByText('Factory').click();
    expect(currentPath.value).toBe('/board');
    expect(sheetOpen.value).toBeNull();
  });

  it('Factory reopens the workspace view when it was open last', () => {
    localStorage.setItem('kc.factoryView', 'workspace');
    render(<MoreSheet />);
    screen.getByText('Factory').click();
    expect(currentPath.value).toBe('/mission');
    localStorage.clear();
  });

  it('with the Factory off, the Overview entry opens /mission', () => {
    serverMode.value = {
      readOnly: false, authed: true, authMode: 'basic', demoShowAll: false, boardEnabled: false,
    };
    render(<MoreSheet />);
    expect(screen.queryByText('Factory')).toBeNull();
    screen.getByText('Overview').click();
    expect(currentPath.value).toBe('/mission');
    expect(sheetOpen.value).toBeNull();
  });
});

describe('MoreSheet under the Retro skin (#1119)', () => {
  it('swaps the light/dark switch for a switch to the Slate skin', async () => {
    const ui = await import('../../store/ui');
    ui.skin.value = 'retro';
    try {
      render(<MoreSheet />);
      expect(screen.queryByText('Switch to light')).toBeNull();
      expect(screen.queryByText('Switch to dark')).toBeNull();
      screen.getByText('Switch to Slate skin').click();
      expect(ui.skin.value).toBe('default');
      expect(sheetOpen.value).toBeNull();
    } finally {
      ui.skin.value = 'default';
    }
  });
});
