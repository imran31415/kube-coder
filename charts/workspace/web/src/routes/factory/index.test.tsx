import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, screen, cleanup, waitFor, within } from '@testing-library/preact';
import { FactoryRoute } from './index';
import { currentPath, currentSearch, navigate } from '../../store/router';
import { serverMode, serverModeLoaded } from '../../store/server-mode';
import {
  _resetBoardsForTest,
  boards,
  boardsLastFetch,
  refreshBoards,
  selectedBoardId,
} from '../../store/boards';
import {
  missionCards,
  missionError,
  missionLastFetch,
  missionPulse,
  missionSummary,
  missionSummaryError,
  stopMissionPolling,
  stopMissionSummaryPolling,
} from '../../store/mission';
import type { MissionCard } from '../../api/mission';
import { eventStreamConnected } from '../../api/events';

const realFetch = globalThis.fetch;
const initialMode = serverMode.value;

const BOARDS = [
  {
    id: 'splitpot', vendor: 'github', display_name: 'splitpot',
    base_url: 'https://api.github.com', credential_ref: '', credential_set: true,
  },
  {
    id: 'support', vendor: 'zendesk', display_name: 'Support desk',
    base_url: 'https://acme.zendesk.com', credential_ref: '', credential_set: true,
  },
];

const FACTORY_BUILD = {
  id: 'build:fb1', ref_id: 'fb1', kind: 'build', state: 'running',
  title: 'Fix the split rounding', headline: 'running the tests',
  assistant: 'claude', model: '', workdir: '/home/dev/splitpot', repo: 'splitpot',
  branch: 'kc/fix', created_at: 1, updated_at: 2, finished_at: null,
  waiting_since: null, waiting_prompt: null, outcome: null,
  evidence: [], parent_id: null, children: [],
  board: { id: 'splitpot', item_id: '3' },
} as unknown as MissionCard;

/** What the fake workspace answers. Each test changes only what it is about. */
let answers: {
  queueFails: boolean;
  summaryFails: boolean;
  boardsFail: boolean;
  needsYou: number;
  cards: MissionCard[];
  /** Open decisions per source id, as the list of sources reports them. */
  openReviews: Record<string, number | null>;
};

function reply(body: unknown, ok = true) {
  return {
    ok,
    status: ok ? 200 : 500,
    headers: { get: () => 'application/json' },
    json: async () => body,
    text: async () => JSON.stringify(body),
  };
}

function fakeFetch(input: RequestInfo | URL) {
  const url = String(input);
  if (url.includes('/api/missioncontrol/queue')) {
    if (answers.queueFails) return Promise.resolve(reply({ error: 'boom' }, false));
    return Promise.resolve(
      reply({
        cards: answers.cards,
        pulse: {
          running: 1, waiting: answers.needsYou, needs_you: answers.needsYou,
          review: 0, done_today: 0, oldest_wait_s: 0, generated_at: 1,
        },
      }),
    );
  }
  if (url.includes('/api/missioncontrol/summary')) {
    if (answers.summaryFails) return Promise.resolve(reply({ error: 'boom' }, false));
    return Promise.resolve(reply({ waiting: answers.needsYou, needs_you: answers.needsYou }));
  }
  if (/\/api\/boards(\?|$)/.test(url)) {
    if (answers.boardsFail) return Promise.resolve(reply({ error: 'boom' }, false));
    return Promise.resolve(
      reply({ boards: BOARDS.map((b) => ({ ...b, open_reviews: answers.openReviews[b.id] ?? 0 })) }),
    );
  }
  // A source that was disconnected: every read of it is refused.
  if (url.includes('/api/boards/gone')) {
    return Promise.resolve({ ...reply({ error: 'Board not found' }, false), status: 404 });
  }
  // One source's own reads: an empty, complete answer of the right shape.
  if (url.includes('/items')) return Promise.resolve(reply({ items: [], complete: true }));
  if (url.includes('/review')) return Promise.resolve(reply({ groups: [], total: 0, open: 0 }));
  if (url.includes('/runs')) return Promise.resolve(reply({ runs: [] }));
  return Promise.resolve(reply({}));
}

/** The entry of the left list with this name. */
function viewEntry(name: string): HTMLElement {
  const nav = screen.getByRole('navigation', { name: 'Factory views' });
  return within(nav).getByText(name).closest('button') as HTMLElement;
}

beforeEach(() => {
  localStorage.clear();
  _resetBoardsForTest();
  missionCards.value = [];
  missionPulse.value = null;
  missionError.value = null;
  missionLastFetch.value = null;
  missionSummary.value = null;
  missionSummaryError.value = null;
  serverMode.value = { ...initialMode, boardEnabled: true };
  serverModeLoaded.value = true;
  answers = { queueFails: false, summaryFails: false, boardsFail: false, needsYou: 0, cards: [], openReviews: {} };
  globalThis.fetch = vi.fn(fakeFetch) as unknown as typeof fetch;
  vi.spyOn(console, 'warn').mockImplementation(() => {});
});

afterEach(() => {
  cleanup();
  stopMissionPolling();
  stopMissionSummaryPolling();
  _resetBoardsForTest();
  serverMode.value = initialMode;
  globalThis.fetch = realFetch;
  vi.restoreAllMocks();
});

describe('Factory page: the URL picks the view', () => {
  it('/mission opens the workspace view inside the Factory page', async () => {
    navigate('/mission', true);
    render(<FactoryRoute />);
    expect(screen.getByRole('heading', { name: 'Workspace overview' })).toBeInTheDocument();
    expect(viewEntry('Workspace overview').getAttribute('aria-current')).toBe('page');
    // The Factory's own tabs belong to the other view.
    expect(screen.queryByRole('navigation', { name: 'Factory sections' })).toBeNull();
    // The sources are still one click away.
    await waitFor(() => expect(viewEntry('splitpot')).toBeInTheDocument());
    expect(viewEntry('splitpot').getAttribute('aria-current')).toBeNull();
  });

  it.each(['/board', '/factory'])('%s opens the Factory view', async (path) => {
    navigate(path, true);
    render(<FactoryRoute />);
    expect(screen.getByRole('navigation', { name: 'Factory sections' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Workspace overview' })).toBeNull();
    expect(viewEntry('Workspace overview').getAttribute('aria-current')).toBeNull();
    // The source that opens by itself is marked as the open one.
    await waitFor(() => expect(viewEntry('splitpot').getAttribute('aria-current')).toBe('page'));
  });

  it('a link that names a source opens that source', async () => {
    navigate('/board?board=support', true);
    window.history.replaceState({}, '', '/board?board=support');
    render(<FactoryRoute />);
    await waitFor(() =>
      expect(viewEntry('Support desk').getAttribute('aria-current')).toBe('page'),
    );
  });

  it('switching takes one click, in both directions', async () => {
    navigate('/mission', true);
    const first = render(<FactoryRoute />);
    await waitFor(() => expect(viewEntry('Support desk')).toBeInTheDocument());
    viewEntry('Support desk').click();
    expect(currentPath.value).toBe('/board');
    expect(currentSearch.value).toBe('?board=support');
    first.unmount();

    render(<FactoryRoute />);
    viewEntry('Workspace overview').click();
    expect(currentPath.value).toBe('/mission');
  });

  it('picking another source changes the address, and Back returns to the first', async () => {
    navigate('/board?board=splitpot', true);
    render(<FactoryRoute />);
    await waitFor(() => expect(viewEntry('splitpot').getAttribute('aria-current')).toBe('page'));
    viewEntry('Support desk').click();
    await waitFor(() =>
      expect(viewEntry('Support desk').getAttribute('aria-current')).toBe('page'),
    );
    expect(window.location.search).toBe('?board=support');
    // Fails if picking a source replaced the history entry instead of adding one.
    window.history.back();
    await waitFor(() => expect(selectedBoardId.value).toBe('splitpot'));
  });

  it('picking the source the address already names adds no history entry', async () => {
    navigate('/board?board=splitpot', true);
    render(<FactoryRoute />);
    await waitFor(() => expect(viewEntry('splitpot').getAttribute('aria-current')).toBe('page'));
    const before = window.history.length;
    viewEntry('splitpot').click();
    expect(window.history.length).toBe(before);
    expect(window.location.search).toBe('?board=splitpot');
    // Another source still gets its own entry, so Back returns to this one.
    viewEntry('Support desk').click();
    expect(window.history.length).toBe(before + 1);
  });

  it('picking a source the address names while another is open opens it, without a new entry', async () => {
    navigate('/board?board=splitpot', true);
    render(<FactoryRoute />);
    await waitFor(() => expect(viewEntry('splitpot').getAttribute('aria-current')).toBe('page'));
    // The address and the open source can disagree for a moment, e.g. while a
    // run link opens its own source.
    selectedBoardId.value = 'support';
    const before = window.history.length;
    viewEntry('splitpot').click();
    await waitFor(() => expect(selectedBoardId.value).toBe('splitpot'));
    expect(window.history.length).toBe(before);
  });

  it('remembers the view for the next click on Factory', () => {
    navigate('/mission', true);
    const first = render(<FactoryRoute />);
    expect(localStorage.getItem('kc.factoryView')).toBe('workspace');
    first.unmount();
    navigate('/board', true);
    render(<FactoryRoute />);
    expect(localStorage.getItem('kc.factoryView')).toBe('factory');
  });
});

describe('Factory page: with the Factory not available', () => {
  beforeEach(() => {
    serverMode.value = { ...initialMode, boardEnabled: false };
  });

  it('shows the overview alone, as it was before the merge', () => {
    navigate('/mission', true);
    render(<FactoryRoute />);
    expect(screen.getByRole('heading', { name: 'Workspace overview' })).toBeInTheDocument();
    expect(screen.queryByRole('navigation', { name: 'Factory views' })).toBeNull();
    // Nothing asks the boards API, which refuses every call without the Factory.
    const asked = (globalThis.fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.map((c) =>
      String(c[0]),
    );
    expect(asked.some((u) => u.includes('/api/boards'))).toBe(false);
    expect(localStorage.getItem('kc.factoryView')).toBeNull();
  });

  it.each(['/board', '/factory', '/board?board=splitpot&review=3', '/board/splitpot/runs/r1'])(
    'an older link, %s, opens the overview instead of an error that cannot be fixed',
    async (link) => {
      navigate(link, true);
      render(<FactoryRoute />);
      expect(screen.getByRole('heading', { name: 'Workspace overview' })).toBeInTheDocument();
      expect(screen.queryByText("Couldn't load your sources.")).toBeNull();
      // The address follows, so the menu and the page title name what is open.
      await waitFor(() => expect(currentPath.value).toBe('/mission'));
      expect(currentSearch.value).toBe('');
    },
  );

  it('an older link opens the overview once the workspace says it has no Factory', async () => {
    // Until the workspace answers, the Factory is assumed to be there.
    serverMode.value = initialMode;
    serverModeLoaded.value = false;
    navigate('/board', true);
    render(<FactoryRoute />);
    expect(screen.getByRole('navigation', { name: 'Factory sections' })).toBeInTheDocument();
    serverMode.value = { ...initialMode, boardEnabled: false };
    serverModeLoaded.value = true;
    await waitFor(() => expect(currentPath.value).toBe('/mission'));
    expect(screen.getByRole('heading', { name: 'Workspace overview' })).toBeInTheDocument();
    expect(screen.queryByRole('navigation', { name: 'Factory sections' })).toBeNull();
  });

  it('labels an older Factory Build as a plain Build, with no way into a page that is off', async () => {
    answers.cards = [FACTORY_BUILD];
    navigate('/mission', true);
    render(<FactoryRoute />);
    await screen.findByText('Fix the split rounding');
    expect(screen.getByText('BUILD')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'FACTORY' })).toBeNull();
  });
});

describe('Factory page: before the workspace has said what it has', () => {
  it('does not ask for the sources yet', () => {
    serverModeLoaded.value = false;
    navigate('/mission', true);
    render(<FactoryRoute />);
    const asked = (globalThis.fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.map((c) =>
      String(c[0]),
    );
    expect(asked.some((u) => /\/api\/boards(\?|$)/.test(u))).toBe(false);
  });
});

describe('Factory page: the view you are not on can still need you', () => {
  it('the Factory view shows how many agents wait in the workspace', async () => {
    answers.needsYou = 2;
    navigate('/board', true);
    render(<FactoryRoute />);
    await waitFor(() =>
      expect(within(viewEntry('Workspace overview')).getByLabelText('2 waiting on you')).toBeInTheDocument(),
    );
  });

  it('the workspace view shows how many decisions wait on each source', async () => {
    answers.openReviews = { support: 2, splitpot: null };
    navigate('/mission', true);
    render(<FactoryRoute />);
    await waitFor(() =>
      expect(within(viewEntry('Support desk')).getByLabelText('2 waiting on you')).toBeInTheDocument(),
    );
    // Unknown is no badge, the same as nothing waiting: never a guess.
    expect(within(viewEntry('splitpot')).queryByLabelText(/waiting on you/)).toBeNull();
  });

  it('reads the counts again when live updates come back after a drop', async () => {
    eventStreamConnected.value = true;
    navigate('/mission', true);
    render(<FactoryRoute />);
    await waitFor(() => expect(viewEntry('Support desk')).toBeInTheDocument());
    // Decided elsewhere while the stream was down: no event will say so.
    eventStreamConnected.value = false;
    answers.openReviews = { support: 4 };
    eventStreamConnected.value = true;
    await waitFor(() =>
      expect(within(viewEntry('Support desk')).getByLabelText('4 waiting on you')).toBeInTheDocument(),
    );
    eventStreamConnected.value = false;
  });

  it('shows no number while the count cannot be read', async () => {
    answers.summaryFails = true;
    missionSummary.value = { waiting: 3, needs_you: 3 };
    navigate('/board', true);
    render(<FactoryRoute />);
    await waitFor(() => expect(missionSummaryError.value).not.toBeNull());
    expect(within(viewEntry('Workspace overview')).queryByLabelText(/waiting on you/)).toBeNull();
  });

  it('the overview shows no number while the overview cannot be read', async () => {
    answers.queueFails = true;
    missionPulse.value = {
      running: 0, waiting: 3, needs_you: 3, review: 0, done_today: 0,
      oldest_wait_s: 0, generated_at: 1,
    };
    navigate('/mission', true);
    render(<FactoryRoute />);
    await waitFor(() => expect(missionError.value).not.toBeNull());
    expect(within(viewEntry('Workspace overview')).queryByLabelText(/waiting on you/)).toBeNull();
  });

  it('a source view reads the waiting count, never the whole overview queue', async () => {
    // The queue runs a tmux capture per waiting Build on the server; the
    // source view only needs the one number beside "Workspace overview".
    answers.needsYou = 2;
    eventStreamConnected.value = false;
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      navigate('/board', true);
      render(<FactoryRoute />);
      await waitFor(() =>
        expect(within(viewEntry('Workspace overview')).getByLabelText('2 waiting on you')).toBeInTheDocument(),
      );
      // Several polls later, with the event stream down (the busiest case).
      await vi.advanceTimersByTimeAsync(35_000);
      const asked = (globalThis.fetch as unknown as ReturnType<typeof vi.fn>).mock.calls.map((c) =>
        String(c[0]),
      );
      expect(asked.filter((u) => u.includes('/api/missioncontrol/summary')).length).toBeGreaterThan(1);
      expect(asked.some((u) => u.includes('/api/missioncontrol/queue'))).toBe(false);
    } finally {
      vi.useRealTimers();
    }
  });
});

describe('Factory page: the left list folded to icons', () => {
  beforeEach(() => localStorage.setItem('kc.boardRailCollapsed', '1'));

  it.each(['/mission', '/board'])('%s: each icon says how much waits there', async (path) => {
    answers.needsYou = 2;
    answers.openReviews = { support: 3 };
    navigate(path, true);
    render(<FactoryRoute />);
    expect(
      await screen.findByRole('button', { name: 'Workspace overview, 2 waiting on you' }),
    ).toBeInTheDocument();
    expect(
      await screen.findByRole('button', { name: 'Support desk, 3 waiting on you' }),
    ).toBeInTheDocument();
    // Nothing waiting: just the name.
    expect(screen.getByRole('button', { name: 'splitpot' })).toBeInTheDocument();
  });
});

describe('Factory page: a Build the Factory started', () => {
  it('is marked on the overview and opens its source', async () => {
    answers.cards = [FACTORY_BUILD];
    navigate('/mission', true);
    render(<FactoryRoute />);
    const chip = await screen.findByRole('button', { name: 'FACTORY' });
    chip.click();
    expect(currentPath.value).toBe('/board');
    expect(currentSearch.value).toBe('?board=splitpot');
  });
});

describe('Factory page: errors are one short line with one action', () => {
  it('overview: says so and tries again', async () => {
    answers.queueFails = true;
    navigate('/mission', true);
    render(<FactoryRoute />);
    const line = await screen.findByText("Couldn't load the overview.");
    expect(line.closest('[role="alert"]')).toBeInTheDocument();
    // A failed read is not an empty workspace, so it does not say so.
    expect(screen.queryByText('No agents on the board')).toBeNull();
    answers.queueFails = false;
    screen.getByRole('button', { name: 'Try again' }).click();
    await waitFor(() => expect(screen.queryByText("Couldn't load the overview.")).toBeNull());
  });

  it.each(['/board', '/mission'])('sources, on %s: says so and tries again', async (path) => {
    answers.boardsFail = true;
    navigate(path, true);
    render(<FactoryRoute />);
    await screen.findByText("Couldn't load your sources.");
    // A failed read is not an empty list, so it does not say so.
    expect(screen.queryByText('No sources connected.')).toBeNull();
    answers.boardsFail = false;
    screen.getByRole('button', { name: 'Try again' }).click();
    await waitFor(() => expect(screen.queryByText("Couldn't load your sources.")).toBeNull());
  });

  it('a link to a source that is gone offers the overview', async () => {
    navigate('/board?board=gone', true);
    window.history.replaceState({}, '', '/board?board=gone');
    render(<FactoryRoute />);
    await screen.findByText("That source isn't connected anymore.");
    // One line says why. The tabs and their own errors would only repeat it.
    expect(screen.getAllByRole('alert')).toHaveLength(1);
    expect(screen.queryByText('Board not found')).toBeNull();
    expect(screen.queryByRole('navigation', { name: 'Factory sections' })).toBeNull();
    screen.getByRole('button', { name: 'Open workspace overview' }).click();
    expect(currentPath.value).toBe('/mission');
  });

  it('a plain /board does not stick on a source disconnected since it was open', async () => {
    // Open earlier in this session, then disconnected.
    selectedBoardId.value = 'gone';
    navigate('/board', true);
    window.history.replaceState({}, '', '/board');
    render(<FactoryRoute />);
    await waitFor(() => expect(selectedBoardId.value).toBe('splitpot'));
    expect(screen.queryByText("That source isn't connected anymore.")).toBeNull();
    expect(viewEntry('splitpot').getAttribute('aria-current')).toBe('page');
  });

  it('waits for its own read of the list when an older one lands after it opened', async () => {
    // A read of the list sent before this page opened, without the source the
    // link names, is still on its way when the page opens.
    boards.value = [BOARDS[0]] as typeof boards.value;
    boardsLastFetch.value = Date.now() - 60_000;
    let release!: () => void;
    const held = new Promise<void>((r) => (release = r));
    let listReads = 0;
    globalThis.fetch = vi.fn((input: RequestInfo | URL) => {
      const url = String(input);
      if (/\/api\/boards(\?|$)/.test(url) && listReads++ === 0) {
        return held.then(() => reply({ boards: [BOARDS[0]] }));
      }
      return fakeFetch(input);
    }) as unknown as typeof fetch;
    const older = refreshBoards();
    await new Promise((r) => setTimeout(r, 5));

    navigate('/board?board=support', true);
    window.history.replaceState({}, '', '/board?board=support');
    render(<FactoryRoute />);
    release();
    await older;
    expect(screen.queryByText("That source isn't connected anymore.")).toBeNull();
    await waitFor(() => expect(boards.value).toHaveLength(2));
    expect(screen.queryByText("That source isn't connected anymore.")).toBeNull();
    await waitFor(() =>
      expect(viewEntry('Support desk').getAttribute('aria-current')).toBe('page'),
    );
  });

  it('does not call a new source gone because of an older list', async () => {
    // Read before the page opened, and without the source the link names.
    boards.value = [BOARDS[0]] as typeof boards.value;
    boardsLastFetch.value = Date.now() - 60_000;
    navigate('/board?board=support', true);
    render(<FactoryRoute />);
    expect(screen.queryByText("That source isn't connected anymore.")).toBeNull();
    await waitFor(() => expect(boards.value).toHaveLength(2));
    expect(screen.queryByText("That source isn't connected anymore.")).toBeNull();
  });
});
