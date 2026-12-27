import { act, cleanup, render, screen, waitFor, fireEvent } from '@testing-library/preact';
import { options } from 'preact';
import { describe, expect, it, afterEach, vi } from 'vitest';
import { BuildChip } from './BuildChip';
import { LinkedWork } from './LinkedWork';
import { linkedBuilds, publishLinkedBuilds, resetLinkedBuildsFor } from './linkedBuilds';
import { currentPath } from '../../store/router';
import type { LinkedItem } from '../../api/hypervisor';

const realFetch = globalThis.fetch;
const NOW = Date.now() / 1000;

afterEach(() => {
  globalThis.fetch = realFetch;
  vi.restoreAllMocks();
  cleanup();
  resetLinkedBuildsFor('');
});

/** Every request the page makes; the answer is whatever `state.items` holds. */
function serve(state: { items: LinkedItem[] }) {
  const fn = vi.fn(async (url: RequestInfo | URL) => {
    expect(String(url)).toContain('/api/hypervisor/threads/th1/linked');
    return {
      ok: true,
      status: 200,
      headers: { get: () => 'application/json' },
      json: async () => ({ thread_id: 'th1', items: state.items, counts: {} }),
    } as unknown as Response;
  });
  globalThis.fetch = fn as unknown as typeof fetch;
  return fn;
}

const running: LinkedItem = {
  kind: 'build', id: 'build:t-run', task_id: 't-run', title: 'Add dark mode',
  status: 'running', phase: 'running', failed: false, created_at: NOW - 900,
  ended_at: null, assistant: 'claude', model: '', branch: 'kc/dark', worktree: '',
  waiting_reason: '', watched: true, pr: null, linked_by: 'origin',
};
const waiting: LinkedItem = { ...running, id: 'build:t-wait', task_id: 't-wait', title: 'Fix login', status: 'waiting-for-input', phase: 'waiting' };
const failed: LinkedItem = { ...running, id: 'build:t-bad', task_id: 't-bad', title: 'Bump deps', status: 'error', phase: 'done', failed: true, ended_at: NOW - 30 };

function Page({ ids }: { ids: (string | undefined)[] }) {
  return (
    <>
      <LinkedWork threadId="th1" running={false} />
      {ids.map((id, i) => <BuildChip key={i} taskId={id} />)}
    </>
  );
}

const chip = (taskId: string) => document.querySelector(`.hv-bchip[data-task-id="${taskId}"]`) as HTMLAnchorElement;

describe('BuildChip (#1159)', () => {
  it('shows the Build title and its live status from Linked work', async () => {
    serve({ items: [running, waiting, failed] });
    render(<Page ids={['t-run', 't-wait', 't-bad']} />);
    await waitFor(() => expect(chip('t-run').textContent).toContain('Add dark mode'));
    expect(chip('t-run').querySelector('.hv-lw-dot--running')).toBeTruthy();
    expect(chip('t-run').textContent).toContain('running');
    expect(chip('t-bad').querySelector('.hv-lw-dot--failed')).toBeTruthy();
    // A Build waiting for input is highlighted, as its Linked work row is.
    expect(chip('t-wait').classList.contains('hv-bchip--needs')).toBe(true);
    expect(chip('t-wait').textContent).toContain('needs you');
    expect(chip('t-run').classList.contains('hv-bchip--needs')).toBe(false);
  });

  it('a Build missing from the list shows its id, a neutral dot, and still opens', async () => {
    serve({ items: [running] });
    render(<Page ids={['t-run', 't-gone']} />);
    await waitFor(() => expect(chip('t-run').textContent).toContain('Add dark mode'));
    const gone = chip('t-gone');
    expect(gone.textContent).toContain('t-gone');
    expect(gone.querySelector('.hv-lw-dot--unknown')).toBeTruthy();
    expect(gone.classList.contains('hv-bchip--unlinked')).toBe(true);
    expect(gone.getAttribute('href')).toContain('/tasks/t-gone');
  });

  it('a call with no result yet shows a starting chip that is not a link', () => {
    serve({ items: [] });
    render(<BuildChip />);
    const el = document.querySelector('.hv-bchip--starting') as HTMLElement;
    expect(el.tagName).toBe('SPAN');
    expect(el.textContent).toContain('starting…');
  });

  it('opens the Build in-app on a plain click, and leaves ⌘- and middle-click to the browser', async () => {
    serve({ items: [running] });
    render(<Page ids={['t-run']} />);
    await waitFor(() => expect(chip('t-run').textContent).toContain('Add dark mode'));
    const link = chip('t-run');
    expect(link.getAttribute('href')).toContain('/tasks/t-run');
    const metaClick = new MouseEvent('click', { bubbles: true, cancelable: true, metaKey: true });
    link.dispatchEvent(metaClick);
    expect(metaClick.defaultPrevented).toBe(false);
    const middle = new MouseEvent('click', { bubbles: true, cancelable: true, button: 1 });
    link.dispatchEvent(middle);
    expect(middle.defaultPrevented).toBe(false);
    currentPath.value = '/';
    fireEvent.click(link);
    expect(currentPath.value).toBe('/tasks/t-run');
  });

  it('adds no request per chip: ten chips fetch exactly what Linked work alone does', async () => {
    const alone = serve({ items: [running] });
    const a = render(<LinkedWork threadId="th1" running={false} />);
    await screen.findByRole('button', { name: /Linked work/ });
    await act(async () => { await new Promise((r) => setTimeout(r, 30)); });
    const baseline = alone.mock.calls.length;
    a.unmount();

    const withChips = serve({ items: [running] });
    render(<Page ids={Array.from({ length: 10 }, (_, i) => (i % 2 ? 't-run' : `t-${i}`))} />);
    await waitFor(() => expect(chip('t-run').textContent).toContain('Add dark mode'));
    await act(async () => { await new Promise((r) => setTimeout(r, 30)); });
    expect(baseline).toBeGreaterThan(0);
    expect(withChips.mock.calls.length).toBe(baseline);
    expect(withChips.mock.calls.every(([u]) => String(u).includes('/threads/th1/linked'))).toBe(true);
  });

  it('re-renders only when the linked data actually changes (#833)', async () => {
    const state = { items: [running] as LinkedItem[] };
    const fetchFn = serve(state);
    let chipRenders = 0;
    const prev = options.diffed;
    options.diffed = (vnode) => {
      if (vnode.type === BuildChip) chipRenders += 1;
      prev?.(vnode);
    };
    try {
      const { rerender } = render(<LinkedWork threadId="th1" running={false} />);
      render(<BuildChip taskId="t-run" />, { container: document.body.appendChild(document.createElement('div')) });
      await waitFor(() => expect(chip('t-run').textContent).toContain('Add dark mode'));
      await act(async () => { await new Promise((r) => setTimeout(r, 20)); });
      const settled = chipRenders;
      const before = linkedBuilds.value;
      // A reload with the same answer publishes nothing and renders no chip.
      rerender(<LinkedWork threadId="th1" running={true} />);
      await waitFor(() => expect(fetchFn.mock.calls.length).toBeGreaterThanOrEqual(2));
      await act(async () => { await new Promise((r) => setTimeout(r, 20)); });
      expect(linkedBuilds.value).toBe(before);
      expect(chipRenders).toBe(settled);
      // A real change does reach the chip.
      state.items = [{ ...running, status: 'completed', phase: 'done', ended_at: NOW }];
      rerender(<LinkedWork threadId="th1" running={false} />);
      await waitFor(() => expect(chip('t-run').querySelector('.hv-lw-dot--done')).toBeTruthy());
      expect(chipRenders).toBe(settled + 1);
    } finally {
      options.diffed = prev;
    }
  });

  it('a newly opened chat starts from an empty index, and a closed chat\'s late answer is dropped', async () => {
    publishLinkedBuilds('th0', [running]);
    let release: (r: Response) => void = () => {};
    globalThis.fetch = vi.fn(() => new Promise<Response>((r) => { release = r; })) as unknown as typeof fetch;
    const page = render(<LinkedWork threadId="th1" running={false} />);
    expect(linkedBuilds.value).toEqual({ threadId: 'th1', byTask: new Map() });
    await waitFor(() => expect(globalThis.fetch).toHaveBeenCalled());
    page.unmount();
    release({
      ok: true, status: 200, headers: { get: () => 'application/json' },
      json: async () => ({ thread_id: 'th1', items: [running], counts: {} }),
    } as unknown as Response);
    await act(async () => { await new Promise((r) => setTimeout(r, 20)); });
    expect(linkedBuilds.value.byTask.size).toBe(0);
    // A remount of the same chat keeps its index and writes nothing.
    publishLinkedBuilds('th1', [running]);
    const held = linkedBuilds.value;
    resetLinkedBuildsFor('th1');
    expect(linkedBuilds.value).toBe(held);
  });
});
