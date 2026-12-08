import { describe, expect, it } from 'vitest';
import { failureHeadline, reviewReason } from './memoryReview';
import { mockMemory, mockProjectBrief } from '../mock/mockData';
import type { MemoryRecord } from '../api/types';

const mem = (over: Partial<MemoryRecord> = {}): MemoryRecord => ({
  namespace: 'project.kc', key: 'k', value: 'v', ...over,
});

describe('reviewReason (#956)', () => {
  it('is null for a memory that needs no look', () => {
    expect(reviewReason(mem())).toBeNull();
    expect(reviewReason(mem({ review_verdict: null, stale_refs: [] }))).toBeNull();
  });

  it('says what the agent reported, with its note when there is one', () => {
    expect(reviewReason(mem({ review_verdict: 'wrong', review_note: 'we use helm now' })))
      .toBe('Marked wrong: we use helm now');
    expect(reviewReason(mem({ review_verdict: 'stale', review_note: '' }))).toBe('Marked stale');
  });

  it('names missing files, after any report', () => {
    expect(reviewReason(mem({ stale_refs: ['/home/dev/a', 'src/b.py'] })))
      .toBe('Names files that no longer exist: /home/dev/a, src/b.py');
    expect(reviewReason(mem({ review_verdict: 'stale', stale_refs: ['/home/dev/a'] })))
      .toBe('Marked stale. Names files that no longer exist: /home/dev/a');
  });
});

describe('failureHeadline (#956)', () => {
  it('uses the Symptom line, else the first line', () => {
    expect(failureHeadline('Symptom: push 401\nCause: token\nFix: relogin')).toBe('push 401');
    expect(failureHeadline('\n  CI hangs\nmore')).toBe('CI hangs');
    expect(failureHeadline('')).toBe('');
  });
});

describe('demo mode shows both (#956)', () => {
  it('has a flagged memory and a known failure in the brief', () => {
    expect(mockMemory.some((m) => reviewReason(m) !== null)).toBe(true);
    const brief = mockProjectBrief('kube-coder');
    expect(brief.failures?.map((f) => failureHeadline(f.value)))
      .toEqual(['git push fails with 401']);
    expect(brief.counts.failures).toBe(1);
  });
});
