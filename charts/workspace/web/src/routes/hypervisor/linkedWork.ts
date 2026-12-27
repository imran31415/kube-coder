import type { LinkedItem, LinkedPhase } from '../../api/hypervisor';
import { ago } from './runDefaults';
import { boardRunPath } from '../board/runLinks';

/**
 * Pure helpers behind the chat's "Linked work" section (#1157): the summary
 * line, the order rows show in, and the 24-hour fold. Kept out of the
 * component so vitest covers them without rendering.
 */

/** Items that ended longer ago than this fold under "Show N earlier". */
export const FOLD_AFTER_SEC = 24 * 3600;

/** Faster while anything is live, slower once everything has settled. */
export const POLL_LIVE_MS = 8_000;
export const POLL_IDLE_MS = 20_000;

export interface LinkedGroups {
  /** Shown straight away. */
  recent: LinkedItem[];
  /** Ended more than 24h ago: behind "Show N earlier". Nothing is dropped. */
  earlier: LinkedItem[];
}

export function counts(items: LinkedItem[]): Record<LinkedPhase, number> {
  const out: Record<LinkedPhase, number> = { waiting: 0, running: 0, done: 0 };
  for (const it of items) out[it.phase] = (out[it.phase] ?? 0) + 1;
  return out;
}

/** "2 running · 1 waiting · 3 done", leaving out the zeros. */
export function summaryLine(items: LinkedItem[]): string {
  const c = counts(items);
  const parts: string[] = [];
  if (c.running) parts.push(`${c.running} running`);
  if (c.waiting) parts.push(`${c.waiting} waiting`);
  if (c.done) parts.push(`${c.done} done`);
  return parts.join(' · ');
}

/** The count a badge shows: everything still in flight. */
export function liveCount(items: LinkedItem[]): number {
  const c = counts(items);
  return c.running + c.waiting;
}

/** A Build waiting for input is what the user has to act on. */
export function needsYou(it: LinkedItem): boolean {
  return it.kind === 'build' && it.phase === 'waiting';
}

/** Waiting Builds first, then newest first. Stable for equal keys. */
export function sortLinked(items: LinkedItem[]): LinkedItem[] {
  return items
    .map((it, i) => ({ it, i }))
    .sort((a, b) => {
      const w = Number(needsYou(b.it)) - Number(needsYou(a.it));
      if (w) return w;
      const t = (b.it.created_at ?? 0) - (a.it.created_at ?? 0);
      return t || a.i - b.i;
    })
    .map((x) => x.it);
}

/** Sort, then split off what ended more than 24h ago. */
export function groupLinked(items: LinkedItem[], nowSec: number): LinkedGroups {
  const recent: LinkedItem[] = [];
  const earlier: LinkedItem[] = [];
  for (const it of sortLinked(items)) {
    const old = it.ended_at != null && nowSec - it.ended_at > FOLD_AFTER_SEC;
    (old && !needsYou(it) ? earlier : recent).push(it);
  }
  return { recent, earlier };
}

/** The row's time hint: "12m" while live, "done 3h ago" once ended. */
export function timeHint(it: LinkedItem, nowSec: number): string {
  if (it.ended_at != null) {
    const a = ago(it.ended_at, nowSec);
    return a === 'now' ? 'just now' : a ? `${a} ago` : '';
  }
  return ago(it.created_at, nowSec);
}

/** A one-word status for a row's label. */
export function statusLabel(it: LinkedItem): string {
  if (it.kind === 'build') {
    return it.status === 'waiting-for-input' ? 'needs you' : it.status;
  }
  if (it.kind === 'factory_run') {
    return it.status === 'interrupted' ? 'needs attention' : it.status;
  }
  if (it.timed_out) return 'timed out';
  return (
    {
      armed: 'watching',
      fired: 'fired',
      delivered: 'fired',
      timeout: 'timed out',
      cancelled: 'cancelled',
    } as Record<string, string>
  )[it.state] ?? it.state;
}

/** A stable fingerprint of a response, so a poll that changed nothing sets
 *  no state (#833: an idle poll plus a no-op setState leaks closures). */
export function fingerprint(items: LinkedItem[]): string {
  return JSON.stringify(items);
}

/** The in-app path a row opens, or null when it opens nothing. */
export function rowPath(it: LinkedItem): string | null {
  if (it.kind === 'build') return `/tasks/${encodeURIComponent(it.task_id)}`;
  if (it.kind === 'factory_run') return boardRunPath(it.board_id, it.run_id);
  return null;
}
