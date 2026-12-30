import { useEffect } from 'preact/hooks';
import {
  boards,
  boardsError,
  boardsLoading,
  openReviewCount,
  reviewBoardId,
  selectedBoardId,
  watchBoardList,
} from '../../store/boards';
import { WORKSPACE_PATH, type FactoryView } from '../../store/factoryView';
import {
  missionError,
  missionPulse,
  missionSummary,
  missionSummaryError,
  startMissionPolling,
  startMissionSummaryPolling,
  stopMissionPolling,
  stopMissionSummaryPolling,
} from '../../store/mission';
import { needsYouCount } from '../../api/mission';
import type { Board } from '../../api/boards';
import { navigate } from '../../store/router';
import { openSource } from './openSource';
import { Icon } from '../../components/Icon';
import { MutatorOnly } from '../../components/MutatorOnly';

/** An entry's full name when it is folded to an icon: the dot is only visual. */
function chipName(name: string, waiting: number): string {
  return waiting > 0 ? `${name}, ${waiting} waiting on you` : name;
}

/** How many things wait on a person in a view. Nothing at all for zero: an
 *  empty badge is noise on a list this short. */
function WaitingCount({ count }: { count: number }) {
  if (count <= 0) return null;
  const label = `${count} waiting on you`;
  return (
    <span class="board-card-count mono" title={label} aria-label={label}>
      {count}
    </span>
  );
}

/**
 * Left list of the Factory page: the whole workspace first, then one card
 * per connected source. Picking an entry is how the page switches view, so
 * nothing new was added to switch with.
 *
 * Every entry carries the count of what waits on a person there. The view
 * you are not looking at can still need you, and this list is on screen in
 * both.
 */
export function BoardRail({
  view = 'factory',
  collapsed = false,
  onToggleCollapse,
  onConnect,
}: {
  /** The view the page is showing, so the right entry reads as open. */
  view?: FactoryView;
  collapsed?: boolean;
  onToggleCollapse?: () => void;
  /** Opens the connect dialog. Owned by the route because the rail renders
   *  twice (narrow and wide) and two dialogs would be one too many. */
  onConnect?: () => void;
}) {
  const onWorkspace = view === 'workspace';
  // The counts are read while this list is on screen, in either view. Both
  // reads are of the workspace's own files, never of a tracker. Only the
  // overview reads the whole queue, which costs a tmux capture per waiting
  // Build; a source view needs one number and reads just that.
  useEffect(() => {
    if (onWorkspace) startMissionPolling();
    else startMissionSummaryPolling();
    const stopWatching = watchBoardList();
    return () => {
      if (onWorkspace) stopMissionPolling();
      else stopMissionSummaryPolling();
      stopWatching();
    };
  }, [onWorkspace]);

  const list = boards.value;
  const openId = onWorkspace ? null : selectedBoardId.value;
  // No number while the count cannot be read: an old one would be a guess.
  const counts = onWorkspace ? missionPulse.value : missionSummary.value;
  const countError = onWorkspace ? missionError.value : missionSummaryError.value;
  const agentsWaiting = counts && !countError ? needsYouCount(counts) : 0;
  // The open source has its review queue loaded, so its entry and the Review
  // tab's badge read one number and cannot disagree.
  const decisionsWaiting = (b: Board) =>
    b.id === openId && reviewBoardId.value === b.id
      ? openReviewCount.value
      : (b.open_reviews ?? 0);
  const openWorkspace = () => navigate(WORKSPACE_PATH);

  if (collapsed) {
    return (
      <nav class="board-rail board-rail-collapsed" aria-label="Factory views">
        <button
          type="button"
          class="board-rail-toggle"
          onClick={onToggleCollapse}
          aria-label="Expand views"
        >
          <Icon name="chevron-right" />
        </button>
        <button
          type="button"
          class={`board-rail-chip ${onWorkspace ? 'is-active' : ''}`}
          title={chipName('Workspace overview', agentsWaiting)}
          aria-label={chipName('Workspace overview', agentsWaiting)}
          aria-current={onWorkspace ? 'page' : undefined}
          onClick={openWorkspace}
        >
          <Icon name="mission" size={14} />
          {agentsWaiting > 0 && <span class="board-rail-chip-dot" aria-hidden="true" />}
        </button>
        {list.map((b) => (
          <button
            key={b.id}
            type="button"
            class={`board-rail-chip ${openId === b.id ? 'is-active' : ''}`}
            title={chipName(b.display_name, decisionsWaiting(b))}
            aria-label={chipName(b.display_name, decisionsWaiting(b))}
            aria-current={openId === b.id ? 'page' : undefined}
            onClick={() => openSource(b.id)}
          >
            {initials(b.display_name)}
            {decisionsWaiting(b) > 0 && <span class="board-rail-chip-dot" aria-hidden="true" />}
          </button>
        ))}
      </nav>
    );
  }

  return (
    <nav class="board-rail" aria-label="Factory views">
      <header class="board-rail-head">
        <h2>Overview</h2>
        {onToggleCollapse && (
          <button
            type="button"
            class="board-rail-toggle"
            onClick={onToggleCollapse}
            aria-label="Collapse views"
          >
            <Icon name="chevron-left" />
          </button>
        )}
      </header>
      <button
        type="button"
        class={`board-card board-card-workspace ${onWorkspace ? 'is-active' : ''}`}
        aria-current={onWorkspace ? 'page' : undefined}
        onClick={openWorkspace}
      >
        <span class="board-card-head">
          <span class="board-card-name">Workspace overview</span>
          <WaitingCount count={agentsWaiting} />
        </span>
        <span class="board-card-meta">Every agent, in one place</span>
      </button>

      <h2 class="board-rail-subhead">Sources</h2>
      {boardsLoading.value && list.length === 0 && (
        <p class="board-rail-empty">Loading sources…</p>
      )}
      {/* Only when the list was read: a failed read is not an empty list. */}
      {!boardsLoading.value && !boardsError.value && list.length === 0 && (
        <div class="board-rail-empty">
          <p>No sources connected.</p>
          <p class="board-rail-hint">
            A source is the tracker the Factory works from — GitHub Issues,
            Jira or Zendesk. Start from a template, or ask an agent to write
            the connector for anything else.
          </p>
        </div>
      )}
      <ul class="board-rail-list">
        {list.map((b) => (
          <li key={b.id}>
            <button
              type="button"
              class={`board-card ${openId === b.id ? 'is-active' : ''}`}
              aria-current={openId === b.id ? 'page' : undefined}
              onClick={() => openSource(b.id)}
            >
              <span class="board-card-head">
                <span class="board-card-name">{b.display_name}</span>
                <WaitingCount count={decisionsWaiting(b)} />
              </span>
              <span class="board-card-meta">
                <span class="board-vendor">{b.vendor}</span>
                {/* A board whose credential no longer resolves would fail every
                    fetch; say so on the card rather than in an error toast. */}
                {!b.credential_set && b.credential_ref && (
                  <span class="board-needs-key" title={b.credential_ref}>
                    needs key
                  </span>
                )}
              </span>
            </button>
          </li>
        ))}
      </ul>
      {onConnect && (
        <MutatorOnly>
          <button
            type="button"
            class="btn btn-ghost btn-sm board-rail-connect"
            onClick={onConnect}
          >
            + Connect a source
          </button>
        </MutatorOnly>
      )}
    </nav>
  );
}

function initials(name: string): string {
  return name
    .split(/[\s—-]+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((w) => w[0]?.toUpperCase() ?? '')
    .join('');
}
