import { fireEvent, render, screen, waitFor, within } from '@testing-library/preact';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { MemoryRoute } from './index';
import {
  memoryDraft,
  needsReviewOnly,
  selectMemory,
  memories,
} from '../../store/memory';
import { drawerOpen } from '../../store/ui';
import { navigate } from '../../store/router';
import { serverMode } from '../../store/server-mode';
import { _resetProjectsForTest } from '../../store/projects';

// #956: memories an agent reported wrong or stale, or that name missing
// files, are easy to find and to settle; a replaced memory says so; another
// page can open a pre-filled New-memory form.

vi.mock('./MemoryGraph', () => ({ MemoryGraph: () => null }));

const hourAgo = Date.now() / 1000 - 3600;
const FLAGGED = {
  id: 7, namespace: 'project.kc', key: 'deploy', value: 'ship with kubectl apply',
  kind: 'semantic', importance: 0.5, version: 2, updated_at: 1, confidence: 0.5,
  review_verdict: 'wrong', review_note: 'we use helm now', review_at: hourAgo,
  review_by: 'task:b-1',
};
const RESOLVED = { ...FLAGGED, confidence: 1, review_verdict: null, review_note: null,
  review_at: null, review_by: null };
const MISSING = {
  id: 8, namespace: 'project.kc', key: 'paths', value: 'config at /home/dev/gone.yaml',
  kind: 'semantic', importance: 0.5, version: 1, updated_at: 1,
  stale_refs: ['/home/dev/gone.yaml'],
};
const PLAIN = { id: 9, namespace: 'project.kc', key: 'plain', value: 'all good',
  kind: 'semantic', importance: 0.5, version: 1, updated_at: 1 };
/** Flagged long ago: only the needs_review list carries it. */
const OLD_FLAGGED = { ...FLAGGED, id: 10, key: 'ancient', review_verdict: 'stale',
  review_note: '', review_by: 'thread:c-1' };

let detail: unknown;
let reviewReply: () => { status: number; body: unknown };
const posts: { url: string; body: unknown }[] = [];
const realFetch = globalThis.fetch;
const realMode = serverMode.value;

function reply(status: number, body: unknown) {
  return {
    ok: status < 400, status, statusText: status >= 400 ? 'Error' : 'OK',
    headers: { get: () => 'application/json' }, json: async () => body,
  };
}

beforeEach(() => {
  _resetProjectsForTest();
  serverMode.value = { readOnly: false, authed: true, authMode: 'basic', demoShowAll: false };
  detail = FLAGGED;
  posts.length = 0;
  reviewReply = () => ({ status: 200, body: { memory: RESOLVED } });
  globalThis.fetch = vi.fn(async (input: string, init?: RequestInit) => {
    const url = String(input);
    if (init?.method === 'POST') {
      posts.push({ url, body: JSON.parse(String(init.body)) });
      if (url.endsWith('/project.kc/deploy/review')) {
        const r = reviewReply();
        if (r.status === 200) detail = RESOLVED;
        return reply(r.status, r.body);
      }
      return reply(200, { memory: { ...PLAIN, id: 11, key: 'saved' } });
    }
    if (url.includes('/project.kc/deploy/relations')) {
      return reply(200, { relations: [
        { id: 1, kind: 'supersedes', weight: 1, created_at: 0, direction: 'out',
          other_namespace: 'project.kc', other_key: 'old-deploy', other_deleted: true },
        { id: 2, kind: 'supersedes', weight: 1, created_at: 0, direction: 'in',
          other_namespace: 'project.kc', other_key: 'deploy-v3', other_deleted: false },
      ] });
    }
    if (url.includes('/project.kc/deploy')) return reply(200, { memory: detail });
    if (url.includes('/project.kc/paths')) return reply(200, { memory: MISSING });
    if (url.includes('needs_review=1')) return reply(200, { memories: [FLAGGED, OLD_FLAGGED] });
    if (url.includes('/api/memory')) return reply(200, { memories: [FLAGGED, MISSING, PLAIN] });
    return reply(200, {});
  }) as unknown as typeof fetch;
});

afterEach(() => {
  globalThis.fetch = realFetch;
  serverMode.value = realMode;
  selectMemory(null);
  needsReviewOnly.value = false;
  memoryDraft.value = null;
  drawerOpen.value = null;
  memories.value = [];
  navigate('/');
});

/** The visible desktop pane (a closed phone sheet holds a hidden copy). */
const pane = () => document.querySelector('.mem-detail-pane') as HTMLElement;

/** Follow a link to one memory and wait for the visible detail pane (the
 *  closed phone sheet renders a hidden copy first). */
async function open(key: string) {
  navigate(`/memory?namespace=project.kc&key=${key}`);
  render(<MemoryRoute />);
  await screen.findByRole('tab', { name: /Used by/ });
  await waitFor(() => expect(pane().querySelector('.md-ns')?.textContent)
    .toBe(`project.kc.${key}`));
}

describe('Needs review', () => {
  it('counts flagged and missing-file memories, old flagged ones included', async () => {
    render(<MemoryRoute />);
    const chip = await screen.findByRole('button', { name: 'Needs review (3)' });
    expect(within(document.querySelector('.mem-list') as HTMLElement)
      .getByText('Marked wrong')).toBeInTheDocument();
    expect(screen.getAllByText('Missing file').length).toBeGreaterThan(0);

    fireEvent.click(chip);
    expect(chip.getAttribute('aria-pressed')).toBe('true');
    const rows = [...document.querySelectorAll('.mem-row-ns')].map((r) => r.textContent);
    expect(rows).toEqual(['project.kc.deploy', 'project.kc.paths', 'project.kc.ancient']);
  });

  it('has no chip when nothing needs a look', async () => {
    globalThis.fetch = vi.fn(async (input: string) => reply(200, {
      memories: String(input).includes('needs_review=1') ? [] : [PLAIN],
    })) as unknown as typeof fetch;
    render(<MemoryRoute />);
    await screen.findByText('project.kc.plain');
    expect(screen.queryByRole('button', { name: /Needs review/ })).toBeNull();
  });
});

describe('Review notice', () => {
  it('says who reported it, when and why, and "Looks right" clears it', async () => {
    await open('deploy');
    const notice = pane().querySelector('.md-review') as HTMLElement;
    expect(notice.querySelector('.md-review-line')?.textContent)
      .toBe('Marked wrong by a Build · 1h ago: we use helm now');
    expect(within(notice).getByRole('link', { name: 'a Build' }).getAttribute('href'))
      .toContain('/tasks/b-1');

    fireEvent.click(within(pane()).getByRole('button', { name: 'Looks right' }));
    await waitFor(() => expect(pane().querySelector('.md-review')).toBeNull());
    expect(posts).toEqual([{ url: expect.stringContaining('/api/memory/project.kc/deploy/review'),
      body: { action: 'resolve' } }]);
  });

  it('a failure is one line with Retry', async () => {
    reviewReply = () => ({ status: 500, body: { error: 'disk', code: 'internal' } });
    await open('deploy');
    fireEvent.click(within(pane()).getByRole('button', { name: 'Looks right' }));
    const alert = await within(pane()).findByRole('alert');
    expect(alert.textContent).toBe("Couldn't save that. Retry");

    reviewReply = () => ({ status: 200, body: { memory: RESOLVED } });
    fireEvent.click(within(alert).getByRole('button', { name: 'Retry' }));
    await waitFor(() => expect(pane().querySelector('.md-review')).toBeNull());
  });

  it('says plainly when the memory is gone', async () => {
    reviewReply = () => ({ status: 404, body: { error: 'This memory no longer exists.',
      code: 'not_found' } });
    await open('deploy');
    fireEvent.click(within(pane()).getByRole('button', { name: 'Looks right' }));
    expect((await within(pane()).findByRole('alert')).textContent)
      .toContain('This memory no longer exists.');
  });

  it('names missing files, with Edit but no "Looks right"', async () => {
    await open('paths');
    const notice = pane().querySelector('.md-review') as HTMLElement;
    expect(notice.textContent).toContain('Names files that no longer exist: /home/dev/gone.yaml');
    expect(within(notice).queryByRole('button', { name: 'Looks right' })).toBeNull();
    expect(within(notice).getByRole('button', { name: 'Edit' })).toBeInTheDocument();
  });
});

describe('Replaced memories', () => {
  it('reads "Replaces" and "Replaced by", and does not link a deleted one', async () => {
    await open('deploy');
    fireEvent.click(within(pane()).getByRole('tab', { name: /Relations/ }));
    const replaces = await within(pane()).findByText('project.kc.old-deploy (deleted)');
    expect(replaces.tagName).toBe('SPAN');
    expect(replaces.parentElement?.textContent).toContain('Replaces project.kc.old-deploy');
    const newer = within(pane()).getByRole('link', { name: 'project.kc.deploy-v3' });
    expect(newer.getAttribute('href')).toContain('/memory?namespace=project.kc&key=deploy-v3');
    expect(newer.parentElement?.textContent).toContain('Replaced by project.kc.deploy-v3');
  });
});

describe('Draft from another page', () => {
  it('opens a pre-filled New-memory form once and saves tags as the server expects', async () => {
    memoryDraft.value = {
      namespace: 'project.kc.failures', key: 'gh-401', kind: 'semantic', importance: 0.7,
      value: 'Symptom: push 401\nCause: stale token\nFix: ', tags: ['failure'],
    };
    render(<MemoryRoute />);
    const value = await screen.findByDisplayValue(/Symptom: push 401/);
    expect(memoryDraft.value).toBeNull();
    expect(screen.getByRole('heading', { name: 'New memory' })).toBeInTheDocument();

    fireEvent.input(value, { target: { value: 'Symptom: push 401\nCause: stale token\nFix: relogin' } });
    fireEvent.submit(value.closest('form') as HTMLFormElement);
    await waitFor(() => expect(posts.length).toBe(1));
    expect(posts[0].body).toMatchObject({
      namespace: 'project.kc.failures', key: 'gh-401', tags: 'failure',
      value: 'Symptom: push 401\nCause: stale token\nFix: relogin',
    });
  });
});
