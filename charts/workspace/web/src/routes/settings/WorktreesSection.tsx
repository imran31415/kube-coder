import { Button } from '../../components/primitives/Button';
import { MutatorOnly } from '../../components/MutatorOnly';
import { useWorktrees } from './useWorktrees';
import {
  CleanupSuggestionsPanel,
  IsolationDocsLink,
  LEFTOVER_HINT,
  LeftoverRow,
  SweepRow,
  WorktreeDialogs,
  WorktreeRowItem,
  WorktreeStatPills,
} from './WorktreeParts';

/**
 * Settings → Worktrees (#701): every isolated worktree on the workspace disk,
 * who owns it, why the cleanup kept it, and a Remove for the ones nobody
 * needs. The cleanup itself runs on its own every 10 minutes and only ever
 * takes what holds nothing — this is for the rest.
 */
export function WorktreesSection() {
  const wt = useWorktrees();
  const { data, busy, suggestions } = wt;
  const rows = data?.worktrees ?? [];
  const leftovers = data?.leftovers ?? [];
  return (
    <section class="settings-section">
      <h2 class="settings-section-title">
        Worktrees
        <WorktreeStatPills wt={wt} />
      </h2>
      <p class="settings-row-hint muted">
        Builds started with <strong>Isolated worktree</strong> each get their own folder, branch and
        port under <span class="mono">{data?.root ?? '~/.worktrees'}</span>. Finished ones that changed
        nothing, or whose work is already pushed, are cleaned up automatically; anything else stays
        until you remove it. Removing a worktree never deletes its branch.{' '}
        <IsolationDocsLink />
      </p>

      {data && !data.available && (
        <p class="settings-row-hint muted">Worktree isolation is not available in this workspace.</p>
      )}
      {data?.available && rows.length === 0 && (
        <p class="settings-row-hint muted">No worktrees yet.</p>
      )}

      {rows.length > 0 && (
        <div class="settings-subs">
          {rows.map((row) => <WorktreeRowItem key={row.path} row={row} wt={wt} />)}
        </div>
      )}

      {leftovers.length > 0 && (
        <>
          <h3 class="settings-subsection-title">Leftover folders</h3>
          <p class="settings-row-hint muted">{LEFTOVER_HINT}</p>
          <div class="settings-subs">
            {leftovers.map((item) => <LeftoverRow key={item.path} item={item} wt={wt} />)}
          </div>
        </>
      )}

      {data?.available && (
        <MutatorOnly>
          <div class="settings-row">
            <div class="settings-row-label">
              Review cleanup suggestions
              <div class="settings-radio-hint muted">
                Preview idle Builds, merged worktrees and leftover folders that are safe to remove,
                with disk space and reasons, before you approve anything.
              </div>
            </div>
            <div class="settings-row-control">
              <Button
                variant="secondary"
                type="button"
                disabled={busy === 'suggest' || busy === 'cleanup'}
                onClick={() => void wt.loadSuggestions()}
              >
                {busy === 'suggest' ? 'Checking…' : 'Suggest cleanup'}
              </Button>
            </div>
          </div>

          {suggestions && (
            <div class="settings-subs">
              <CleanupSuggestionsPanel wt={wt} />
            </div>
          )}

          <SweepRow wt={wt} />
        </MutatorOnly>
      )}

      <WorktreeDialogs wt={wt} />
    </section>
  );
}
