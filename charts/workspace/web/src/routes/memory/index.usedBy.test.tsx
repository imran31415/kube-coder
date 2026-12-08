import { fireEvent, render, screen, waitFor, within } from '@testing-library/preact';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { MemoryRoute } from './index';
import { selectMemory } from '../../store/memory';
import { currentSearch, navigate } from '../../store/router';
import { toasts } from '../../store/ui';
import { serverMode } from '../../store/server-mode';
import { _resetProjectsForTest } from '../../store/projects';

// #955: other pages link to one memory (/memory?namespace=…&key=…), and each
// memory shows who used it and how, in plain words.

vi.mock('./MemoryGraph', () => ({ MemoryGraph: () => null }));

const DEPLOY = {
  id: 7, namespace: 'project.kc', key: 'deploy', value: 'ship on fridays', kind: 'semantic',
  importance: 0.5, version: 2, updated_at: 1, access_count: 3,
};
const BY_REF = [
  { ref_kind: 'task', ref_id: 'b-1', label: 'Fix login', linkable: true,
    via: 'recall', uses: { recall: 2, search_hit: 3 }, last_at: Date.now() / 1000 - 7200 },
  { ref_kind: 'thread', ref_id: 'c-1', label: 'Release chat', linkable: true,
    via: 'write', uses: { write: 1 }, last_at: Date.now() / 1000 - 60 },
  { ref_kind: 'task', ref_id: 'gone', label: 'Deleted build', linkable: false,
    via: 'recall', uses: { recall: 1 }, last_at: Date.now() / 1000 - 90000 },
  { ref_kind: 'dashboard', ref_id: 'browser', label: 'Dashboard', linkable: false,
    via: 'view', uses: { view: 3 }, last_at: Date.now() / 1000 },
];

let refsReply: () => { status: number; body: unknown };
const realFetch = globalThis.fetch;
const realMode = serverMode.value;

function reply(status: number, body: unknown) {
  return {
    ok: status < 400, status, statusText: status === 404 ? 'Not Found' : 'OK',
    headers: { get: () => 'application/json' }, json: async () => body,
  };
}

beforeEach(() => {
  _resetProjectsForTest();
  serverMode.value = { readOnly: false, authed: true, authMode: 'basic', demoShowAll: false };
  refsReply = () => ({ status: 200, body: { refs: [], count: 0, by_ref: BY_REF } });
  globalThis.fetch = vi.fn(async (input: string) => {
    const url = String(input);
    if (url.includes('/project.kc/deploy/refs')) {
      const r = refsReply();
      return reply(r.status, r.body);
    }
    if (url.includes('/project.kc/deploy')) return reply(200, { memory: DEPLOY });
    if (url.includes('/project.kc/gone')) return reply(404, { error: 'not found', code: 'not_found' });
    if (url.includes('/api/memory')) return reply(200, { memories: [DEPLOY] });
    return reply(200, {});
  }) as unknown as typeof fetch;
});

afterEach(() => {
  globalThis.fetch = realFetch;
  serverMode.value = realMode;
  selectMemory(null);
  toasts.value = [];
  navigate('/');
});

/** The visible desktop pane (a closed phone sheet holds a hidden copy). */
const pane = () => document.querySelector('.mem-detail-pane') as HTMLElement;

const fetchedUrls = () =>
  (globalThis.fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.map(([u]) => String(u));

/** Follow the link, and wait for the visible detail pane. (The closed phone
 *  sheet renders a hidden copy first, so wait on an accessible element.) */
async function openDeploy() {
  navigate('/memory?namespace=project.kc&key=deploy');
  render(<MemoryRoute />);
  await screen.findByRole('tab', { name: /Used by/ });
  expect(document.querySelector('.md-ns')?.textContent).toBe('project.kc.deploy');
}

describe('Memory tab deep link', () => {
  it('opens the linked memory once, then clears the link', async () => {
    await openDeploy();
    expect(fetchedUrls().filter((u) => u.endsWith('/api/memory/project.kc/deploy'))).toHaveLength(1);
    await waitFor(() => expect(currentSearch.value).toBe(''));
  });

  it('says plainly when the linked memory is gone', async () => {
    navigate('/memory?namespace=project.kc&key=gone');
    render(<MemoryRoute />);
    await waitFor(() => expect(toasts.value.map((t) => t.message))
      .toContain('That memory no longer exists.'));
  });

  it('counts only real use, and says what the number means', async () => {
    await openDeploy();
    const used = within(pane()).getByText(/used 3 times/);
    expect(used.getAttribute('title')).toContain("Opening it here doesn't count.");
    expect(document.body.textContent).not.toContain('reads');
  });
});

describe('Used by tab', () => {
  it('lists who used it, how and when, linking to builds and chats that still exist', async () => {
    await openDeploy();
    fireEvent.click(screen.getByRole('tab', { name: /Used by/ }));
    const build = await screen.findByRole('link', { name: 'Fix login' });
    expect(build.getAttribute('href')).toContain('/tasks/b-1');
    // Says what each one is, so a Build and a chat can't be mixed up.
    expect(build.parentElement?.textContent).toBe('BuildFix login');
    expect(screen.getByRole('link', { name: 'Release chat' }).parentElement?.textContent)
      .toBe('ChatRelease chat');
    expect(screen.getByRole('link', { name: 'Release chat' }).getAttribute('href'))
      .toContain('/hypervisor/c-1');
    expect(screen.getByText('Deleted build').tagName).toBe('SPAN');
    expect(screen.getByText('Looked up ×2 · in 3 searches · 2h ago')).toBeInTheDocument();
    expect(screen.getByText(/Opened 3 times/)).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: 'Used by (4)' })).toBeInTheDocument();
  });

  it('shows one line and a Retry when loading fails', async () => {
    refsReply = () => ({ status: 500, body: { error: 'boom', code: 'internal' } });
    await openDeploy();
    fireEvent.click(screen.getByRole('tab', { name: /Used by/ }));
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain("Couldn't load who used it.");
    refsReply = () => ({ status: 200, body: { by_ref: [] } });
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(await screen.findByText('No build or chat has used this yet.')).toBeInTheDocument();
  });
});
