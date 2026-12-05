/**
 * Small, pure helpers for isolated Builds (#701), shared by the task list,
 * the Changes tab, Settings → Worktrees and the Board review card so every
 * surface words the same numbers the same way.
 */
import type { WorktreeStat, WorktreeStatus } from '../api/tasks';

type Counts = Pick<WorktreeStat | WorktreeStatus, 'files_changed' | 'insertions' | 'deletions'>;

/** "3 files changed (+40 −12)", "1 file changed", "No changes". */
export function diffStatLabel(s: Counts | null | undefined): string {
  if (!s) return '';
  if (!s.files_changed) return 'No changes';
  const files = `${s.files_changed} file${s.files_changed === 1 ? '' : 's'} changed`;
  if (!s.insertions && !s.deletions) return files;
  return `${files} (+${s.insertions} −${s.deletions})`;
}

/**
 * Whether a Board run would put several agents in ONE checkout: a repository
 * is set, isolation is off, and more than one item runs at once. That is the
 * collision #701 exists to prevent, so the Runs form warns before it starts.
 */
export function shouldWarnSharedTree(workdir: string, isolate: boolean, concurrency: number): boolean {
  return Boolean(workdir) && !isolate && concurrency > 1;
}

export type WorktreeState = 'live' | 'idle' | 'finished' | 'orphaned' | 'manual';

/** How Settings labels a worktree's owner. */
export function worktreeStateOf(row: { task_id: string; live: boolean; owner_status: string }): WorktreeState {
  if (!row.task_id) return 'manual';
  if (row.live) {
    return row.owner_status === 'waiting-for-input' ? 'idle' : 'live';
  }
  if (!row.owner_status) return 'orphaned';
  return 'finished';
}

/** Human wording for the cleanup sweep's keep reasons. */
export const KEEP_REASON_LABEL: Record<string, string> = {
  live: 'its Build is running',
  recent: 'recently used',
  not_terminal: 'its Build has not finished',
  dirty: 'has uncommitted changes',
  unpushed: 'has commits not on any remote',
  repo_missing: 'its repository is gone',
  error: 'could not be checked',
  publishing: 'is being published',
  ignored_secrets: 'holds ignored .env-style files',
  git_timeout: 'git timed out, cleanup will try again',
  git_failed: 'git could not remove it',
  remove_incomplete: 'its removal is not finished, cleanup will try again',
};

/** Short SHA for display. */
export const sha7 = (sha: string | null | undefined) => (sha ? sha.slice(0, 7) : '');

/** Human-readable byte size (e.g. "142 MB"). */
export function formatBytes(bytes: number | null | undefined): string {
  if (bytes == null || !Number.isFinite(bytes) || bytes < 0) return '';
  if (bytes < 1024) return `${Math.round(bytes)} B`;
  const units = ['KB', 'MB', 'GB', 'TB'];
  let val = bytes / 1024;
  let i = 0;
  while (val >= 1024 && i < units.length - 1) {
    val /= 1024;
    i += 1;
  }
  return `${val >= 10 ? Math.round(val) : val.toFixed(1)} ${units[i]}`;
}

/** Short duration (e.g. "2h 15m", "45m", "30s"). */
export function formatDuration(seconds: number | null | undefined): string {
  if (seconds == null || !Number.isFinite(seconds) || seconds < 0) return '';
  const s = Math.floor(seconds);
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m`;
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  return m > 0 ? `${h}h ${m}m` : `${h}h`;
}
