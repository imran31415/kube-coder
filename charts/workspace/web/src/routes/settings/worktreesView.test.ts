import { describe, expect, it } from 'vitest';
import type { WorktreeList, WorktreeRow } from '../../api/worktrees';
import {
  HELD_WARN_BYTES,
  LEFTOVER_FOLD_AT,
  LOW_DISK_BYTES,
  countsLine,
  groupItems,
  summarize,
  toItems,
  warningsFor,
} from './worktreesView';

const GB = 1024 ** 3;

function row(i: number, over: Partial<WorktreeRow> = {}): WorktreeRow {
  return {
    repo: 'app', slug: `t-${i}`, path: `/w/${i}`, branch: `kc/t-${i}`, port: null, source_root: '',
    task_id: `t${i}`, owner_name: '', owner_status: 'completed', live: false, created_by: 'server',
    created_at: 1, stat: null, keep_reason: '', ...over,
  };
}

function list(rows: WorktreeRow[], over: Partial<WorktreeList> = {}): WorktreeList {
  return {
    worktrees: rows, count: rows.length, max: 10, root: '/w', available: true,
    sweep: { running: true, last_run_at: null, removed: 0, kept: 0, error: '' }, ...over,
  };
}

const ids = (data: WorktreeList) => warningsFor(data, summarize(toItems(data))).map((w) => w.id);

describe('worktreesView thresholds (#977)', () => {
  it('warns near the cap from 80% and at the cap from 100%', () => {
    expect(ids(list(Array.from({ length: 7 }, (_, i) => row(i, { live: true }))))).toEqual([]);
    expect(ids(list(Array.from({ length: 8 }, (_, i) => row(i, { live: true }))))).toEqual(['near-cap']);
    expect(ids(list(Array.from({ length: 10 }, (_, i) => row(i, { live: true }))))).toEqual(['cap']);
  });

  it('warns on low disk by share or by absolute bytes, whichever trips first', () => {
    const disk = (total: number, free: number) => list([], { disk: { total_bytes: total, free_bytes: free, used_bytes: total - free } });
    expect(ids(disk(100 * GB, 10 * GB))).toEqual([]);
    expect(ids(disk(100 * GB, 9.9 * GB))).toEqual(['disk']);
    expect(ids(disk(10 * GB, LOW_DISK_BYTES - 1))).toEqual(['disk']);
    expect(ids(disk(10 * GB, LOW_DISK_BYTES))).toEqual([]);
  });

  it('nudges about space held by finished, no-Build and leftover items from 1 GB', () => {
    const half = HELD_WARN_BYTES / 2;
    const under = list([row(1, { size_bytes: half }), row(2, { size_bytes: half - 1 })]);
    expect(ids(under)).toEqual([]);
    const at = list([row(1, { size_bytes: half }), row(2, { owner_status: '', size_bytes: half })]);
    expect(ids(at)).toEqual(['held']);
    // Running Builds' space is not "held".
    expect(ids(list([row(1, { live: true, size_bytes: 5 * GB })]))).toEqual([]);
  });

  it('says nothing when isolation is off', () => {
    expect(warningsFor(list([], { available: false, count: 99 }), summarize([]))).toEqual([]);
  });

  it('counts by state and puts actionable groups first', () => {
    const data = list([
      row(1, { live: true }),
      row(2, { task_id: '' }),
      row(3),
      row(4, { owner_status: '' }),
    ], { leftovers: [{ repo: 'app', slug: 'x', path: '/x', has_git: false, modified_at: 1, live: false }] });
    const items = toItems(data);
    expect(countsLine(summarize(items))).toBe('1 running · 1 finished · 1 no Build · 1 made by hand · 1 leftover');
    expect(groupItems(items).map((g) => [g.id, g.items.length])).toEqual([
      ['review', 2], ['leftover', 1], ['manual', 1], ['running', 1],
    ]);
    expect(groupItems(items).map((g) => g.collapsedByDefault)).toEqual([false, false, false, true]);
  });

  it('folds the leftovers group once it holds more than a handful', () => {
    const many = Array.from({ length: LEFTOVER_FOLD_AT + 1 }, (_, i) => ({
      repo: 'app', slug: `x${i}`, path: `/x${i}`, has_git: false, modified_at: 1, live: false,
    }));
    const groups = groupItems(toItems(list([row(1)], { leftovers: many })));
    expect(groups.find((g) => g.id === 'leftover')?.collapsedByDefault).toBe(true);
    expect(groups.find((g) => g.id === 'review')?.collapsedByDefault).toBe(false);
  });
});
