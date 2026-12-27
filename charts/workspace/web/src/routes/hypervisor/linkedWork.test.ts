import { describe, expect, it } from 'vitest';
import type { LinkedItem } from '../../api/hypervisor';
import {
  FOLD_AFTER_SEC, counts, fingerprint, groupLinked, liveCount, rowPath,
  sortLinked, statusLabel, summaryLine, timeHint,
} from './linkedWork';

const NOW = 2_000_000_000;

function build(id: string, over: Partial<Extract<LinkedItem, { kind: 'build' }>> = {}): LinkedItem {
  return {
    kind: 'build', id: `build:${id}`, task_id: id, title: id, status: 'running',
    phase: 'running', failed: false, created_at: NOW - 60, ended_at: null,
    assistant: 'claude', model: '', branch: '', worktree: '', waiting_reason: '',
    watched: false, pr: null, linked_by: 'origin', ...over,
  };
}

function watcher(id: string, over: Partial<Extract<LinkedItem, { kind: 'watcher' }>> = {}): LinkedItem {
  return {
    kind: 'watcher', id: `watcher:${id}`, watcher_id: id, watcher_kind: 'command',
    title: 'test -f x', target: 'test -f x', note: '', state: 'armed',
    phase: 'running', failed: false, outcome: '', created_at: NOW - 30,
    ended_at: null, expires_at: NOW + 3000, fired_at: null, delivered_turn: false, timed_out: false,
    ...over,
  };
}

const run: LinkedItem = {
  kind: 'factory_run', id: 'factory_run:run-1-a', run_id: 'run-1-a', board_id: 'jira x',
  board_name: 'Jira', title: '3 items', status: 'running', phase: 'running',
  failed: false, counts: { working: 3 }, items: [], pr: null, created_at: NOW - 10,
  ended_at: null, watched: false, linked_by: 'origin',
};

describe('summary', () => {
  it('reads "2 running · 1 waiting · 3 done" and leaves out zeros', () => {
    const items = [
      build('a'), build('b'),
      build('w', { status: 'waiting-for-input', phase: 'waiting' }),
      build('d1', { status: 'completed', phase: 'done', ended_at: NOW - 5 }),
      build('d2', { status: 'error', phase: 'done', failed: true, ended_at: NOW - 5 }),
      watcher('x', { state: 'cancelled', phase: 'done', ended_at: NOW - 9 }),
    ];
    expect(summaryLine(items)).toBe('2 running · 1 waiting · 3 done');
    expect(counts(items)).toEqual({ running: 2, waiting: 1, done: 3 });
    expect(liveCount(items)).toBe(3);
    expect(summaryLine([build('d', { phase: 'done' })])).toBe('1 done');
    expect(summaryLine([])).toBe('');
  });
});

describe('sorting', () => {
  it('puts a waiting Build first, then newest first', () => {
    const old = build('old-wait', { status: 'waiting-for-input', phase: 'waiting', created_at: NOW - 9999 });
    const newest = build('newest', { created_at: NOW - 1 });
    const mid = watcher('mid', { created_at: NOW - 100 });
    expect(sortLinked([mid, newest, old]).map((i) => i.id))
      .toEqual(['build:old-wait', 'build:newest', 'watcher:mid']);
  });

  it('does not promote a waiting Factory run over a waiting Build', () => {
    const r = { ...run, phase: 'waiting' as const, created_at: NOW };
    const b = build('w', { phase: 'waiting', created_at: NOW - 500 });
    expect(sortLinked([r, b]).map((i) => i.id)).toEqual(['build:w', 'factory_run:run-1-a']);
  });
});

describe('the 24h fold', () => {
  it('folds what ended over 24h ago and keeps everything', () => {
    const fresh = build('fresh', { phase: 'done', ended_at: NOW - 3600 });
    const stale = build('stale', { phase: 'done', ended_at: NOW - FOLD_AFTER_SEC - 1, created_at: NOW - 2 * FOLD_AFTER_SEC });
    const liveOld = build('live-old', { created_at: NOW - 3 * FOLD_AFTER_SEC });
    const g = groupLinked([stale, fresh, liveOld], NOW);
    expect(g.recent.map((i) => i.id)).toEqual(['build:fresh', 'build:live-old']);
    expect(g.earlier.map((i) => i.id)).toEqual(['build:stale']);
  });

  it('a parked Build reads "parked" and folds by when it was parked', () => {
    const parked = build('parked', { status: 'parked', phase: 'done', ended_at: NOW - 2 * FOLD_AFTER_SEC });
    expect(statusLabel(parked)).toBe('parked');
    expect(groupLinked([parked], NOW).earlier.map((i) => i.id)).toEqual(['build:parked']);
  });

  it('an empty list groups to nothing', () => {
    expect(groupLinked([], NOW)).toEqual({ recent: [], earlier: [] });
  });
});

describe('row text and targets', () => {
  it('labels and times rows', () => {
    expect(statusLabel(build('w', { status: 'waiting-for-input', phase: 'waiting' }))).toBe('needs you');
    expect(statusLabel(watcher('t', { state: 'timeout' }))).toBe('timed out');
    expect(statusLabel(watcher('a'))).toBe('watching');
    // A timeout is persisted as `delivered` once its notice went out.
    expect(statusLabel(watcher('late', { state: 'delivered', timed_out: true, failed: true }))).toBe('timed out');
    expect(statusLabel(watcher('ok', { state: 'delivered', timed_out: false }))).toBe('fired');
    expect(statusLabel({ ...run, status: 'interrupted' })).toBe('needs attention');
    expect(timeHint(build('a', { created_at: NOW - 720 }), NOW)).toBe('12m');
    expect(timeHint(build('d', { phase: 'done', ended_at: NOW - 3 * 3600 }), NOW)).toBe('3h ago');
    expect(timeHint(build('d', { phase: 'done', ended_at: NOW - 2 }), NOW)).toBe('just now');
  });

  it('opens a Build, a Factory run, and nothing for a watcher', () => {
    expect(rowPath(build('17-ab'))).toBe('/tasks/17-ab');
    expect(rowPath(run)).toBe('/board/jira%20x/runs/run-1-a');
    expect(rowPath(watcher('w'))).toBeNull();
  });

  it('fingerprints equal answers equally', () => {
    expect(fingerprint([build('a')])).toBe(fingerprint([build('a')]));
    expect(fingerprint([build('a')])).not.toBe(fingerprint([build('a', { status: 'completed' })]));
  });
});
