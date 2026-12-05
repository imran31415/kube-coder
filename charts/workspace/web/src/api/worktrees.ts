import { apiDelete, apiGet, apiPost } from './client';
import type { WorktreeRemoved, WorktreeStat } from './tasks';

/** One isolated worktree on the workspace disk (Settings → Worktrees, #701). */
export interface WorktreeRow {
  /** The repository's folder under ~/.worktrees. */
  repo: string;
  slug: string;
  path: string;
  branch: string;
  port: number | null;
  source_root: string;
  /**
   * The Build that owns it — or, for a worktree no Build owns, the live task
   * working in it (#791). '' for a hand-made worktree nobody is in.
   */
  task_id: string;
  owner_name: string;
  owner_status: string;
  waiting_reason?: string;
  idle_seconds?: number | null;
  live: boolean;
  created_by: string;
  created_at: number | null;
  stat: WorktreeStat | null;
  size_bytes?: number | null;
  /** Why the last cleanup pass kept it ('live', 'dirty', 'unpushed', …), or ''. */
  keep_reason: string;
  dirty_files?: string[];
}

/**
 * A folder in a worktree slot with no manifest: a removal cut off partway, or
 * one made by hand (#853). Cleanup never touches these.
 */
export interface WorktreeLeftover {
  repo: string;
  slug: string;
  path: string;
  /** Still a git checkout, so it may hold work nothing else records. */
  has_git: boolean;
  modified_at: number;
  live: boolean;
  size_bytes?: number | null;
}

export interface WorktreeSweepStatus {
  running: boolean;
  last_run_at: number | null;
  removed: number;
  kept: number;
  error: string;
}

export interface DiskStats {
  total_bytes: number;
  free_bytes: number;
  used_bytes: number;
}

export interface WorktreeList {
  worktrees: WorktreeRow[];
  /** Absent on a server older than #853. */
  leftovers?: WorktreeLeftover[];
  count: number;
  max: number;
  root: string;
  available: boolean;
  total_bytes?: number;
  disk?: DiskStats | null;
  sweep: WorktreeSweepStatus;
}

export interface CleanupCandidate {
  repo: string;
  slug: string;
  path: string;
  branch: string;
  task_id: string;
  owner_name: string;
  state: string;
  action: 'stop_and_remove' | 'remove_worktree' | 'remove_leftover' | 'finish_removal';
  requires_stop: boolean;
  leftover: boolean;
  idle_seconds: number | null;
  waiting_reason: string;
  size_bytes: number | null;
  pristine: boolean;
  pushed: boolean;
  merged: boolean;
  merge_method: string;
  merge_target: string;
  reasons: string[];
  what: string;
}

export interface CleanupSuggestions {
  candidates: CleanupCandidate[];
  kept: { path: string; slug: string; repo: string; reason: string; size_bytes?: number | null; dirty_files?: string[] }[];
  reclaimable_bytes: number;
  total_bytes: number;
  at: number;
}

export interface CleanupResult {
  removed: { repo: string; slug: string; path: string; branch: string; task_id: string; action: string; size_bytes: number | null }[];
  skipped: { repo: string; slug: string; reason: string; error?: string }[];
  freed_bytes: number;
}

export interface SweepReport {
  removed: { path: string; slug: string; reason: string; task_id: string }[];
  kept: { path: string; slug: string; reason: string }[];
  at: number;
  dry_run: boolean;
}

export const listWorktrees = () => apiGet<WorktreeList>('/api/worktrees');

export const removeWorktree = (repo: string, slug: string, force = false) =>
  apiDelete<WorktreeRemoved>(
    `/api/worktrees/${encodeURIComponent(repo)}/${encodeURIComponent(slug)}${force ? '?force=1' : ''}`,
  );

export const sweepWorktrees = (dryRun = false) =>
  apiPost<SweepReport>('/api/worktrees/sweep', { dry_run: dryRun });

export const suggestWorktreeCleanup = () =>
  apiGet<CleanupSuggestions>('/api/worktrees/cleanup-suggestions');

export const cleanupWorktrees = (targets: { repo: string; slug: string }[], approved: boolean) =>
  apiPost<CleanupResult>('/api/worktrees/cleanup', { targets, approved });
