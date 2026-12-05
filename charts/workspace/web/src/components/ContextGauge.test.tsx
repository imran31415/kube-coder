import { describe, it, expect } from 'vitest';
import { render, fireEvent } from '@testing-library/preact';
import { ContextGauge } from './ContextGauge';
import { fmtPct, fmtTokens, type ContextGauge as Gauge } from '../api/contextGauge';

function gauge(over: Partial<Gauge> = {}): Gauge {
  return {
    model: 'claude-opus-5-5',
    unit: 'turn',
    at: 1,
    context: { tokens: 420_000, window: 1_000_000, pct: 42, level: 'ok', warning: '' },
    cache: { pct: 98.4, prev_pct: 99.1, cold: false, cause: '', cause_text: '' },
    split: { input: 12, cache_read: 413_000, cache_write: 6_988, output: 900 },
    ...over,
  };
}

describe('ContextGauge (#946)', () => {
  it('renders nothing without a gauge', () => {
    const { container } = render(<ContextGauge gauge={null} />);
    expect(container.innerHTML).toBe('');
  });

  it('shows the context bar + % and the cache share', () => {
    const { getByTestId, getByRole } = render(<ContextGauge gauge={gauge()} />);
    const btn = getByTestId('context-gauge');
    expect(btn.textContent).toContain('42%');
    expect(btn.textContent).toContain('98%');
    expect(getByRole('meter').getAttribute('aria-valuenow')).toBe('42');
    expect(btn.getAttribute('title')).toContain('Context 420k / 1M (42%)');
  });

  it('an unknown model shows tokens and no percentage or bar', () => {
    const { getByTestId, queryByRole } = render(
      <ContextGauge gauge={gauge({
        model: 'mystery-model',
        context: { tokens: 31_500, window: null, pct: null, level: '', warning: '' },
      })} />,
    );
    const btn = getByTestId('context-gauge');
    expect(btn.textContent).toContain('31.5k');
    expect(btn.textContent).not.toMatch(/ctx\s*\d+%/);
    expect(queryByRole('meter')).toBeNull();
    expect(btn.getAttribute('title')).toContain('unknown window for mystery-model');
  });

  it('warns near compaction', () => {
    const { container, getByTestId } = render(
      <ContextGauge gauge={gauge({
        context: { tokens: 930_000, window: 1_000_000, pct: 93, level: 'critical', warning: 'Near auto-compaction' },
      })} />,
    );
    expect(container.querySelector('.ctx-gauge--critical')).not.toBeNull();
    expect(getByTestId('context-gauge').getAttribute('title')).toContain('Near auto-compaction');
  });

  it('flags a cold cache with its cause, and tap reveals the token split', () => {
    const { getByTestId, getByRole, queryByRole } = render(
      <ContextGauge gauge={gauge({
        cache: { pct: 3, prev_pct: 97, cold: true, cause: 'model_switch',
          cause_text: 'Model switched (a → b) — caches are per model' },
      })} />,
    );
    const btn = getByTestId('context-gauge');
    expect(btn.textContent).toContain('cold');
    expect(queryByRole('dialog')).toBeNull();
    fireEvent.click(btn);
    const pop = getByRole('dialog');
    expect(pop.textContent).toContain('Cache read');
    expect(pop.textContent).toContain('413k');
    expect(pop.textContent).toContain('Model switched (a → b)');
    expect(pop.textContent).toContain('prev 97%');
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(queryByRole('dialog')).toBeNull();
  });

  it('compact keeps the context % and shows the cache only when cold', () => {
    const warm = render(<ContextGauge gauge={gauge()} compact />);
    const w = warm.getByTestId('context-gauge');
    expect(w.textContent).toContain('42%');
    expect(w.textContent).not.toContain('98%');
    expect(w.getAttribute('title')).toContain('Cache 98%');
    warm.unmount();
    const cold = render(<ContextGauge gauge={gauge({
      cache: { pct: 3, prev_pct: 97, cold: true, cause: '', cause_text: '' } })} compact />);
    expect(cold.getByTestId('context-gauge').textContent).toContain('cold');
  });

  it('formats tokens and percentages', () => {
    expect(fmtTokens(950)).toBe('950');
    expect(fmtTokens(1234)).toBe('1.2k');
    expect(fmtTokens(200_000)).toBe('200k');
    expect(fmtTokens(1_000_000)).toBe('1M');
    expect(fmtTokens(1_234_567)).toBe('1.23M');
    expect(fmtPct(0.4)).toBe('0.4%');
    expect(fmtPct(42.6)).toBe('43%');
    expect(fmtPct(null)).toBe('');
  });
});
