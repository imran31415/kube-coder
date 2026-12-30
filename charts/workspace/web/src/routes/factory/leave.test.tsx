import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, screen, cleanup, waitFor, within } from '@testing-library/preact';
import type { DashboardEvent } from '../../api/events';

// Every live subscription to the event stream, so a test can see that leaving
// the page left nothing listening.
const stream = vi.hoisted(() => ({
  handlers: new Set<(ev: DashboardEvent) => void>(),
}));
vi.mock('../../api/events', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api/events')>();
  return {
    ...actual,
    subscribeEvents: (h: (ev: DashboardEvent) => void) => {
      stream.handlers.add(h);
      return () => {
        stream.handlers.delete(h);
      };
    },
  };
});

import { FactoryRoute } from './index';
import { navigate } from '../../store/router';
import { serverMode, serverModeLoaded } from '../../store/server-mode';
import { _resetBoardsForTest } from '../../store/boards';
import {
  missionPulse,
  missionSummary,
  stopMissionPolling,
  stopMissionSummaryPolling,
} from '../../store/mission';
import { eventStreamConnected } from '../../api/events';

const realFetch = globalThis.fetch;
const initialMode = serverMode.value;

const BOARDS = [
  {
    id: 'splitpot', vendor: 'github', display_name: 'splitpot',
    base_url: 'https://api.github.com', credential_ref: '', credential_set: true,
  },
];

function reply(body: unknown) {
  return {
    ok: true,
    status: 200,
    headers: { get: () => 'application/json' },
    json: async () => body,
    text: async () => JSON.stringify(body),
  };
}

function fakeFetch(input: RequestInfo | URL) {
  const url = String(input);
  if (url.includes('/api/missioncontrol/queue')) {
    return Promise.resolve(
      reply({
        cards: [],
        pulse: {
          running: 0, waiting: 1, needs_you: 1, review: 0, done_today: 0,
          oldest_wait_s: 0, generated_at: 1,
        },
      }),
    );
  }
  if (url.includes('/api/missioncontrol/summary')) {
    return Promise.resolve(reply({ waiting: 1, needs_you: 1 }));
  }
  if (/\/api\/boards(\?|$)/.test(url)) return Promise.resolve(reply({ boards: BOARDS }));
  if (url.includes('/items')) return Promise.resolve(reply({ items: [], complete: true }));
  if (url.includes('/review')) return Promise.resolve(reply({ groups: [], total: 0, open: 0 }));
  if (url.includes('/runs')) return Promise.resolve(reply({ runs: [] }));
  return Promise.resolve(reply({}));
}

function asked(): string[] {
  return (globalThis.fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.map((c) =>
    String(c[0]),
  );
}

/** Reads the left list makes on its own: the waiting counts and the sources. */
function railReads(): string[] {
  return asked().filter((u) => u.includes('/api/missioncontrol/') || /\/api\/boards(\?|$)/.test(u));
}

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  localStorage.clear();
  _resetBoardsForTest();
  stream.handlers.clear();
  missionPulse.value = null;
  missionSummary.value = null;
  // The stream is down: the timers are what keep the counts fresh, so they
  // are what would keep running after the page is gone.
  eventStreamConnected.value = false;
  serverMode.value = { ...initialMode, boardEnabled: true };
  serverModeLoaded.value = true;
  globalThis.fetch = vi.fn(fakeFetch) as unknown as typeof fetch;
});

afterEach(() => {
  cleanup();
  stopMissionPolling();
  stopMissionSummaryPolling();
  _resetBoardsForTest();
  serverMode.value = initialMode;
  globalThis.fetch = realFetch;
  vi.useRealTimers();
  vi.restoreAllMocks();
});

describe('Factory page: leaving a view stops what it polled', () => {
  it.each([
    ['the workspace overview', '/mission', '/api/missioncontrol/queue'],
    ['a source', '/board', '/api/missioncontrol/summary'],
  ])('leaving %s stops the overview polling and the list watch', async (_name, path, countRead) => {
    navigate(path, true);
    window.history.replaceState({}, '', path);
    const page = render(<FactoryRoute />);
    const nav = screen.getByRole('navigation', { name: 'Factory views' });
    await waitFor(() =>
      expect(within(nav).getByLabelText('1 waiting on you')).toBeInTheDocument(),
    );
    await waitFor(() => expect(within(nav).getByText('splitpot')).toBeInTheDocument());

    // While open, both timers fire: the guard below is not vacuous.
    const before = railReads().length;
    await vi.advanceTimersByTimeAsync(16_000);
    const whileOpen = railReads().slice(before);
    expect(whileOpen.some((u) => u.includes(countRead))).toBe(true);
    expect(whileOpen.some((u) => /\/api\/boards(\?|$)/.test(u))).toBe(true);
    expect(stream.handlers.size).toBeGreaterThan(0);

    page.unmount();
    const atLeave = railReads().length;
    await vi.advanceTimersByTimeAsync(120_000);
    expect(railReads().slice(atLeave)).toEqual([]);
    // Nothing is left listening for task or board events either.
    expect(stream.handlers.size).toBe(0);
  });
});
