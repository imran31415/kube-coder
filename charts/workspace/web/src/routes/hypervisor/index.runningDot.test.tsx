import { act, cleanup, render, screen } from '@testing-library/preact';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { HypervisorRoute } from './index';
import { closeThread, threads, selectedProject } from '../../store/hypervisor';
import { _resetProjectsForTest } from '../../store/projects';
import { currentPath } from '../../store/router';
import type { HypervisorThread } from '../../api/hypervisor';

/**
 * A chat with a live turn blinks a green dot in the list, and only that chat
 * (#1124). The open chat's header dot uses the same class as its row, and the
 * list's 5s poll turns a background chat's dot on and off with no refresh.
 */

const NOW = 1_800_000_000_000;
let serverThreads: HypervisorThread[];
const originalFetch = globalThis.fetch;

function thread(id: string, title: string, status: HypervisorThread['status']): HypervisorThread {
  return { id, title, assistant: 'claude', status, created_at: NOW / 1000, updated_at: NOW / 1000 };
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.setSystemTime(NOW);
  localStorage.clear();
  _resetProjectsForTest();
  threads.value = [];
  selectedProject.value = '';
  currentPath.value = '/hypervisor/open';
  Object.defineProperty(document, 'visibilityState', { value: 'visible', configurable: true });
  serverThreads = [
    thread('open', 'Open chat', 'running'),
    thread('busy', 'Busy chat', 'running'),
    thread('quiet', 'Quiet chat', 'idle'),
    thread('broken', 'Broken chat', 'error'),
  ];
  globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
    const path = String(input).split('?')[0];
    let payload: unknown = {};
    if (path.endsWith('/api/hypervisor/config')) payload = {
      enabled: true, defaultAssistant: 'claude', workdir: '/tmp',
      assistants: [{ id: 'claude', label: 'Claude Code' }],
    };
    else if (path.endsWith('/api/hypervisor/threads')) payload = { threads: [...serverThreads] };
    else if (path.includes('/api/hypervisor/threads/')) payload = {
      thread: serverThreads.find(t => t.id === path.split('/').pop()), events: [], source: 'capture',
    };
    else if (path.endsWith('/api/projects')) payload = { projects: [] };
    else if (path.endsWith('/api/workspace/dirs')) payload = { dirs: [] };
    return new Response(JSON.stringify(payload), { headers: { 'Content-Type': 'application/json' } });
  }) as typeof fetch;
});

afterEach(() => {
  cleanup();
  closeThread();
  _resetProjectsForTest();
  globalThis.fetch = originalFetch;
  vi.useRealTimers();
  localStorage.clear();
});

async function tick(ms = 0) {
  await act(async () => { await vi.advanceTimersByTimeAsync(ms); });
}

/** The status dot inside the list row titled `title`. */
function rowDot(title: string): Element {
  const row = screen.getByTitle(title).closest('.hv-thread');
  const dot = row?.querySelector('.hv-dot');
  if (!dot) throw new Error(`no dot in row ${title}`);
  return dot;
}

function setStatus(id: string, status: HypervisorThread['status']) {
  serverThreads = serverThreads.map(t => (t.id === id ? { ...t, status } : t));
}

describe('running chat dot (#1124)', () => {
  it('marks every running row and no other', async () => {
    render(<HypervisorRoute />);
    await tick();
    expect(rowDot('Open chat')).toHaveClass('hv-dot-running');
    expect(rowDot('Busy chat')).toHaveClass('hv-dot-running');
    for (const title of ['Quiet chat', 'Broken chat']) {
      expect(rowDot(title)).not.toHaveClass('hv-dot-running');
    }
    expect(rowDot('Quiet chat')).toHaveClass('hv-dot-idle');
    expect(rowDot('Broken chat')).toHaveClass('hv-dot-error');
    // The dot is decorative; the status is read out from the row's text.
    expect(rowDot('Busy chat')).toHaveAttribute('aria-hidden', 'true');
    const busyRow = screen.getByTitle('Busy chat');
    expect(busyRow.querySelector('.sr-only')).toHaveTextContent('running');
  });

  it("gives the open chat's header dot the same class as its row", async () => {
    const { container } = render(<HypervisorRoute />);
    await tick();
    const header = container.querySelector('.hv-topbar > .hv-dot');
    expect(header).toHaveClass('hv-dot-running');
    expect(header).toHaveAttribute('aria-label', 'Status: thinking');

    setStatus('open', 'idle');
    await tick(5100);
    expect(container.querySelector('.hv-topbar > .hv-dot')).not.toHaveClass('hv-dot-running');
    expect(rowDot('Open chat')).not.toHaveClass('hv-dot-running');
  });

  it('turns a background chat on and off from the list poll, no refresh', async () => {
    render(<HypervisorRoute />);
    await tick();
    expect(rowDot('Quiet chat')).not.toHaveClass('hv-dot-running');

    setStatus('quiet', 'running');
    await tick(5100);
    expect(rowDot('Quiet chat')).toHaveClass('hv-dot-running');

    setStatus('quiet', 'idle');
    await tick(5100);
    expect(rowDot('Quiet chat')).not.toHaveClass('hv-dot-running');
  });
});

describe('running dot styles (#1124)', () => {
  const css = readFileSync(
    join(dirname(fileURLToPath(import.meta.url)), 'hypervisor.css'),
    'utf8',
  );
  /** Body of the LAST top-level rule for `selector` (later rules win). */
  function lastRule(sheet: string, selector: string): string {
    const re = new RegExp(`(^|\\n)${selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}\\s*\\{([^}]*)\\}`, 'g');
    let body = '';
    for (const m of sheet.matchAll(re)) body = m[2];
    return body;
  }

  it('blinks the running dot with an opacity + scale keyframe', () => {
    expect(lastRule(css, '.hv-dot-running')).toMatch(/animation:\s*hv-blink\b/);
    const keyframes = css.match(/@keyframes hv-blink\s*\{([\s\S]*?)\n\}/)?.[1] ?? '';
    expect(keyframes).toMatch(/opacity:\s*0\.\d/);
    expect(keyframes).toMatch(/transform:\s*scale\(/);
  });

  it('animates no other status', () => {
    for (const sel of ['.hv-dot', '.hv-dot-idle', '.hv-dot-waiting-for-input', '.hv-dot-error', '.hv-dot-deleted']) {
      expect(lastRule(css, sel)).not.toMatch(/animation/);
    }
  });

  it('falls back to a still, ringed dot under reduced motion', () => {
    const block = css.match(/@media \(prefers-reduced-motion: reduce\)\s*\{\s*\.hv-dot-running\s*\{([^}]*)\}/)?.[1] ?? '';
    expect(block).toMatch(/animation:\s*none/);
    expect(block).toMatch(/box-shadow:[^;]*var\(--success\)/);
  });
});
