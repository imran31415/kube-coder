import { fireEvent, render, screen } from '@testing-library/preact';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { SystemAppsMenu } from './SystemAppsMenu';
import { serverMode } from '../store/server-mode';

vi.mock('../api/system', async (orig) => {
  const actual = await orig<typeof import('../api/system')>();
  return {
    ...actual,
    getHealth: vi.fn().mockResolvedValue({
      services: {
        vscode: { status: 'up', port: 8080 },
        t3: { status: 'up', port: 3773 },
        terminal: { status: 'up', port: 7681 },
        browser: { status: 'down', port: 6081 },
      },
    }),
  };
});

beforeEach(() => {
  serverMode.value = {
    readOnly: false,
    authed: true,
    authMode: 'basic',
    demoShowAll: false,
    t3Enabled: true,
    codeServerEnabled: true,
    browserEnabled: true,
  };
});

describe('SystemAppsMenu (#976)', () => {
  it('opens a menu listing all enabled System Apps and closes on Escape', () => {
    render(<SystemAppsMenu />);
    const trigger = screen.getByRole('button', { name: 'Open System Apps menu' });
    expect(screen.queryByRole('menu')).toBeNull();

    fireEvent.click(trigger);
    expect(screen.getByRole('menu', { name: 'System Apps' })).toBeInTheDocument();
    expect(screen.getByRole('menuitem', { name: /VS Code/ })).toBeInTheDocument();
    expect(screen.getByRole('menuitem', { name: /T3 Code/ })).toBeInTheDocument();
    expect(screen.getByRole('menuitem', { name: /Terminal/ })).toBeInTheDocument();
    expect(screen.getByRole('menuitem', { name: /Browser \(VNC\)/ })).toBeInTheDocument();

    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.queryByRole('menu')).toBeNull();
  });

  it('pins the menu to the viewport under the trigger so the topbar cannot clip it', () => {
    // .topbar has overflow: hidden; a menu positioned inside it was invisible.
    render(<SystemAppsMenu />);
    const trigger = screen.getByRole('button', { name: 'Open System Apps menu' });
    trigger.getBoundingClientRect = () =>
      ({ top: 10, bottom: 42, left: 800, right: 950, width: 150, height: 32,
         x: 800, y: 10, toJSON: () => ({}) }) as DOMRect;
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 1200 });
    fireEvent.click(trigger);
    const menu = screen.getByRole('menu', { name: 'System Apps' });
    expect(menu.style.top).toBe('48px');      // trigger bottom + 6
    expect(menu.style.right).toBe('250px');   // viewport width - trigger right
  });

  it('hides disabled services based on serverMode flags', () => {
    serverMode.value = {
      readOnly: false,
      authed: true,
      authMode: 'basic',
      t3Enabled: false,
      codeServerEnabled: false,
      browserEnabled: false,
    };
    render(<SystemAppsMenu />);
    fireEvent.click(screen.getByRole('button', { name: 'Open System Apps menu' }));
    expect(screen.queryByRole('menuitem', { name: /VS Code/ })).toBeNull();
    expect(screen.queryByRole('menuitem', { name: /T3 Code/ })).toBeNull();
    expect(screen.queryByRole('menuitem', { name: /Browser/ })).toBeNull();
    expect(screen.getByRole('menuitem', { name: /Terminal/ })).toBeInTheDocument();
  });

  it('renders nothing in plain read-only mode and a single View terminal button in demo mode', () => {
    serverMode.value = { readOnly: true, authed: false, authMode: 'none', demoShowAll: false };
    const { container } = render(<SystemAppsMenu />);
    expect(container.innerHTML).toBe('');

    serverMode.value = { readOnly: true, authed: false, authMode: 'none', demoShowAll: true };
    render(<SystemAppsMenu />);
    expect(screen.getByRole('button', { name: /View terminal/ })).toBeInTheDocument();
  });
});
