import { describe, expect, it, vi } from 'vitest';
import { mockLinkedWork } from '../mock/linkedWork';
import {
  FOLD_AFTER_SEC, createRequestGate, fingerprint, groupLinked, liveCount, rowTarget, sortLinked, statusLabel, summaryLine,
} from './linkedWork';

const NOW = Date.now() / 1000;

describe('Linked work on the phone (#1157)', () => {
  const demo = mockLinkedWork('th-1').items;

  it('the demo chat has a little of everything', () => {
    expect(new Set(demo.map((i) => i.kind))).toEqual(new Set(['build', 'factory_run', 'watcher']));
    expect(summaryLine(demo)).toBe('2 running · 1 waiting · 3 done');
    expect(liveCount(demo)).toBe(3);
    expect(mockLinkedWork('th-board-1').items).toHaveLength(1);
    expect(mockLinkedWork('th-cto-1').items).toEqual([]);
  });

  it('puts the waiting Build first and folds what ended over 24h ago', () => {
    expect(sortLinked(demo)[0].id).toBe('build:d4e5f6');
    const { recent, earlier } = groupLinked(demo, NOW);
    expect(earlier.map((i) => i.id)).toEqual(['build:j1k2l3']);
    expect(recent).toHaveLength(demo.length - 1);
    expect(earlier.every((i) => i.ended_at != null && NOW - i.ended_at > FOLD_AFTER_SEC)).toBe(true);
  });

  it('each row goes to the right screen', () => {
    const byId = Object.fromEntries(demo.map((i) => [i.id, i]));
    expect(rowTarget(byId['build:a1b2c3'])).toEqual({ kind: 'task', id: 'a1b2c3' });
    expect(rowTarget(byId['factory_run:run-demo-1'])).toEqual({ kind: 'board', boardId: 'acme-jira', itemId: '812' });
    expect(rowTarget(byId['watcher:w-demo-ci'])).toEqual({ kind: 'expand' });
    // A run with no items still lands somewhere: its board.
    const empty = { ...byId['factory_run:run-demo-1'], items: [] } as typeof byId[string];
    expect(rowTarget(empty)).toEqual({ kind: 'board', boardId: 'acme-jira', itemId: null });
  });

  it('demo answers are identical poll to poll, so demo mode sets no state (#833)', () => {
    vi.useFakeTimers();
    try {
      const first = fingerprint(mockLinkedWork('th-1').items);
      vi.setSystemTime(Date.now() + 9_000);
      expect(fingerprint(mockLinkedWork('th-1').items)).toBe(first);
      expect(fingerprint(mockLinkedWork('th-board-1').items)).toBe(fingerprint(mockLinkedWork('th-board-1').items));
    } finally {
      vi.useRealTimers();
    }
  });

  it('only the newest request may write: an older answer landing last is dropped', () => {
    const gate = createRequestGate();
    const poll = gate.begin();      // a poll tick goes out
    const turnEnd = gate.begin();   // the turn ends and reloads
    expect(gate.isCurrent(turnEnd)).toBe(true);
    expect(gate.isCurrent(poll)).toBe(false); // lands last: dropped
    expect(gate.isCurrent(gate.begin())).toBe(true);
  });

  it('labels rows in words', () => {
    const byId = Object.fromEntries(demo.map((i) => [i.id, i]));
    expect(statusLabel(byId['build:d4e5f6'])).toBe('needs you');
    expect(statusLabel(byId['watcher:w-demo-ci'])).toBe('fired');
    // A timeout is persisted as `delivered` once its notice went out.
    const late = { ...byId['watcher:w-demo-ci'], timed_out: true, failed: true } as typeof byId[string];
    expect(statusLabel(late)).toBe('timed out');
  });
});
