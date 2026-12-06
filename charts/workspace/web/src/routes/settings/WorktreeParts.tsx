/**
 * Building blocks shared by the Worktrees summary card and the Worktrees page
 * (#977). Every one of them reads and acts through useWorktrees().
 */
import type { WorktreeLeftover, WorktreeRow } from '../../api/worktrees';
import { Button } from '../../components/primitives/Button';
import { Pill } from '../../components/primitives/Pill';
import { Icon } from '../../components/Icon';
import { ConfirmDialog } from '../../components/ConfirmDialog';
import { MutatorOnly } from '../../components/MutatorOnly';
import { navigate, routeHref } from '../../store/router';
import { formatBytes } from '../../util/worktree';
import { worktreeKey, type WorktreesController } from './useWorktrees';

export const STATE_PILL = {
  live: { tone: 'success', label: 'running' },
  idle: { tone: 'info', label: 'idle' },
  finished: { tone: 'neutral', label: 'finished' },
  orphaned: { tone: 'warn', label: 'no Build' },
  manual: { tone: 'info', label: 'made by hand' },
} as const;

export function OwnerLink({ row }: { row: WorktreeRow }) {
  const to = `/tasks/${encodeURIComponent(row.task_id)}/changes`;
  return (
    <a
      href={routeHref(to)}
      onClick={(e) => {
        if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return;
        e.preventDefault();
        navigate(to);
      }}
    >
      {row.owner_name || row.task_id}
    </a>
  );
}

/** Remove for one worktree. A running Build's worktree cannot be removed here. */
export function RemoveButton({ row, wt }: { row: WorktreeRow; wt: WorktreesController }) {
  return (
    <MutatorOnly>
      <Button
        variant="secondary"
        type="button"
        disabled={wt.busy === row.path || row.live}
        title={row.live ? 'Stop its Build first' : 'Delete the folder — the branch is kept'}
        aria-label={`Remove ${row.branch}`}
        onClick={() => wt.askRemove(row)}
      >
        <Icon name="trash" size={14} /> Remove
      </Button>
    </MutatorOnly>
  );
}

/** Remove for one leftover folder. Not while a live task works in it. */
export function RemoveLeftoverButton({ item, wt }: { item: WorktreeLeftover; wt: WorktreesController }) {
  return (
    <MutatorOnly>
      <Button
        variant="secondary"
        type="button"
        disabled={wt.busy === item.path || item.live}
        title={item.live ? 'A running task is working in this folder' : 'Delete this folder'}
        aria-label={`Remove ${item.slug}`}
        onClick={() => wt.askRemoveLeftover(item)}
      >
        <Icon name="trash" size={14} /> Remove
      </Button>
    </MutatorOnly>
  );
}

/**
 * The cleanup candidates with a checkbox each, and the approve button. The
 * caller decides where it sits (inline, or in a drawer on the Worktrees page).
 */
export function CleanupSuggestionsPanel({ wt }: { wt: WorktreesController }) {
  const { suggestions, selected, chosenCandidates, chosenBytes } = wt;
  if (!suggestions) return null;
  if (suggestions.candidates.length === 0) {
    return (
      <p class="settings-row-hint muted">
        No cleanup candidates right now — every worktree is active, dirty, unpushed, or holds
        secrets.
      </p>
    );
  }
  const n = suggestions.candidates.length;
  const reclaimable = formatBytes(suggestions.reclaimable_bytes);
  return (
    <>
      <p class="settings-row-hint muted">
        {n} candidate{n === 1 ? '' : 's'}
        {reclaimable ? ` (${reclaimable} reclaimable)` : ''}. Uncheck anything you want to keep.
      </p>
      {suggestions.candidates.map((c) => {
        const key = worktreeKey(c);
        const sz = formatBytes(c.size_bytes);
        return (
          <div class="settings-sub-row" key={key}>
            <div class="settings-sub-label">
              <label>
                <input
                  type="checkbox"
                  checked={Boolean(selected[key])}
                  onChange={() => wt.toggleCandidate(c)}
                />{' '}
                <span class="settings-sub-name mono">{c.branch || c.slug}</span>
              </label>
              <Pill tone={c.state === 'idle' ? 'info' : 'neutral'} mono>{c.state}</Pill>
              {sz && <span class="muted mono">{sz}</span>}
            </div>
            <div class="settings-sub-note settings-radio-hint muted">
              {c.reasons.join(' · ')} — {c.what}
            </div>
          </div>
        );
      })}
      <div class="settings-row">
        <div class="settings-row-label">Approve selected cleanup</div>
        <div class="settings-row-control">
          <Button
            type="button"
            disabled={chosenCandidates.length === 0 || wt.busy === 'cleanup'}
            onClick={wt.askCleanup}
          >
            {wt.busy === 'cleanup'
              ? 'Cleaning…'
              : `Clean up ${chosenCandidates.length} selected${formatBytes(chosenBytes) ? ` (${formatBytes(chosenBytes)})` : ''}`}
          </Button>
        </div>
      </div>
    </>
  );
}

/** The safe sweep: only takes finished worktrees that hold nothing unique. */
export function SweepButton({ wt, variant }: { wt: WorktreesController; variant?: 'primary' | 'secondary' }) {
  return (
    <Button type="button" variant={variant} disabled={wt.busy === 'sweep'} onClick={() => void wt.sweep()}>
      {wt.busy === 'sweep' ? 'Cleaning…' : 'Clean up now'}
    </Button>
  );
}

export function lastSweepLabel(wt: WorktreesController): string {
  const at = wt.data?.sweep.last_run_at;
  return at ? new Date(at * 1000).toLocaleString() : '';
}

/** Every confirm step the hook can raise. Mount once per surface. */
export function WorktreeDialogs({ wt }: { wt: WorktreesController }) {
  const { removeTarget: target, leftoverTarget: leftover, chosenCandidates, bulkTargets: bulk } = wt;
  const bulkBytes = formatBytes((bulk ?? []).reduce((a, t) => a + (t.size_bytes ?? 0), 0) || null);
  return (
    <>
      <ConfirmDialog
        open={target !== null && !target.force}
        title="Remove this worktree?"
        body={target ? `The folder ${target.row.path} is deleted. The branch ${target.row.branch} and its commits are kept.` : ''}
        confirmLabel="Remove worktree"
        destructive
        onConfirm={() => target && void wt.remove(target.row, false)}
        onCancel={wt.cancelRemove}
      />
      <ConfirmDialog
        open={target !== null && target.force}
        title="Discard uncommitted changes?"
        body={target ? `${target.row.path} has changes that were never committed. Removing it deletes them for good; committed work on ${target.row.branch} is kept.` : ''}
        confirmLabel="Discard and remove"
        destructive
        onConfirm={() => target && void wt.remove(target.row, true)}
        onCancel={wt.cancelRemove}
      />
      <ConfirmDialog
        open={leftover !== null}
        title="Delete this leftover folder?"
        body={leftover
          ? `${leftover.path} and everything in it is deleted for good.${leftover.has_git ? ' It is still a git checkout, so anything uncommitted in it is lost.' : ''} No branch is deleted.`
          : ''}
        confirmLabel="Delete folder"
        destructive
        onConfirm={() => leftover && void wt.removeLeftover(leftover)}
        onCancel={wt.cancelRemoveLeftover}
      />
      <ConfirmDialog
        open={wt.confirmCleanup}
        title={`Clean up ${chosenCandidates.length} worktree${chosenCandidates.length === 1 ? '' : 's'}?`}
        body={chosenCandidates.map((c) => `${c.slug}${formatBytes(c.size_bytes) ? ` (${formatBytes(c.size_bytes)})` : ''}: ${c.what}`).join('\n')}
        confirmLabel="Approve and clean up"
        destructive
        onConfirm={() => void wt.executeCleanup()}
        onCancel={wt.cancelCleanup}
      />
      <ConfirmDialog
        open={bulk !== null}
        title={`Remove ${bulk?.length ?? 0} item${bulk?.length === 1 ? '' : 's'}${bulkBytes ? ` (${bulkBytes})` : ''}?`}
        body={bulk
          ? `${bulk.map((t) => t.name).join(', ')}. Each folder is deleted; branches and their commits are kept. Only what the cleanup check confirms is safe is removed — anything with uncommitted or unpushed work is skipped and listed.`
          : ''}
        confirmLabel="Approve and remove"
        destructive
        onConfirm={() => bulk && void wt.removeMany(bulk)}
        onCancel={wt.cancelRemoveMany}
      />
    </>
  );
}

/** `count / max` and the total size (free disk in its tooltip). */
export function WorktreeStatPills({ wt }: { wt: WorktreesController }) {
  const data = wt.data;
  if (!data) return null;
  const totalSizeLabel = formatBytes(data.total_bytes);
  const freeDiskLabel = formatBytes(data.disk?.free_bytes);
  return (
    <>
      <Pill tone={data.count >= data.max ? 'warn' : 'neutral'} mono title="In use of KC_MAX_WORKTREES">
        {data.count} / {data.max}
      </Pill>
      {totalSizeLabel && (
        <Pill tone="neutral" mono title={freeDiskLabel ? `${freeDiskLabel} free on disk` : 'Total worktree disk usage'}>
          {totalSizeLabel}
        </Pill>
      )}
    </>
  );
}

/** In-app link to the isolation guide. */
export function IsolationDocsLink({ label = 'How isolation works' }: { label?: string }) {
  return (
    <a
      href={routeHref('/docs/builds-worktrees')}
      onClick={(e) => { e.preventDefault(); navigate('/docs/builds-worktrees'); }}
    >
      {label}
    </a>
  );
}
