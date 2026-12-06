import { Icon } from '../../components/Icon';
import { MutatorOnly } from '../../components/MutatorOnly';
import { navigate, routeHref } from '../../store/router';
import { useWorktrees } from './useWorktrees';
import { IsolationDocsLink, SweepButton, WorktreeStatPills, lastSweepLabel } from './WorktreeParts';
import { WORKTREES_PAGE_PATH, countsLine, summarize, toItems, warningsFor } from './worktreesView';

/**
 * Settings → Workspace → Worktrees (#977): a fixed-height summary of the
 * isolated worktrees on this workspace. It never lists them — however many
 * there are it is the same five lines — and links to the full manager at
 * /settings/workspace/worktrees. "Clean up now" stays here as the one-click
 * safe fix.
 */
export function WorktreesSummaryCard() {
  const wt = useWorktrees();
  const { data, loaded } = wt;
  const items = toItems(data);
  const summary = summarize(items);
  const warnings = warningsFor(data, summary);
  const last = lastSweepLabel(wt);

  let counts: string;
  if (!loaded) counts = 'Loading…';
  else if (!data) counts = 'Could not load worktrees.';
  else if (!data.available) counts = 'Worktree isolation is not available in this workspace.';
  else counts = countsLine(summary) || 'No worktrees yet.';

  // One status line, always present: the most urgent warning (the rest in
  // its tooltip and on the page), or an all-clear.
  const top = warnings[0];
  const available = Boolean(data?.available);
  const statusTone = top ? top.tone : 'ok';
  const statusText = top
    ? `${top.text}${warnings.length > 1 ? ` (+${warnings.length - 1} more)` : ''}`
    : available ? 'Nothing needs your attention.' : '';

  return (
    <section class="settings-section wtm-card">
      <h2 class="settings-section-title">
        Worktrees
        <WorktreeStatPills wt={wt} />
      </h2>
      <p class="wtm-card-line wtm-card-counts" title={counts}>{counts}</p>
      <p
        class={`wtm-card-line wtm-card-status wtm-card-status-${statusTone}`}
        role={top ? 'status' : undefined}
        title={warnings.map((w) => w.text).join('\n') || undefined}
      >
        {statusText && <Icon name={top ? 'info' : 'check'} size={14} />}
        <span class="wtm-card-status-text">{statusText}</span>
      </p>
      <p class="wtm-card-line muted">
        {available && (last ? `Last automatic cleanup ${last}. ` : 'Automatic cleanup has not run yet. ')}
        <IsolationDocsLink />
      </p>
      <div class="wtm-card-actions">
        <a
          class="btn btn-primary btn-md"
          href={routeHref(WORKTREES_PAGE_PATH)}
          onClick={(e) => {
            if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
            e.preventDefault();
            navigate(WORKTREES_PAGE_PATH);
          }}
        >
          Manage worktrees <Icon name="chevron-right" size={14} />
        </a>
        {available && (
          <MutatorOnly>
            <SweepButton wt={wt} />
          </MutatorOnly>
        )}
      </div>
    </section>
  );
}
