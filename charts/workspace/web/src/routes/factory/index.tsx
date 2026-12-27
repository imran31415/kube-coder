import { useEffect, useState } from 'preact/hooks';
import { currentPath, matchRoute, navigate } from '../../store/router';
import { serverMode, serverModeLoaded } from '../../store/server-mode';
import { refreshBoards } from '../../store/boards';
import {
  WORKSPACE_PATH,
  rememberFactoryView,
  type FactoryView,
} from '../../store/factoryView';
import { useMediaQuery } from '../../hooks/useMediaQuery';
import { BoardRoute } from '../board/index';
import { BoardRail } from '../board/BoardRail';
import { ConnectBoard } from '../board/ConnectBoard';
import { SourcesError } from '../board/SourcesError';
import { useRailCollapsed } from '../board/useRailCollapsed';
import { MissionRoute } from '../mission/index';
import '../board/board.css';
import './factory.css';

/**
 * The Factory page: one place to watch work, with two views.
 *
 *   /mission            the whole workspace (every agent)
 *   /board, /factory    one Factory source
 *
 * The URL picks the view, so no older link changed its meaning and Back
 * works. The left list is on screen in both views and is how you switch.
 *
 * On a workspace without the Factory there is nothing to switch to, so the
 * workspace view is shown alone, exactly as it was before the two merged. A
 * link to the Factory opens it too: every read of a source would be refused.
 */
export function FactoryRoute() {
  const view: FactoryView =
    matchRoute(currentPath.value).path === WORKSPACE_PATH ? 'workspace' : 'factory';
  const factoryOn = serverMode.value.boardEnabled !== false;

  useEffect(() => {
    if (factoryOn) rememberFactoryView(view);
    else if (view === 'factory') navigate(WORKSPACE_PATH, true);
  }, [view, factoryOn]);

  if (!factoryOn) return <MissionRoute />;
  return view === 'factory' ? <BoardRoute /> : <WorkspaceView />;
}

/** The workspace view: the left list beside the overview of every agent. */
function WorkspaceView() {
  const narrow = useMediaQuery('(max-width: 860px)');
  const [railCollapsed, toggleRail] = useRailCollapsed();
  const [connecting, setConnecting] = useState(false);

  // The list of sources is this workspace's own file, so reading it here
  // costs no call to a tracker. It waits for the workspace to say whether the
  // Factory is on: until then "on" is only assumed, and asking a workspace
  // without it is an error.
  const modeKnown = serverModeLoaded.value;
  useEffect(() => {
    if (modeKnown) void refreshBoards();
  }, [modeKnown]);

  // The list folds to icons only where it sits beside the page.
  const collapsed = !narrow && railCollapsed;

  return (
    <div
      class={[
        'route route-board factory-workspace board-detail-is-collapsed',
        collapsed ? 'board-rail-is-collapsed' : '',
      ]
        .filter(Boolean)
        .join(' ')}
    >
      <BoardRail
        view="workspace"
        collapsed={collapsed}
        onToggleCollapse={narrow ? undefined : toggleRail}
        onConnect={() => setConnecting(true)}
      />
      <section class="factory-workspace-main">
        <SourcesError />
        <MissionRoute />
      </section>
      <ConnectBoard open={connecting} onClose={() => setConnecting(false)} />
    </div>
  );
}
