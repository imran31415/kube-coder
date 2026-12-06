import { useEffect, useState } from 'preact/hooks';
import {
  cleanupWorktrees,
  listWorktrees,
  removeWorktree,
  suggestWorktreeCleanup,
  sweepWorktrees,
  type CleanupCandidate,
  type CleanupSuggestions,
  type WorktreeLeftover,
  type WorktreeList,
  type WorktreeRow,
} from '../../api/worktrees';
import { ApiError } from '../../api/client';
import { Button } from '../../components/primitives/Button';
import { Pill } from '../../components/primitives/Pill';
import { Icon } from '../../components/Icon';
import { ConfirmDialog } from '../../components/ConfirmDialog';
import { MutatorOnly } from '../../components/MutatorOnly';
import { pushToast } from '../../store/ui';
import { navigate, routeHref } from '../../store/router';
import {
  KEEP_REASON_LABEL,
  diffStatLabel,
  formatBytes,
  formatDuration,
  worktreeStateOf,
} from '../../util/worktree';

const STATE_PILL = {
  live: { tone: 'success', label: 'running' },
  idle: { tone: 'info', label: 'idle' },
  finished: { tone: 'neutral', label: 'finished' },
  orphaned: { tone: 'warn', label: 'no Build' },
  manual: { tone: 'info', label: 'made by hand' },
} as const;

/**
 * Settings → Worktrees (#701): every isolated worktree on the workspace disk,
 * who owns it, why the cleanup kept it, and a Remove for the ones nobody
 * needs. The cleanup itself runs on its own every 10 minutes and only ever
 * takes what holds nothing — this is for the rest.
 */
export function WorktreesSection() {
  const [data, setData] = useState<WorktreeList | null>(null);
  const [target, setTarget] = useState<{ row: WorktreeRow; force: boolean } | null>(null);
  const [leftover, setLeftover] = useState<WorktreeLeftover | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [suggestions, setSuggestions] = useState<CleanupSuggestions | null>(null);
  const [selected, setSelected] = useState<Record<string, boolean>>({});
  const [confirmCleanup, setConfirmCleanup] = useState(false);

  async function refresh() {
    try {
      setData(await listWorktrees());
    } catch {
      // Older server, or none reachable — the section still explains itself.
    }
  }
  useEffect(() => { void refresh(); }, []);

  async function onRemove(row: WorktreeRow, force: boolean) {
    setTarget(null);
    setBusy(row.path);
    try {
      const out = await removeWorktree(row.repo, row.slug, force);
      pushToast(`Removed ${row.slug}. Branch ${out.branch ?? row.branch} is kept.`, { kind: 'success' });
      await refresh();
    } catch (err) {
      const code = err instanceof ApiError ? (err.body as { code?: string } | null)?.code : undefined;
      if (code === 'dirty' && !force) {
        setTarget({ row, force: true });
      } else {
        pushToast(err instanceof ApiError ? err.message : String(err), { kind: 'danger' });
      }
    } finally {
      setBusy(null);
    }
  }

  async function onRemoveLeftover(item: WorktreeLeftover) {
    setLeftover(null);
    setBusy(item.path);
    try {
      await removeWorktree(item.repo, item.slug, true);
      pushToast(`Removed leftover folder ${item.slug}.`, { kind: 'success' });
      await refresh();
    } catch (err) {
      pushToast(err instanceof ApiError ? err.message : String(err), { kind: 'danger' });
    } finally {
      setBusy(null);
    }
  }

  async function onSweep() {
    setBusy('sweep');
    try {
      const r = await sweepWorktrees();
      pushToast(
        r.removed.length
          ? `Cleaned up ${r.removed.length} worktree${r.removed.length === 1 ? '' : 's'}.`
          : 'Nothing to clean up — every worktree still holds something.',
        { kind: r.removed.length ? 'success' : 'info' },
      );
      await refresh();
    } catch (err) {
      pushToast(err instanceof ApiError ? err.message : String(err), { kind: 'danger' });
    } finally {
      setBusy(null);
    }
  }

  async function onLoadSuggestions() {
    setBusy('suggest');
    try {
      const sug = await suggestWorktreeCleanup();
      setSuggestions(sug);
      const nextSel: Record<string, boolean> = {};
      for (const c of sug.candidates) {
        nextSel[`${c.repo}/${c.slug}`] = true;
      }
      setSelected(nextSel);
    } catch (err) {
      pushToast(err instanceof ApiError ? err.message : String(err), { kind: 'danger' });
    } finally {
      setBusy(null);
    }
  }

  function toggleCandidate(c: CleanupCandidate) {
    const key = `${c.repo}/${c.slug}`;
    setSelected((prev) => ({ ...prev, [key]: !prev[key] }));
  }

  async function onExecuteCleanup() {
    if (!suggestions) return;
    setConfirmCleanup(false);
    const chosen = suggestions.candidates
      .filter((c) => selected[`${c.repo}/${c.slug}`])
      .map((c) => ({ repo: c.repo, slug: c.slug }));
    if (chosen.length === 0) return;
    setBusy('cleanup');
    try {
      const res = await cleanupWorktrees(chosen, true);
      const freed = formatBytes(res.freed_bytes);
      pushToast(
        res.removed.length
          ? `Cleaned up ${res.removed.length} item${res.removed.length === 1 ? '' : 's'}${freed ? ` (${freed} freed)` : ''}.`
          : 'No items were removed.',
        { kind: res.removed.length ? 'success' : 'info' },
      );
      setSuggestions(null);
      setSelected({});
      await refresh();
    } catch (err) {
      pushToast(err instanceof ApiError ? err.message : String(err), { kind: 'danger' });
    } finally {
      setBusy(null);
    }
  }

  const rows = data?.worktrees ?? [];
  const leftovers = data?.leftovers ?? [];
  const totalSizeLabel = formatBytes(data?.total_bytes);
  const freeDiskLabel = formatBytes(data?.disk?.free_bytes);
  const chosenCandidates = (suggestions?.candidates ?? []).filter(
    (c) => selected[`${c.repo}/${c.slug}`],
  );
  const chosenBytes = chosenCandidates.reduce(
    (acc, c) => acc + (typeof c.size_bytes === 'number' ? c.size_bytes : 0),
    0,
  );
  return (
    <section class="settings-section">
      <h2 class="settings-section-title">
        Worktrees
        {data && (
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
        )}
      </h2>
      <p class="settings-row-hint muted">
        Builds started with <strong>Isolated worktree</strong> each get their own folder, branch and
        port under <span class="mono">{data?.root ?? '~/.worktrees'}</span>. Finished ones that changed
        nothing, or whose work is already pushed, are cleaned up automatically; anything else stays
        until you remove it. Removing a worktree never deletes its branch.{' '}
        <a
          href={routeHref('/docs/builds-worktrees')}
          onClick={(e) => { e.preventDefault(); navigate('/docs/builds-worktrees'); }}
        >
          How isolation works
        </a>
      </p>

      {data && !data.available && (
        <p class="settings-row-hint muted">Worktree isolation is not available in this workspace.</p>
      )}
      {data?.available && rows.length === 0 && (
        <p class="settings-row-hint muted">No worktrees yet.</p>
      )}

      {rows.length > 0 && (
        <div class="settings-subs">
          {rows.map((row) => {
            const stateKey = worktreeStateOf(row);
            const state = STATE_PILL[stateKey];
            const sizeLabel = formatBytes(row.size_bytes);
            const idleLabel = stateKey === 'idle' ? formatDuration(row.idle_seconds) : '';
            const dirtyPreview = row.keep_reason === 'dirty' && row.dirty_files?.length
              ? ` (${row.dirty_files.slice(0, 3).join(', ')}${row.dirty_files.length > 3 ? `, +${row.dirty_files.length - 3} more` : ''})`
              : '';
            return (
              <div class="settings-sub-row" key={row.path}>
                <div class="settings-sub-label">
                  <span class="settings-sub-name mono">{row.branch}</span>
                  <Pill tone={state.tone} mono>{state.label}</Pill>
                  {sizeLabel && <span class="muted mono">{sizeLabel}</span>}
                  {row.stat && row.stat.files_changed > 0 && (
                    <span class="muted">{diffStatLabel(row.stat)}</span>
                  )}
                </div>
                <div class="settings-sub-control">
                  <MutatorOnly>
                    <Button
                      variant="secondary"
                      type="button"
                      disabled={busy === row.path || row.live}
                      title={row.live ? 'Stop its Build first' : 'Delete the folder — the branch is kept'}
                      onClick={() => setTarget({ row, force: false })}
                    >
                      <Icon name="trash" size={14} /> Remove
                    </Button>
                  </MutatorOnly>
                </div>
                <div class="settings-sub-note settings-radio-hint muted">
                  <span class="mono">{row.path}</span>
                  {row.port ? <> · port <span class="mono">{row.port}</span></> : null}
                  {idleLabel ? <> · idle {idleLabel}</> : null}
                  {row.task_id && (
                    <>
                      {' · '}
                      <a
                        href={routeHref(`/tasks/${encodeURIComponent(row.task_id)}/changes`)}
                        onClick={(e) => {
                          e.preventDefault();
                          navigate(`/tasks/${encodeURIComponent(row.task_id)}/changes`);
                        }}
                      >
                        {row.owner_name || row.task_id}
                      </a>
                    </>
                  )}
                  {row.keep_reason && KEEP_REASON_LABEL[row.keep_reason] && (
                    <> · kept: {KEEP_REASON_LABEL[row.keep_reason]}{dirtyPreview}</>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}

      {leftovers.length > 0 && (
        <>
          <h3 class="settings-subsection-title">Leftover folders</h3>
          <p class="settings-row-hint muted">
            These folders have no worktree record, usually because a removal was interrupted. They
            use disk space, and cleanup leaves them alone because nothing says what is in them.
          </p>
          <div class="settings-subs">
            {leftovers.map((item) => (
              <div class="settings-sub-row" key={item.path}>
                <div class="settings-sub-label">
                  <span class="settings-sub-name mono">{item.slug}</span>
                  <Pill tone="warn" mono>{item.live ? 'in use' : 'leftover'}</Pill>
                  {formatBytes(item.size_bytes) && (
                    <span class="muted mono">{formatBytes(item.size_bytes)}</span>
                  )}
                </div>
                <div class="settings-sub-control">
                  <MutatorOnly>
                    <Button
                      variant="secondary"
                      type="button"
                      disabled={busy === item.path || item.live}
                      title={item.live ? 'A running task is working in this folder' : 'Delete this folder'}
                      onClick={() => setLeftover(item)}
                    >
                      <Icon name="trash" size={14} /> Remove
                    </Button>
                  </MutatorOnly>
                </div>
                <div class="settings-sub-note settings-radio-hint muted">
                  <span class="mono">{item.path}</span>
                </div>
              </div>
            ))}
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
                onClick={() => void onLoadSuggestions()}
              >
                {busy === 'suggest' ? 'Checking…' : 'Suggest cleanup'}
              </Button>
            </div>
          </div>

          {suggestions && (
            <div class="settings-subs">
              {suggestions.candidates.length === 0 ? (
                <p class="settings-row-hint muted">
                  No cleanup candidates right now — every worktree is active, dirty, unpushed, or
                  holds secrets.
                </p>
              ) : (
                <>
                  <p class="settings-row-hint muted">
                    {suggestions.candidates.length} candidate{suggestions.candidates.length === 1 ? '' : 's'}
                    {formatBytes(suggestions.reclaimable_bytes) ? ` (${formatBytes(suggestions.reclaimable_bytes)} reclaimable)` : ''}.
                    Uncheck anything you want to keep.
                  </p>
                  {suggestions.candidates.map((c) => {
                    const key = `${c.repo}/${c.slug}`;
                    const sz = formatBytes(c.size_bytes);
                    return (
                      <div class="settings-sub-row" key={key}>
                        <div class="settings-sub-label">
                          <label>
                            <input
                              type="checkbox"
                              checked={Boolean(selected[key])}
                              onChange={() => toggleCandidate(c)}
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
                    <div class="settings-row-label">
                      Approve selected cleanup
                    </div>
                    <div class="settings-row-control">
                      <Button
                        type="button"
                        disabled={chosenCandidates.length === 0 || busy === 'cleanup'}
                        onClick={() => setConfirmCleanup(true)}
                      >
                        {busy === 'cleanup'
                          ? 'Cleaning…'
                          : `Clean up ${chosenCandidates.length} selected${formatBytes(chosenBytes) ? ` (${formatBytes(chosenBytes)})` : ''}`}
                      </Button>
                    </div>
                  </div>
                </>
              )}
            </div>
          )}

          <div class="settings-row">
            <div class="settings-row-label">
              Clean up now
              <div class="settings-radio-hint muted">
                Runs the automatic cleanup immediately. It only removes worktrees whose Build has
                finished and that hold nothing unique.
                {data.sweep.last_run_at && (
                  <> Last run {new Date(data.sweep.last_run_at * 1000).toLocaleString()}.</>
                )}
              </div>
            </div>
            <div class="settings-row-control">
              <Button type="button" disabled={busy === 'sweep'} onClick={() => void onSweep()}>
                {busy === 'sweep' ? 'Cleaning…' : 'Clean up now'}
              </Button>
            </div>
          </div>
        </MutatorOnly>
      )}

      <ConfirmDialog
        open={target !== null && !target.force}
        title="Remove this worktree?"
        body={target ? `The folder ${target.row.path} is deleted. The branch ${target.row.branch} and its commits are kept.` : ''}
        confirmLabel="Remove worktree"
        destructive
        onConfirm={() => target && void onRemove(target.row, false)}
        onCancel={() => setTarget(null)}
      />
      <ConfirmDialog
        open={target !== null && target.force}
        title="Discard uncommitted changes?"
        body={target ? `${target.row.path} has changes that were never committed. Removing it deletes them for good; committed work on ${target.row.branch} is kept.` : ''}
        confirmLabel="Discard and remove"
        destructive
        onConfirm={() => target && void onRemove(target.row, true)}
        onCancel={() => setTarget(null)}
      />
      <ConfirmDialog
        open={leftover !== null}
        title="Delete this leftover folder?"
        body={leftover
          ? `${leftover.path} and everything in it is deleted for good.${leftover.has_git ? ' It is still a git checkout, so anything uncommitted in it is lost.' : ''} No branch is deleted.`
          : ''}
        confirmLabel="Delete folder"
        destructive
        onConfirm={() => leftover && void onRemoveLeftover(leftover)}
        onCancel={() => setLeftover(null)}
      />
      <ConfirmDialog
        open={confirmCleanup}
        title={`Clean up ${chosenCandidates.length} worktree${chosenCandidates.length === 1 ? '' : 's'}?`}
        body={chosenCandidates.map((c) => `${c.slug}${formatBytes(c.size_bytes) ? ` (${formatBytes(c.size_bytes)})` : ''}: ${c.what}`).join('\n')}
        confirmLabel="Approve and clean up"
        destructive
        onConfirm={() => void onExecuteCleanup()}
        onCancel={() => setConfirmCleanup(false)}
      />
    </section>
  );
}
