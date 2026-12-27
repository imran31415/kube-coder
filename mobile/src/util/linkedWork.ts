import type { LinkedBuild, LinkedItem, LinkedPhase } from '../api/types';

/**
 * Pure helpers behind the chat's Linked work sheet (#1157), the phone's twin
 * of the web's routes/hypervisor/linkedWork.ts: the summary, the order rows
 * show in, and the 24-hour fold.
 */

/** Items that ended longer ago than this fold under "Show N earlier". */
export const FOLD_AFTER_SEC = 24 * 3600;
export const POLL_LIVE_MS = 8_000;
export const POLL_IDLE_MS = 20_000;

export function counts(items: LinkedItem[]): Record<LinkedPhase, number> {
  const out: Record<LinkedPhase, number> = { waiting: 0, running: 0, done: 0 };
  for (const it of items) out[it.phase] = (out[it.phase] ?? 0) + 1;
  return out;
}

/** "2 running · 1 waiting · 3 done", leaving out the zeros. */
export function summaryLine(items: LinkedItem[]): string {
  const c = counts(items);
  return [
    c.running ? `${c.running} running` : '',
    c.waiting ? `${c.waiting} waiting` : '',
    c.done ? `${c.done} done` : '',
  ].filter(Boolean).join(' · ');
}

/** The header badge: everything still in flight. */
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
    .sort((a, b) =>
      Number(needsYou(b.it)) - Number(needsYou(a.it))
      || (b.it.created_at ?? 0) - (a.it.created_at ?? 0)
      || a.i - b.i)
    .map((x) => x.it);
}

/** Sort, then split off what ended more than 24h ago. Nothing is dropped. */
export function groupLinked(items: LinkedItem[], nowSec: number): { recent: LinkedItem[]; earlier: LinkedItem[] } {
  const recent: LinkedItem[] = [];
  const earlier: LinkedItem[] = [];
  for (const it of sortLinked(items)) {
    const old = it.ended_at != null && nowSec - it.ended_at > FOLD_AFTER_SEC;
    (old && !needsYou(it) ? earlier : recent).push(it);
  }
  return { recent, earlier };
}

export function statusLabel(it: LinkedItem): string {
  if (it.kind === 'build') return it.status === 'waiting-for-input' ? 'needs you' : it.status;
  if (it.kind === 'factory_run') return it.status === 'interrupted' ? 'needs attention' : it.status;
  if (it.timed_out) return 'timed out';
  const map: Record<string, string> = {
    armed: 'watching', fired: 'fired', delivered: 'fired', timeout: 'timed out', cancelled: 'cancelled',
  };
  return map[it.state] ?? it.state;
}

export const KIND_LABEL: Record<LinkedItem['kind'], string> = {
  build: 'Build',
  factory_run: 'Factory run',
  watcher: 'Watcher',
};

/** Equal answers fingerprint equally, so a no-change poll sets no state (#833). */
export function fingerprint(items: LinkedItem[]): string {
  return JSON.stringify(items);
}

/** Where tapping a row goes. A watcher has no screen: it expands in place. */
export type LinkedTarget =
  | { kind: 'task'; id: string }
  /** `itemId` null: a run with no items opens its board. */
  | { kind: 'board'; boardId: string; itemId: string | null }
  | { kind: 'expand' };

export function rowTarget(it: LinkedItem): LinkedTarget {
  if (it.kind === 'build') return { kind: 'task', id: it.task_id };
  if (it.kind === 'factory_run') {
    return { kind: 'board', boardId: it.board_id, itemId: it.items.find((i) => i.id)?.id ?? null };
  }
  return { kind: 'expand' };
}

/** Orders overlapping requests: `begin()` numbers each one, and only the
 *  newest may write. A poll tick and the turn-end reload can overlap, and the
 *  older answer must not land on top of the newer one. */
export function createRequestGate(): { begin: () => number; isCurrent: (n: number) => boolean } {
  let latest = 0;
  return { begin: () => ++latest, isCurrent: (n) => n === latest };
}

/** The open chat's Linked work Builds by task id (#1159): what a Build chip in
 *  the transcript reads its title and status from, so it makes no request. */
export function indexLinkedBuilds(items: LinkedItem[]): ReadonlyMap<string, LinkedBuild> {
  const out = new Map<string, LinkedBuild>();
  for (const it of items) if (it.kind === 'build' && it.task_id) out.set(it.task_id, it);
  return out;
}

export interface BuildChipView {
  /** The Build's short title, or its id when the list does not have it. */
  title: string;
  /** Dot colour: a Linked work phase, `failed`, or `unknown` (neutral). */
  tone: LinkedPhase | 'failed' | 'unknown';
  /** The Linked work row's status label; '' when not in the list. */
  status: string;
  /** Waiting for input: highlighted, as its Linked work row is. */
  needs: boolean;
  /** In the open chat's Linked work list. */
  linked: boolean;
}

/** What a Build chip shows. A Build the list does not have (deleted, or
 *  started by another chat) shows its id with a neutral dot, and still opens. */
export function buildChipView(taskId: string, it: LinkedBuild | undefined): BuildChipView {
  if (!it) return { title: taskId, tone: 'unknown', status: '', needs: false, linked: false };
  return {
    title: it.title || taskId,
    tone: it.failed ? 'failed' : it.phase,
    status: statusLabel(it),
    needs: needsYou(it),
    linked: true,
  };
}
