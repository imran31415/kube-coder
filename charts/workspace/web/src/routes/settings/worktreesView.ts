/**
 * Pure helpers behind the Worktrees summary card and page (#977): counts by
 * state, the warnings worth showing, and the filter/sort/grouping of the
 * list. Kept free of Preact so the thresholds are tested on their own.
 */
import type { WorktreeLeftover, WorktreeList, WorktreeRow } from '../../api/worktrees';
import { formatBytes, worktreeStateOf, type WorktreeState } from '../../util/worktree';

/** The dedicated Worktrees page the Settings card links to. */
export const WORKTREES_PAGE_PATH = '/settings/workspace/worktrees';

export const LEFTOVER_HINT =
  'These folders have no worktree record, usually because a removal was interrupted. They use ' +
  'disk space, and cleanup leaves them alone because nothing says what is in them.';

/** A list entry: a worktree with its derived state, or a leftover folder. */
export type WorktreeItem =
  | { kind: 'worktree'; key: string; state: WorktreeState; row: WorktreeRow }
  | { kind: 'leftover'; key: string; state: 'leftover'; item: WorktreeLeftover };

export type ItemState = WorktreeItem['state'];

export type WorktreeFilter = 'all' | ItemState;
export type WorktreeSort = 'size' | 'idle' | 'name';

/** The filter chips, in toolbar order. */
export const FILTERS: { id: WorktreeFilter; label: string }[] = [
  { id: 'all', label: 'All' },
  { id: 'live', label: 'Running' },
  { id: 'idle', label: 'Idle' },
  { id: 'finished', label: 'Finished' },
  { id: 'orphaned', label: 'No Build' },
  { id: 'manual', label: 'Made by hand' },
  { id: 'leftover', label: 'Leftovers' },
];

export const SORTS: { id: WorktreeSort; label: string }[] = [
  { id: 'size', label: 'Size' },
  { id: 'idle', label: 'Idle time' },
  { id: 'name', label: 'Name' },
];

/** The words the counts line uses for each state. */
const COUNT_LABEL: Record<ItemState, [string, string]> = {
  live: ['running', 'running'],
  idle: ['idle', 'idle'],
  finished: ['finished', 'finished'],
  orphaned: ['no Build', 'no Build'],
  manual: ['made by hand', 'made by hand'],
  leftover: ['leftover', 'leftovers'],
};

/** Order of the counts line: what can be acted on reads last, like a total. */
const COUNT_ORDER: ItemState[] = ['live', 'idle', 'finished', 'orphaned', 'manual', 'leftover'];

export interface WorktreeSummary {
  counts: Record<ItemState, number>;
  /** Finished + no-Build worktrees and leftover folders nobody is working in. */
  heldCount: number;
  heldBytes: number;
  /** Leftover folders nobody is working in — cleanup never takes these. */
  idleLeftovers: number;
}

export function toItems(data: WorktreeList | null): WorktreeItem[] {
  if (!data) return [];
  const rows: WorktreeItem[] = data.worktrees.map((row) => ({
    kind: 'worktree', key: `${row.repo}/${row.slug}`, state: worktreeStateOf(row), row,
  }));
  const left: WorktreeItem[] = (data.leftovers ?? []).map((item) => ({
    kind: 'leftover', key: `${item.repo}/${item.slug}`, state: 'leftover', item,
  }));
  return rows.concat(left);
}

export function itemSize(it: WorktreeItem): number {
  const sz = it.kind === 'worktree' ? it.row.size_bytes : it.item.size_bytes;
  return typeof sz === 'number' && sz > 0 ? sz : 0;
}

export function itemName(it: WorktreeItem): string {
  return it.kind === 'worktree' ? it.row.branch || it.row.slug : it.item.slug;
}

export function itemPath(it: WorktreeItem): string {
  return it.kind === 'worktree' ? it.row.path : it.item.path;
}

/** Seconds since it was last used, or null when the server does not say. */
export function itemIdle(it: WorktreeItem, now = Date.now() / 1000): number | null {
  if (it.kind === 'leftover') return it.item.modified_at ? Math.max(0, now - it.item.modified_at) : null;
  const s = it.row.idle_seconds;
  return typeof s === 'number' ? s : null;
}

/** Whether a live task is in it, so nothing here may remove it. */
export function itemLive(it: WorktreeItem): boolean {
  return it.kind === 'worktree' ? it.row.live : it.item.live;
}

export function summarize(items: WorktreeItem[]): WorktreeSummary {
  const counts: Record<ItemState, number> = { live: 0, idle: 0, finished: 0, orphaned: 0, manual: 0, leftover: 0 };
  let heldCount = 0;
  let heldBytes = 0;
  let idleLeftovers = 0;
  for (const it of items) {
    counts[it.state] += 1;
    const held = it.state === 'finished' || it.state === 'orphaned' || (it.state === 'leftover' && !itemLive(it));
    if (held) {
      heldCount += 1;
      heldBytes += itemSize(it);
    }
    if (it.state === 'leftover' && !itemLive(it)) idleLeftovers += 1;
  }
  return { counts, heldCount, heldBytes, idleLeftovers };
}

/** "2 running · 3 idle · 5 finished · 2 leftovers" — zero counts left out. */
export function countsLine(s: WorktreeSummary): string {
  return COUNT_ORDER.filter((k) => s.counts[k] > 0)
    .map((k) => `${s.counts[k]} ${COUNT_LABEL[k][s.counts[k] === 1 ? 0 : 1]}`)
    .join(' · ');
}

// ── Warning thresholds ────────────────────────────────────────────────────
/** Share of KC_MAX_WORKTREES at which the card starts warning. */
export const NEAR_CAP_RATIO = 0.8;
/** Free disk below this share of the volume is "low". */
export const LOW_DISK_RATIO = 0.1;
/** …or below this many bytes, whichever trips first. */
export const LOW_DISK_BYTES = 2 * 1024 ** 3;
/** Finished/no-Build/leftover space worth a nudge. */
export const HELD_WARN_BYTES = 1024 ** 3;

export interface WorktreeWarning {
  id: 'cap' | 'near-cap' | 'disk' | 'held' | 'leftovers';
  tone: 'danger' | 'warn';
  text: string;
}

/**
 * What needs the user's attention, most urgent first. Empty when all is well
 * — the card shows nothing alarming unless there is something to do.
 */
export function warningsFor(data: WorktreeList | null, s: WorktreeSummary): WorktreeWarning[] {
  if (!data || !data.available) return [];
  const out: WorktreeWarning[] = [];
  if (data.max > 0 && data.count >= data.max) {
    out.push({
      id: 'cap', tone: 'danger',
      text: `At the worktree limit (${data.count} / ${data.max}) — new isolated Builds are refused until one is removed.`,
    });
  } else if (data.max > 0 && data.count >= Math.ceil(data.max * NEAR_CAP_RATIO)) {
    out.push({
      id: 'near-cap', tone: 'warn',
      text: `Near the worktree limit (${data.count} / ${data.max}).`,
    });
  }
  const disk = data.disk;
  if (disk && disk.total_bytes > 0 && disk.free_bytes >= 0) {
    const ratio = disk.free_bytes / disk.total_bytes;
    if (ratio < LOW_DISK_RATIO || disk.free_bytes < LOW_DISK_BYTES) {
      out.push({
        id: 'disk', tone: 'warn',
        text: `Low disk space: ${formatBytes(disk.free_bytes)} free (${Math.round(ratio * 100)}%).`,
      });
    }
  }
  if (s.heldBytes >= HELD_WARN_BYTES) {
    out.push({
      id: 'held', tone: 'warn',
      text: `~${formatBytes(s.heldBytes)} sits in ${s.heldCount} worktree${s.heldCount === 1 ? '' : 's'} nobody is using.`,
    });
  } else if (s.idleLeftovers > 0) {
    out.push({
      id: 'leftovers', tone: 'warn',
      text: `${s.idleLeftovers} leftover folder${s.idleLeftovers === 1 ? '' : 's'} that automatic cleanup will not remove.`,
    });
  }
  return out;
}

// ── Filter, sort, group ───────────────────────────────────────────────────
export function filterItems(items: WorktreeItem[], f: WorktreeFilter): WorktreeItem[] {
  return f === 'all' ? items : items.filter((it) => it.state === f);
}

export function sortItems(items: WorktreeItem[], sort: WorktreeSort, now = Date.now() / 1000): WorktreeItem[] {
  const byName = (a: WorktreeItem, b: WorktreeItem) => itemName(a).localeCompare(itemName(b));
  const out = items.slice();
  if (sort === 'name') return out.sort(byName);
  if (sort === 'idle') {
    return out.sort((a, b) => {
      const ia = itemIdle(a, now);
      const ib = itemIdle(b, now);
      if (ia === null && ib === null) return byName(a, b);
      if (ia === null) return 1;
      if (ib === null) return -1;
      return ib - ia || byName(a, b);
    });
  }
  return out.sort((a, b) => itemSize(b) - itemSize(a) || byName(a, b));
}

export interface WorktreeGroup {
  id: 'review' | 'leftover' | 'manual' | 'running';
  title: string;
  hint?: string;
  /** Running Builds start collapsed — there is nothing to do with them here. */
  collapsedByDefault: boolean;
  items: WorktreeItem[];
}

/** More leftover folders than this and their group starts folded. */
export const LEFTOVER_FOLD_AT = 10;

const GROUPS: Omit<WorktreeGroup, 'items'>[] = [
  { id: 'review', title: 'Finished and no Build', collapsedByDefault: false },
  {
    id: 'leftover', title: 'Leftover folders', collapsedByDefault: false,
    hint: LEFTOVER_HINT,
  },
  { id: 'manual', title: 'Made by hand', collapsedByDefault: false },
  { id: 'running', title: 'Running and idle Builds', collapsedByDefault: true },
];

function groupOf(state: ItemState): WorktreeGroup['id'] {
  switch (state) {
    case 'finished':
    case 'orphaned':
      return 'review';
    case 'leftover':
      return 'leftover';
    case 'manual':
      return 'manual';
    default:
      return 'running';
  }
}

/**
 * The "All" view: what the user can act on first (finished and no-Build
 * worktrees, then leftovers, then hand-made ones), running Builds last.
 * Empty groups are dropped.
 */
export function groupItems(items: WorktreeItem[]): WorktreeGroup[] {
  return GROUPS.map((g) => {
    const mine = items.filter((it) => groupOf(it.state) === g.id);
    // A pile of leftovers would bury everything below it; fold it.
    const folded = g.collapsedByDefault || (g.id === 'leftover' && mine.length > LEFTOVER_FOLD_AT);
    return { ...g, collapsedByDefault: folded, items: mine };
  }).filter((g) => g.items.length > 0);
}
