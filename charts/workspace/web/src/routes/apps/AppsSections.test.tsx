import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, screen, cleanup, act, within, fireEvent } from '@testing-library/preact';
import type { AppEntry } from '../../api/apps';

/**
 * The Apps page sections (#988).
 *
 * It used to give every loopback listener an "Open here" button, so each
 * running Claude agent's internal port (404 text/plain, named after its
 * worktree) looked like an app. Rows now land in a section by the `kind` the
 * server detected: web apps are clickable, other services are an info table
 * that says why, and agent ports hide in a collapsed section.
 */

const api = vi.hoisted(() => ({ apps: [] as AppEntry[] }));
vi.mock('../../api/apps', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/apps')>();
  return {
    ...actual,
    listApps: () =>
      Promise.resolve({ apps: api.apps, unavailable_reason: null, auth_mode: 'oauth2' }),
  };
});

import { AppsRoute } from './index';
import { appSection } from '../../api/apps';
import { serverMode } from '../../store/server-mode';

function row(over: Partial<AppEntry> & { port: number }): AppEntry {
  return {
    name: '',
    pinned: false,
    status: 'running',
    strip_prefix: false,
    addr: '127.0.0.1',
    kind: 'web',
    owner: null,
    ...over,
  };
}

const claude = (port: number, name: string) =>
  row({ port, name, kind: 'agent', owner: { pid: port, comm: 'claude' } });

async function mount() {
  render(<AppsRoute />);
  // Let the first refresh resolve and the signals re-render.
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
  });
}

describe('Apps page sections (#988)', () => {
  beforeEach(() => {
    api.apps = [];
  });
  afterEach(() => cleanup());

  it('shows no clickable app when only agents are listening', async () => {
    api.apps = [claude(34143, 'issue-987'), claude(44893, 't-1796584480-6923d8a6')];
    await mount();

    expect(screen.queryByRole('button', { name: 'Open here' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Open in new tab' })).toBeNull();
    expect(screen.getByText('No web apps running')).toBeTruthy();

    const internals = document.querySelector('details.apps-internals') as HTMLDetailsElement;
    expect(internals).toBeTruthy();
    expect(internals.open).toBe(false);
    expect(internals.querySelector('summary')!.textContent).toContain('2 agent ports');
    expect(within(internals).getByText(':34143')).toBeTruthy();
  });

  it('puts a dev server under Web apps with Open here and new tab', async () => {
    api.apps = [row({ port: 5173, name: 'my-site', owner: { pid: 1, comm: 'node' } }),
      claude(34143, 'issue-987')];
    await mount();

    const web = screen.getByRole('list', { name: 'Web apps' });
    expect(within(web).getByText('my-site')).toBeTruthy();
    expect(within(web).getByRole('button', { name: 'Open here' })).toBeTruthy();
    expect(within(web).getByRole('button', { name: 'Open in new tab' })).toBeTruthy();
    expect(screen.queryByText('No web apps running')).toBeNull();
  });

  it('lists HTTP and raw TCP services with a reason and no Open button', async () => {
    api.apps = [
      row({ port: 8787, kind: 'http', owner: { pid: 2, comm: 'python3' } }),
      row({ port: 5432, kind: 'tcp', owner: { pid: 3, comm: 'postgres' } }),
    ];
    await mount();

    const table = screen.getByRole('table', { name: 'Other services' });
    expect(within(table).getByText('speaks HTTP but serves no page')).toBeTruthy();
    expect(within(table).getByText('not HTTP')).toBeTruthy();
    expect(within(table).getByText('postgres')).toBeTruthy();
    expect(within(table).queryByRole('button', { name: 'Open here' })).toBeNull();
    expect(screen.getByText('No web apps running')).toBeTruthy();
  });

  it('keeps a pinned port clickable whatever the probe says', async () => {
    api.apps = [row({ port: 5432, name: 'My DB', pinned: true, kind: 'tcp' })];
    await mount();

    const web = screen.getByRole('list', { name: 'Web apps' });
    expect(within(web).getByText('My DB')).toBeTruthy();
    expect(within(web).getByRole('button', { name: 'Open here' })).toBeTruthy();
    // The detected kind is shown as a hint only.
    expect(within(web).getByText('tcp')).toBeTruthy();
    expect(screen.queryByRole('table')).toBeNull();
  });

  it('offers Pin on a service row, prefilled with its port', async () => {
    const saved = serverMode.value;
    serverMode.value = { readOnly: false, authed: true, authMode: 'oauth2' };
    api.apps = [row({ port: 8787, name: 'api', kind: 'http' })];
    await mount();

    const table = screen.getByRole('table', { name: 'Other services' });
    fireEvent.click(within(table).getByRole('button', { name: 'Pin' }));
    const port = screen.getByPlaceholderText('e.g. 3000') as HTMLInputElement;
    expect(port.value).toBe('8787');
    serverMode.value = saved;
  });

  it('treats a row from a server without `kind` as a web app, as before', () => {
    const legacy = { port: 3000, name: '', pinned: false, status: 'running',
      strip_prefix: false, addr: '127.0.0.1' } as AppEntry;
    expect(appSection(legacy)).toBe('web');
    expect(appSection({ ...legacy, kind: 'agent' })).toBe('internal');
    expect(appSection({ ...legacy, kind: 'agent', pinned: true })).toBe('web');
    expect(appSection({ ...legacy, kind: 'http' })).toBe('other');
  });
});
