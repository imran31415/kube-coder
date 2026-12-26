import { render, screen, within, fireEvent, act } from '@testing-library/preact';
import { describe, expect, it, beforeEach, afterEach, vi } from 'vitest';
import { CommandPalette } from './CommandPalette';
import { paletteOpen } from '../store/ui';
import { currentPath } from '../store/router';

beforeEach(() => {
  paletteOpen.value = false;
});

describe('CommandPalette', () => {
  it('returns null when closed', () => {
    paletteOpen.value = false;
    const { container } = render(<CommandPalette />);
    expect(container.querySelector('.palette')).toBeNull();
  });

  it('renders the palette dialog when opened', () => {
    paletteOpen.value = true;
    render(<CommandPalette />);
    expect(screen.getByRole('dialog', { name: 'Command palette' })).toBeInTheDocument();
    expect(screen.getByPlaceholderText('Search tasks, memories, triggers, actions…')).toBeInTheDocument();
    // /tasks displays as "Builds" in nav surfaces (#267).
    expect(screen.getByText('Go to Builds')).toBeInTheDocument();
  });

  it('filters entries as the user types', () => {
    paletteOpen.value = true;
    render(<CommandPalette />);
    const input = screen.getByPlaceholderText('Search tasks, memories, triggers, actions…') as HTMLInputElement;
    fireEvent.input(input, { target: { value: 'mem' } });
    // Memory should remain; Tasks should fall away.
    expect(screen.queryByText('Go to Builds')).toBeNull();
    expect(screen.getByText('Go to Memory')).toBeInTheDocument();
  });

  it('closes via Esc and tells us so through paletteOpen', () => {
    paletteOpen.value = true;
    render(<CommandPalette />);
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    expect(paletteOpen.value).toBe(false);
  });

  it('selecting a route entry closes the palette', () => {
    paletteOpen.value = true;
    render(<CommandPalette />);
    const dialog = screen.getByRole('dialog', { name: 'Command palette' });
    within(dialog).getByText('Go to Memory').click();
    expect(paletteOpen.value).toBe(false);
  });

  it('offers a "New chat" action that lands on the Hypervisor new-chat state (#347)', () => {
    paletteOpen.value = true;
    render(<CommandPalette />);
    const input = screen.getByPlaceholderText('Search tasks, memories, triggers, actions…') as HTMLInputElement;
    fireEvent.input(input, { target: { value: 'new chat' } });
    const dialog = screen.getByRole('dialog', { name: 'Command palette' });
    within(dialog).getByText('New chat').click();
    expect(currentPath.value).toBe('/hypervisor');
    expect(paletteOpen.value).toBe(false);
  });

  it('tracks the active option via aria-activedescendant and roves on ArrowDown', () => {
    paletteOpen.value = true;
    render(<CommandPalette />);
    const input = screen.getByRole('combobox') as HTMLInputElement;
    // First row is active by default and the input points at it.
    expect(input.getAttribute('aria-activedescendant')).toBe('palette-opt-0');
    const firstOption = document.getElementById('palette-opt-0');
    expect(firstOption?.getAttribute('aria-selected')).toBe('true');

    fireEvent.keyDown(input, { key: 'ArrowDown' });
    expect(input.getAttribute('aria-activedescendant')).toBe('palette-opt-1');
    expect(document.getElementById('palette-opt-1')?.getAttribute('aria-selected')).toBe('true');
    expect(document.getElementById('palette-opt-0')?.getAttribute('aria-selected')).toBe('false');
  });
});

describe('CommandPalette skin actions (#1119)', () => {
  // A typed query makes the palette load the docs manifest; keep that off
  // the network (a fetch that never settles is enough here).
  beforeEach(() => {
    vi.stubGlobal('fetch', vi.fn(() => new Promise<Response>(() => {})));
  });
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  const search = (q: string) =>
    fireEvent.input(screen.getByPlaceholderText('Search tasks, memories, triggers, actions…'), { target: { value: q } });

  it('offers "Toggle retro skin", which flips the skin both ways', async () => {
    const ui = await import('../store/ui');
    ui.skin.value = 'default';
    paletteOpen.value = true;
    render(<CommandPalette />);
    search('retro');
    screen.getByText('Toggle retro skin').click();
    expect(ui.skin.value).toBe('retro');
    expect(document.documentElement.getAttribute('data-skin')).toBe('retro');
    ui.skin.value = 'default';
  });

  it('withholds "Toggle theme" while Retro is on and offers it otherwise', async () => {
    const ui = await import('../store/ui');
    ui.skin.value = 'retro';
    paletteOpen.value = true;
    const { unmount } = render(<CommandPalette />);
    search('toggle');
    expect(screen.queryByText('Toggle theme')).toBeNull();
    expect(screen.getByText('Toggle retro skin')).toBeInTheDocument();
    unmount();
    ui.skin.value = 'default';
    paletteOpen.value = true;
    render(<CommandPalette />);
    search('toggle');
    expect(screen.getByText('Toggle theme')).toBeInTheDocument();
  });
});

describe('CommandPalette follows a live skin change (#1119)', () => {
  beforeEach(() => {
    vi.stubGlobal('fetch', vi.fn(() => new Promise<Response>(() => {})));
  });
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('drops "Toggle theme" when Retro is switched on while the palette is mounted', async () => {
    const ui = await import('../store/ui');
    ui.skin.value = 'default';
    paletteOpen.value = true;
    render(<CommandPalette />);
    fireEvent.input(screen.getByPlaceholderText('Search tasks, memories, triggers, actions…'), { target: { value: 'toggle' } });
    expect(screen.getByText('Toggle theme')).toBeInTheDocument();
    await act(() => { ui.skin.value = 'retro'; });
    expect(screen.queryByText('Toggle theme')).toBeNull();
    ui.skin.value = 'default';
  });
});
