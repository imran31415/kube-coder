import { describe, expect, it } from 'vitest';
import type { ContextGauge } from '../api/types';
import { fmtPct, fmtTokens, gaugeKey, gaugeView } from './contextGauge';

function gauge(over: Partial<ContextGauge> = {}): ContextGauge {
  return {
    model: 'claude-opus-5-5',
    unit: 'turn',
    at: 100,
    context: { tokens: 420_000, window: 1_000_000, pct: 42, level: 'ok', warning: '' },
    cache: { pct: 98.4, prev_pct: 99.1, cold: false, cause: '', cause_text: '' },
    split: { input: 12, cache_read: 413_000, cache_write: 6_988, output: 900 },
    ...over,
  };
}

describe('context gauge view (#946)', () => {
  it('known model: percentage, bar and cache share', () => {
    const v = gaugeView(gauge());
    expect(v.contextLabel).toBe('42%');
    expect(v.barPct).toBe(42);
    expect(v.tone).toBe('ok');
    expect(v.cacheLabel).toBe('98%');
    expect(v.cold).toBe(false);
    expect(v.title).toBe('Last turn · claude-opus-5-5');
    expect(v.rows).toContainEqual(['Context', '420k / 1M · 42%']);
    expect(v.rows).toContainEqual(['Cache read', '413k']);
    expect(v.rows).toContainEqual(['Cache share', '98% (prev 99%)']);
    expect(v.notes).toEqual([]);
    expect(v.summary).toBe('Context 42% of 1M, cache 98%');
  });

  it('unknown model: tokens, no percentage, no bar', () => {
    const v = gaugeView(gauge({
      model: 'mystery',
      context: { tokens: 31_500, window: null, pct: null, level: '', warning: '' },
    }));
    expect(v.contextLabel).toBe('31.5k');
    expect(v.barPct).toBeNull();
    expect(v.tone).toBe('unknown');
    expect(v.rows[0]).toEqual(['Context', '31.5k · window unknown']);
    expect(v.summary).not.toMatch(/Context \d+%/);
  });

  it('near compaction + cold cache with its cause', () => {
    const v = gaugeView(gauge({
      unit: 'call',
      context: { tokens: 930_000, window: 1_000_000, pct: 93, level: 'critical', warning: 'Near auto-compaction' },
      cache: { pct: 2, prev_pct: 97, cold: true, cause: 'idle',
        cause_text: 'Idle 45 min since the previous call — the prompt cache likely expired' },
    }));
    expect(v.tone).toBe('critical');
    expect(v.cacheLabel).toBe('cold');
    expect(v.title.startsWith('Last call')).toBe(true);
    expect(v.notes).toEqual([
      'Near auto-compaction',
      'Cache cold — Idle 45 min since the previous call — the prompt cache likely expired',
    ]);
  });

  it('no input to measure: no cache label', () => {
    const v = gaugeView(gauge({ cache: { pct: null, prev_pct: null, cold: false, cause: '', cause_text: '' } }));
    expect(v.cacheLabel).toBe('');
    expect(v.rows.find(([k]) => k === 'Cache share')).toBeUndefined();
  });

  it('change key moves only when the turn does', () => {
    expect(gaugeKey(null)).toBe('');
    expect(gaugeKey(gauge())).toBe(gaugeKey(gauge()));
    expect(gaugeKey(gauge({ at: 101 }))).not.toBe(gaugeKey(gauge()));
  });

  it('formats like the web gauge', () => {
    expect(fmtTokens(1234)).toBe('1.2k');
    expect(fmtTokens(1_000_000)).toBe('1M');
    expect(fmtTokens(undefined)).toBe('0');
    expect(fmtPct(0.4)).toBe('0.4%');
    expect(fmtPct(null)).toBe('');
  });
});
