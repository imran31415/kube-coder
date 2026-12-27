import { act, render, screen, waitFor, fireEvent } from '@testing-library/preact';
import { options } from 'preact';
import { describe, expect, it, afterEach, vi } from 'vitest';
import { LinkedWork, jumpToWatcherTurn } from './LinkedWork';
import { currentPath } from '../../store/router';
import type { LinkedItem } from '../../api/hypervisor';

const realFetch = globalThis.fetch;
const NOW = Date.now() / 1000;

afterEach(() => {
  globalThis.fetch = realFetch;
  vi.restoreAllMocks();
  document.body.innerHTML = '';
});

function serve(items: LinkedItem[]) {
  const fn = vi.fn(async (url: RequestInfo | URL) => {
    expect(String(url)).toContain('/api/hypervisor/threads/th1/linked');
    return {
      ok: true,
      status: 200,
      headers: { get: () => 'application/json' },
      json: async () => ({ thread_id: 'th1', items, counts: {} }),
    } as unknown as Response;
  });
  globalThis.fetch = fn as unknown as typeof fetch;
  return fn;
}

const waitingBuild: LinkedItem = {
  kind: 'build', id: 'build:t-wait', task_id: 't-wait', title: 'Add dark mode',
  status: 'waiting-for-input', phase: 'waiting', failed: false, created_at: NOW - 900,
  ended_at: null, assistant: 'claude', model: '', branch: 'kc/dark', worktree: '',
  waiting_reason: '', watched: true, pr: null, linked_by: 'origin',
};
const doneBuild: LinkedItem = {
  ...waitingBuild, id: 'build:t-done', task_id: 't-done', title: 'Fix the chart',
  status: 'completed', phase: 'done', created_at: NOW - 600, ended_at: NOW - 60,
  watched: false, pr: { number: 42, url: 'https://github.com/o/r/pull/42', repo: 'o/r' },
};
const oldBuild: LinkedItem = {
  ...doneBuild, id: 'build:t-old', task_id: 't-old', title: 'Old work',
  created_at: NOW - 3 * 86400, ended_at: NOW - 2 * 86400, pr: null,
};
const watcherRow: LinkedItem = {
  kind: 'watcher', id: 'watcher:w1', watcher_id: 'w1', watcher_kind: 'command',
  title: 'CI goes green', target: 'gh pr checks 42', note: 'CI goes green', state: 'delivered',
  phase: 'done', failed: false, outcome: 'command exited 0', created_at: NOW - 300,
  ended_at: NOW - 30, expires_at: NOW + 3000, fired_at: NOW - 40, delivered_turn: true, timed_out: false,
};

describe('LinkedWork (#1157)', () => {
  it('renders nothing at all when the chat has no linked work', async () => {
    const fetchFn = serve([]);
    const { container } = render(<LinkedWork threadId="th1" running={false} />);
    await waitFor(() => expect(fetchFn).toHaveBeenCalled());
    expect(container.innerHTML).toBe('');
  });

  it('shows a summary collapsed, and the waiting Build first when expanded', async () => {
    serve([doneBuild, waitingBuild, watcherRow]);
    render(<LinkedWork threadId="th1" running={false} />);
    const head = await screen.findByRole('button', { name: /Linked work/ });
    expect(head.textContent).toContain('1 waiting · 2 done');
    expect(screen.queryByText('Add dark mode')).toBeNull();
    fireEvent.click(head);
    const names = Array.from(document.querySelectorAll('.hv-lw-name')).map((n) => n.textContent);
    expect(names).toEqual(['Add dark mode', 'CI goes green', 'Fix the chart']);
    expect(document.querySelector('.hv-lw-row--needs')?.textContent).toContain('needs you');
    const pr = screen.getByTitle('Pull request o/r#42') as HTMLAnchorElement;
    expect(pr.href).toBe('https://github.com/o/r/pull/42');
  });

  it('folds items that ended over 24h ago behind "Show N earlier"', async () => {
    serve([doneBuild, oldBuild]);
    render(<LinkedWork threadId="th1" running={false} />);
    fireEvent.click(await screen.findByRole('button', { name: /Linked work/ }));
    expect(screen.queryByText('Old work')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Show 1 earlier' }));
    expect(screen.getByText('Old work')).toBeTruthy();
  });

  it('opens the Build in-app on a plain click, and leaves ⌘-click to the browser', async () => {
    serve([waitingBuild]);
    render(<LinkedWork threadId="th1" running={false} />);
    fireEvent.click(await screen.findByRole('button', { name: /Linked work/ }));
    const link = screen.getByTitle('Open build: Add dark mode') as HTMLAnchorElement;
    expect(link.getAttribute('href')).toContain('/tasks/t-wait');
    const metaClick = new MouseEvent('click', { bubbles: true, cancelable: true, metaKey: true });
    link.dispatchEvent(metaClick);
    expect(metaClick.defaultPrevented).toBe(false);
    fireEvent.click(link);
    expect(currentPath.value).toBe('/tasks/t-wait');
  });

  it('a watcher row shows its target and jumps to the turn it started', async () => {
    serve([watcherRow]);
    const bubble = document.createElement('div');
    bubble.innerHTML = '<div class="hv-transcript"><div class="hv-msg hv-msg-user"><div class="hv-bubble">'
      + '[Hypervisor watcher fired] Your command watcher w1 on "gh pr checks 42"</div></div></div>';
    document.body.appendChild(bubble);
    const scroll = vi.fn();
    (bubble.querySelector('.hv-bubble') as HTMLElement).scrollIntoView = scroll;
    render(<LinkedWork threadId="th1" running={false} />);
    fireEvent.click(await screen.findByRole('button', { name: /Linked work/ }));
    fireEvent.click(screen.getByRole('button', { name: /CI goes green/ }));
    expect(screen.getByText('gh pr checks 42')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Show the turn it started' }));
    expect(scroll).toHaveBeenCalled();
    expect(jumpToWatcherTurn('nope')).toBe(false);
  });

  it('an older answer that lands last does not overwrite a newer one', async () => {
    const reads: string[] = [];
    const respond = (tag: string, items: LinkedItem[]) => ({
      ok: true,
      status: 200,
      headers: { get: () => 'application/json' },
      json: async () => {
        reads.push(tag);
        return { thread_id: 'th1', items, counts: {} };
      },
    }) as unknown as Response;
    let releaseOld: (r: Response) => void = () => {};
    let calls = 0;
    globalThis.fetch = vi.fn(async () => {
      calls += 1;
      if (calls === 1) return new Promise<Response>((r) => { releaseOld = r; });
      if (calls === 2) return respond('new', [doneBuild]);
      // Later polls never answer, so nothing can paper over a stale write.
      return new Promise<Response>(() => {});
    }) as unknown as typeof fetch;
    const { rerender } = render(<LinkedWork threadId="th1" running={false} />);
    await waitFor(() => expect(calls).toBe(1));
    // The turn ends: a second, newer request answers first.
    rerender(<LinkedWork threadId="th1" running={true} />);
    const head = await screen.findByRole('button', { name: /Linked work/ });
    expect(head.textContent).toContain('1 done');
    // Now the first (older) request lands, and is read in full.
    releaseOld(respond('old', [waitingBuild]));
    await waitFor(() => expect(reads).toContain('old'));
    await act(async () => { await new Promise((r) => setTimeout(r, 50)); });
    expect(screen.getByRole('button', { name: /Linked work/ }).textContent).toContain('1 done');
  });

  it('a poll that changed nothing does not re-render (#833)', async () => {
    const fetchFn = serve([waitingBuild]);
    let renders = 0;
    const prev = options.diffed;
    options.diffed = (vnode) => {
      if (vnode.type === LinkedWork) renders += 1;
      prev?.(vnode);
    };
    try {
      const { rerender } = render(<LinkedWork threadId="th1" running={false} />);
      await screen.findByRole('button', { name: /Linked work/ });
      // The prop change is one render; the reload it triggers returns the
      // same answer and must not add another.
      rerender(<LinkedWork threadId="th1" running={true} />);
      await waitFor(() => expect(fetchFn.mock.calls.length).toBeGreaterThanOrEqual(2));
      await new Promise((r) => setTimeout(r, 20));
      const settled = renders;
      expect(settled).toBe(3); // empty, loaded, prop change
    } finally {
      options.diffed = prev;
    }
  });
});
