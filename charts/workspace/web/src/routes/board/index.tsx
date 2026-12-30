import { useEffect, useState } from 'preact/hooks';
import { currentPath, currentSearch, navigate } from '../../store/router';
import { parseBoardRunPath } from './runLinks';
import {
  boardMetrics,
  boards,
  boardsLastFetch,
  boardsLive,
  boardStanding,
  boardTab,
  lastRunSync,
  openReviewBreakdown,
  openReviewCount,
  openReviewFor,
  openRun,
  refreshBoardMetrics,
  refreshBoards,
  refreshReview,
  restoreBoardSelection,
  selectBoard,
  selectedBoardId,
  selectedItemId,
  startBoardsEvents,
  startRunPolling,
  stopBoardsEvents,
  stopRunPolling,
  type BoardTab,
} from '../../store/boards';
import { dispositionLabel, elapsedLabel } from '../../api/boards';
import { useMediaQuery } from '../../hooks/useMediaQuery';
import { ErrorLine } from '../../components/ErrorLine';
import { WORKSPACE_PATH } from '../../store/factoryView';
import { useRailCollapsed } from './useRailCollapsed';
import { BoardRail } from './BoardRail';
import { ItemList } from './ItemList';
import { ItemDetail } from './ItemDetail';
import { ReviewPanel } from './ReviewPanel';
import { RunsPanel } from './RunsPanel';
import { CredentialsPanel } from './CredentialsPanel';
import { SourcesError } from './SourcesError';
import { ConnectBoard } from './ConnectBoard';
import './board.css';

/** The store names the same four tabs, because `boardStanding` has to be able
 *  to point at one. Aliasing rather than restating it keeps them from
 *  drifting apart. */
type Tab = BoardTab;

const TABS: { id: Tab; label: string }[] = [
  { id: 'items', label: 'Items' },
  { id: 'runs', label: 'Runs' },
  { id: 'review', label: 'Review' },
  { id: 'credentials', label: 'Credentials' },
];

/**
 * The Board Processor surface (#588/#589).
 *
 * Four tabs, in the order the work actually happens: read the board, run it,
 * review what the agents propose, and manage the credentials that let any of
 * it authenticate.
 *
 * Layout mirrors /cto: rail | main | detail, stacking below 860px so the same
 * breakpoint governs CSS and JS.
 */
export function BoardRoute() {
  const path = currentPath.value;
  useEffect(() => {
    const link = parseBoardRunPath(path);
    if (!link) return;
    void selectBoard(link.boardId, false);
    boardTab.value = 'runs';
    void openRun(link.boardId, link.runId);
  }, [path]);
  const narrow = useMediaQuery('(max-width: 860px)');
  const [railCollapsed, toggleRail] = useRailCollapsed();
  // In the store, not here: the Runs table opens a Review card, and a trip out
  // through "View session" should come back to the tab it left from (#704).
  const tab = boardTab.value;
  const setTab = (t: Tab) => {
    boardTab.value = t;
  };
  const [connecting, setConnecting] = useState(false);
  const [openedAt] = useState(() => Date.now());

  // Read again whenever the query changes: picking another source, or Back,
  // changes the address without leaving the page.
  const search = currentSearch.value;
  useEffect(() => {
    // A feed link or the waiting badge deep-links straight to one item's
    // review card: /board?board=<id>&review=<item_id>. Arriving anywhere else
    // in the queue would make "N waiting" a scavenger hunt.
    const params = new URLSearchParams(window.location.search);
    const deepLinked = params.get('board');
    const reviewItem = params.get('review');
    // Applied SYNCHRONOUSLY, before the board list is even back: a deep link
    // names its board, so it needs nothing the fetch would tell it, and
    // waiting would show the remembered board's queue first.
    if (deepLinked) {
      // The queue itself is loaded by the board effect below.
      void selectBoard(deepLinked);
      if (reviewItem !== null) openReviewFor(reviewItem);
    }
  }, [search]);

  useEffect(() => {
    // Fresh: a read already on its way was sent before this page opened, and
    // the "isn't connected anymore" check below waits for one sent after.
    void refreshBoards({ fresh: true }).then(() => {
      // Otherwise pick up where the last visit left off, rather than opening a
      // picker in front of the one board this workspace has (#712). This needs
      // the list, so it waits for it — and no-ops if a connected source is
      // selected. A link that names a source keeps it, even a gone one: the
      // page then says it is gone rather than quietly opening another.
      if (new URLSearchParams(window.location.search).get('board')) return;
      void restoreBoardSelection();
    });
    startBoardsEvents();
    return () => stopBoardsEvents();
  }, []);

  // Run progress is polled by the ROUTE, not by RunsPanel, because the route
  // survives tab switches and the panel does not. Watching a run means
  // bouncing to Review to act on what it produced, and owning the poll in the
  // panel meant that trip stopped the very updates it was meant to deliver.
  const boardId = selectedBoardId.value;
  useEffect(() => {
    if (!boardId) return;
    startRunPolling(boardId);
    return () => stopRunPolling();
  }, [boardId]);

  // The review queue is read here too, on arrival and on every board switch.
  // The Review badge and "awaiting you" sit on every tab; left to ReviewPanel,
  // both said nothing was waiting until somebody happened to open Review
  // (#704). The read is a local file, not a vendor call, and later changes
  // arrive as `boards.review` events.
  useEffect(() => {
    if (boardId) {
      void refreshReview(boardId);
      void refreshBoardMetrics(boardId);
    }
  }, [boardId]);

  const pending = openReviewCount.value;
  const pendingLabel =
    pending === 0
      ? ''
      : `${pending} awaiting your decision: ` +
        openReviewBreakdown.value
          .map((g) => `${g.open} ${dispositionLabel(g.disposition)}`)
          .join(' · ');
  const standing = boardStanding.value;

  // The detail column only earns its width once something is in it. With no
  // item selected — and on every tab other than Items, which has no detail
  // column at all — it collapses so the list gets the space back instead of
  // reserving 340px of "Select an item to see it in full."
  const detailOpen = tab === 'items' && !!selectedItemId.value;

  // A link can name a source that has since been disconnected. Said once the
  // list is back, never while it is still loading, and in place of the tabs'
  // content: every read of that source fails, and one line says why.
  // A list read before this page opened may be older than the source, even
  // one that lands after it opened: the read sent on arrival decides.
  const listIsFresh = boardsLastFetch.value !== null && boardsLastFetch.value >= openedAt;
  const sourceGone = !!boardId && listIsFresh && !boards.value.some((b) => b.id === boardId);

  return (
    <div
      class={[
        'route route-board',
        railCollapsed ? 'board-rail-is-collapsed' : '',
        detailOpen ? '' : 'board-detail-is-collapsed',
      ]
        .filter(Boolean)
        .join(' ')}
    >
      {!narrow && (
        <BoardRail
          collapsed={railCollapsed}
          onToggleCollapse={toggleRail}
          onConnect={() => setConnecting(true)}
        />
      )}
      {narrow && <BoardRail onConnect={() => setConnecting(true)} />}

      <section class="board-main">
        <header class="board-topbar">
          <h1>Factory</h1>
          {/* The one-word answer to "what is this board doing", beside the
              title so it is readable from every tab. The sentence underneath
              it (the standing strip) says the rest; this is what a glance
              gets, and its tooltip is the same sentence for a reader who
              hovers before scrolling (#712). */}
          {selectedBoardId.value && !sourceGone && (
            <span
              class={`board-state-badge board-state-badge-${standing.state}`}
              role="status"
              title={standing.next || standing.stateLabel}
              aria-label={`Factory state: ${standing.stateLabel}`}
            >
              {standing.state === 'running' && (
                <span class="board-spinner" aria-hidden="true" />
              )}
              {standing.stateLabel}
            </span>
          )}
          <p class="board-subtitle">
            Turn external issues into verified PRs and staged updates.
          </p>
          {!sourceGone && (
            <nav class="board-tabs" aria-label="Factory sections">
              {TABS.map((t) => (
                <button
                  key={t.id}
                  type="button"
                  class={`board-tab ${tab === t.id ? 'is-active' : ''}`}
                  aria-current={tab === t.id ? 'page' : undefined}
                  aria-label={
                    t.id === 'review' && pending > 0
                      ? `${t.label}, ${pendingLabel}`
                      : undefined
                  }
                  onClick={() => setTab(t.id)}
                >
                  {t.label}
                  {t.id === 'review' && pending > 0 && (
                    <span class="board-tab-badge mono" title={pendingLabel}>
                      {pending}
                    </span>
                  )}
                  {/* A run in flight is the one thing that changes while you are
                      looking at another tab, so it is the one thing the tab strip
                      has to be able to say from anywhere. */}
                  {t.id === 'runs' && standing.live && (
                    <span
                      class="board-tab-live"
                      title="A run is in flight"
                      aria-label="A run is in flight"
                    />
                  )}
                </button>
              ))}
            </nav>
          )}
        </header>
        <SourcesError />
        {sourceGone ? (
          <ErrorLine
            message="That source isn't connected anymore."
            actionLabel="Open workspace overview"
            onAction={() => navigate(WORKSPACE_PATH)}
          />
        ) : (
          <>
            <StandingStrip tab={tab} onGo={setTab} />
            <FactoryThroughputStrip />

            {tab === 'items' && <ItemList />}
            {tab === 'runs' && <RunsPanel />}
            {tab === 'review' && <ReviewPanel />}
            {tab === 'credentials' && <CredentialsPanel />}
          </>
        )}
      </section>

      {tab === 'items' && !sourceGone && <ItemDetail />}

      <ConnectBoard open={connecting} onClose={() => setConnecting(false)} />
    </div>
  );
}

function FactoryThroughputStrip() {
  const m = boardMetrics.value;
  const boardId = selectedBoardId.value;
  if (!m || !boardId || m.board_id !== boardId) return null;

  const inFlight = m.in_flight ?? 0;
  const shipped = m.shipped ?? 0;
  const prsMerged = m.prs_merged ?? 0;
  const prsOpened = m.prs_opened ?? 0;
  const firstPass =
    m.first_pass_check_rate !== null && m.first_pass_check_rate !== undefined
      ? Math.round(m.first_pass_check_rate * 100)
      : null;
  const approval =
    m.approval_rate !== null && m.approval_rate !== undefined
      ? Math.round(m.approval_rate * 100)
      : null;

  if (
    inFlight === 0 &&
    shipped === 0 &&
    prsOpened === 0 &&
    firstPass === null &&
    approval === null
  ) {
    return null;
  }

  return (
    <section
      class="factory-throughput"
      aria-label="Factory throughput"
      data-testid="factory-throughput"
    >
      <div class="factory-kpi">
        <span class="factory-kpi-value mono">{inFlight}</span>
        <span class="factory-kpi-label">In flight</span>
      </div>
      <div class="factory-kpi">
        <span class="factory-kpi-value mono">{shipped}</span>
        <span class="factory-kpi-label">
          Shipped{prsMerged > 0 ? ` (${prsMerged} PR${prsMerged === 1 ? '' : 's'})` : ''}
        </span>
      </div>
      {firstPass !== null && (
        <div class="factory-kpi">
          <span class="factory-kpi-value mono">{firstPass}%</span>
          <span class="factory-kpi-label">1st-pass checks</span>
        </div>
      )}
      {approval !== null && (
        <div class="factory-kpi">
          <span class="factory-kpi-value mono">{approval}%</span>
          <span class="factory-kpi-label">Approval rate</span>
        </div>
      )}
    </section>
  );
}

const GO_LABEL: Record<Tab, string> = {
  items: 'Open Items',
  runs: 'Start a run',
  review: 'Open Review',
  credentials: 'Add a credential',
};

/**
 * Where the board stands, and the one thing to do next.
 *
 * The four tabs each answer a different question, and none of them answered
 * the first question an operator actually has — *what is happening, and what
 * should I do now*. Working that out meant visiting Items to count, Runs to
 * see whether anything was moving, and Review to see whether anything was
 * waiting, which is what the maintainer meant by "hard to tell the state of
 * the board and items and next steps easily".
 *
 * It also carries the freshness of everything above it. A dropped event stream
 * used to be indistinguishable from a quiet board: the numbers simply stopped,
 * and nothing on the page admitted why.
 */
function StandingStrip({
  tab,
  onGo,
}: {
  tab: Tab;
  onGo: (t: Tab) => void;
}) {
  const standing = boardStanding.value;
  const live = boardsLive.value;
  const synced = lastRunSync.value;
  // Re-render on a slow tick so "updated 40s ago" does not freeze at the
  // moment of the last fetch. Only needed while the stream is down.
  const [, setTick] = useState(0);

  useEffect(() => {
    if (live) return;
    const t = setInterval(() => setTick((n) => n + 1), 5000);
    return () => clearInterval(t);
  }, [live]);

  if (!standing.next) return null;

  // The button only appears where it would actually take you somewhere —
  // telling a reader already on the review queue to "open Review" is noise
  // dressed as guidance.
  const go = standing.nextTab && standing.nextTab !== tab ? standing.nextTab : null;

  return (
    <div class="board-standing" role="status">
      <p class="board-standing-next">
        {standing.next}
        {go && (
          <button
            type="button"
            class="btn btn-ghost btn-sm board-standing-go"
            onClick={() => onGo(go)}
          >
            {GO_LABEL[go]}
          </button>
        )}
      </p>
      <div class="board-standing-facts">
        {standing.items > 0 && (
          <span class="board-standing-fact">
            <span class="mono">{standing.items}</span> items
          </span>
        )}
        {standing.live && (
          <span class="board-standing-fact">
            <span class="mono">
              {standing.settled}/{standing.runTotal}
            </span>{' '}
            worked
          </span>
        )}
        {standing.working > 0 && (
          <span class="board-standing-fact board-standing-working">
            <span class="board-spinner" aria-hidden="true" />
            <span class="mono">{standing.working}</span> working
          </span>
        )}
        {standing.queued > 0 && (
          <span class="board-standing-fact">
            <span class="mono">{standing.queued}</span> queued
          </span>
        )}
        {standing.awaiting > 0 && (
          <span class="board-standing-fact board-standing-awaiting">
            <span class="mono">{standing.awaiting}</span> awaiting you
          </span>
        )}
        {/* Never "live" on faith: this reads the stream's own connection
            state, so a page that has quietly stopped receiving updates says
            so rather than showing stale numbers with a confident label. */}
        <span
          class={`board-standing-live ${live ? 'is-live' : 'is-stale'}`}
          title={
            live
              ? 'Updates are streaming from the workspace'
              : 'The update stream is down — falling back to polling'
          }
        >
          {live
            ? 'live'
            : synced
              ? `updated ${elapsedLabel(Math.floor(synced / 1000))} ago`
              : 'not live'}
        </span>
      </div>
    </div>
  );
}
