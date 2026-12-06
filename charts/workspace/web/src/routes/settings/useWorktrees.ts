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
import { pushToast } from '../../store/ui';
import { formatBytes } from '../../util/worktree';

/** `repo/slug` — how a worktree or leftover is keyed for selection. */
export const worktreeKey = (item: { repo: string; slug: string }) => `${item.repo}/${item.slug}`;

/** What `busy` names while a request is in flight: a row's path, or an action. */
export type WorktreesBusy = string | null;

function errorText(err: unknown): string {
  return err instanceof ApiError ? err.message : String(err);
}

const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

/**
 * Everything Settings → Worktrees does, as one hook (#977): the list, the
 * per-row and leftover removals with their confirm steps, the safe sweep,
 * the cleanup suggestions with their selection, and the approved cleanup.
 * The summary card and the full Worktrees page both drive it, so the two can
 * never disagree about what a button does.
 */
export function useWorktrees() {
  const [data, setData] = useState<WorktreeList | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [removeTarget, setRemoveTarget] = useState<{ row: WorktreeRow; force: boolean } | null>(null);
  const [leftoverTarget, setLeftoverTarget] = useState<WorktreeLeftover | null>(null);
  const [busy, setBusy] = useState<WorktreesBusy>(null);
  const [suggestions, setSuggestions] = useState<CleanupSuggestions | null>(null);
  const [selected, setSelected] = useState<Record<string, boolean>>({});
  const [confirmCleanup, setConfirmCleanup] = useState(false);

  async function refresh() {
    try {
      setData(await listWorktrees());
    } catch {
      // Older server, or none reachable — the UI still explains itself.
    } finally {
      setLoaded(true);
    }
  }
  useEffect(() => { void refresh(); }, []);

  async function remove(row: WorktreeRow, force: boolean) {
    setRemoveTarget(null);
    setBusy(row.path);
    try {
      const out = await removeWorktree(row.repo, row.slug, force);
      pushToast(`Removed ${row.slug}. Branch ${out.branch ?? row.branch} is kept.`, { kind: 'success' });
      await refresh();
    } catch (err) {
      const code = err instanceof ApiError ? (err.body as { code?: string } | null)?.code : undefined;
      if (code === 'dirty' && !force) {
        // The server found uncommitted work: ask again, this time to discard it.
        setRemoveTarget({ row, force: true });
      } else {
        pushToast(errorText(err), { kind: 'danger' });
      }
    } finally {
      setBusy(null);
    }
  }

  async function removeLeftover(item: WorktreeLeftover) {
    setLeftoverTarget(null);
    setBusy(item.path);
    try {
      await removeWorktree(item.repo, item.slug, true);
      pushToast(`Removed leftover folder ${item.slug}.`, { kind: 'success' });
      await refresh();
    } catch (err) {
      pushToast(errorText(err), { kind: 'danger' });
    } finally {
      setBusy(null);
    }
  }

  async function sweep() {
    setBusy('sweep');
    try {
      const r = await sweepWorktrees();
      pushToast(
        r.removed.length
          ? `Cleaned up ${plural(r.removed.length, 'worktree')}.`
          : 'Nothing to clean up — every worktree still holds something.',
        { kind: r.removed.length ? 'success' : 'info' },
      );
      await refresh();
    } catch (err) {
      pushToast(errorText(err), { kind: 'danger' });
    } finally {
      setBusy(null);
    }
  }

  async function loadSuggestions() {
    setBusy('suggest');
    try {
      const sug = await suggestWorktreeCleanup();
      setSuggestions(sug);
      // Every candidate starts ticked; the user unticks what they want kept.
      const nextSel: Record<string, boolean> = {};
      for (const c of sug.candidates) nextSel[worktreeKey(c)] = true;
      setSelected(nextSel);
      return sug;
    } catch (err) {
      pushToast(errorText(err), { kind: 'danger' });
      return null;
    } finally {
      setBusy(null);
    }
  }

  function toggleCandidate(c: CleanupCandidate) {
    const key = worktreeKey(c);
    setSelected((prev) => ({ ...prev, [key]: !prev[key] }));
  }

  function closeSuggestions() {
    setSuggestions(null);
    setSelected({});
    setConfirmCleanup(false);
  }

  const chosenCandidates = (suggestions?.candidates ?? []).filter((c) => selected[worktreeKey(c)]);
  const chosenBytes = chosenCandidates.reduce(
    (acc, c) => acc + (typeof c.size_bytes === 'number' ? c.size_bytes : 0),
    0,
  );

  async function executeCleanup() {
    if (!suggestions) return;
    setConfirmCleanup(false);
    const chosen = chosenCandidates.map((c) => ({ repo: c.repo, slug: c.slug }));
    if (chosen.length === 0) return;
    setBusy('cleanup');
    try {
      const res = await cleanupWorktrees(chosen, true);
      const freed = formatBytes(res.freed_bytes);
      pushToast(
        res.removed.length
          ? `Cleaned up ${plural(res.removed.length, 'item')}${freed ? ` (${freed} freed)` : ''}.`
          : 'No items were removed.',
        { kind: res.removed.length ? 'success' : 'info' },
      );
      setSuggestions(null);
      setSelected({});
      await refresh();
    } catch (err) {
      pushToast(errorText(err), { kind: 'danger' });
    } finally {
      setBusy(null);
    }
  }

  return {
    data,
    /** True once the first list request has settled, success or not. */
    loaded,
    busy,
    refresh,
    // Single worktree removal (with the dirty → force escalation).
    removeTarget,
    askRemove: (row: WorktreeRow) => setRemoveTarget({ row, force: false }),
    cancelRemove: () => setRemoveTarget(null),
    remove,
    // Leftover folder removal.
    leftoverTarget,
    askRemoveLeftover: (item: WorktreeLeftover) => setLeftoverTarget(item),
    cancelRemoveLeftover: () => setLeftoverTarget(null),
    removeLeftover,
    // The automatic cleanup, run now.
    sweep,
    // Cleanup suggestions and the approved cleanup.
    suggestions,
    selected,
    loadSuggestions,
    toggleCandidate,
    closeSuggestions,
    chosenCandidates,
    chosenBytes,
    confirmCleanup,
    askCleanup: () => setConfirmCleanup(true),
    cancelCleanup: () => setConfirmCleanup(false),
    executeCleanup,
  };
}

export type WorktreesController = ReturnType<typeof useWorktrees>;
