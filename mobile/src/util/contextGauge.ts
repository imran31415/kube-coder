import type { ContextGauge } from '../api/types';

/**
 * Presentation for the context-window + prompt-cache gauge (#946). The server
 * decides every number, level and cause (context_gauge.py); this only turns it
 * into strings and a colour key, so the RN chip stays a thin renderer and the
 * formatting is unit-testable without a React Native runtime.
 */

/** 1234 → "1.2k", 1_234_567 → "1.23M" — same as the web gauge. */
export function fmtTokens(n: number | null | undefined): string {
  const v = typeof n === 'number' && Number.isFinite(n) ? n : 0;
  if (v >= 1_000_000) return `${(v / 1_000_000).toFixed(v >= 10_000_000 ? 1 : 2).replace(/\.0+$/, '')}M`;
  if (v >= 1000) return `${(v / 1000).toFixed(v >= 100_000 ? 0 : 1).replace(/\.0$/, '')}k`;
  return String(Math.round(v));
}

/** "42%" — whole numbers above 10, one decimal below (so 0.4% isn't "0%"). */
export function fmtPct(p: number | null | undefined): string {
  if (typeof p !== 'number' || !Number.isFinite(p)) return '';
  return `${p >= 10 || p === 0 ? Math.round(p) : p.toFixed(1)}%`;
}

export type GaugeTone = 'ok' | 'high' | 'critical' | 'unknown';

export interface GaugeView {
  /** "42%" for a known window, the token count ("31.5k") for an unknown model. */
  contextLabel: string;
  /** Bar fill 0–100, or null when the window is unknown (no bar is drawn). */
  barPct: number | null;
  tone: GaugeTone;
  /** "98%", "cold", or '' when the turn had no input to measure. */
  cacheLabel: string;
  cold: boolean;
  /** One-line summary — the accessibility label. */
  summary: string;
  /** Detail sheet title, e.g. "Last turn · claude-opus-5-5". */
  title: string;
  /** Detail sheet rows: [label, value]. */
  rows: Array<[string, string]>;
  /** Warnings shown under the rows (compaction, cold cache + cause). */
  notes: string[];
}

export function gaugeView(g: ContextGauge): GaugeView {
  const { context, cache, split } = g;
  const known = context.pct !== null && context.window !== null;
  const unit = g.unit === 'call' ? 'call' : 'turn';
  const contextValue = known
    ? `${fmtTokens(context.tokens)} / ${fmtTokens(context.window)} · ${fmtPct(context.pct)}`
    : `${fmtTokens(context.tokens)} · window unknown`;
  const rows: Array<[string, string]> = [
    ['Context', contextValue],
    ['Fresh input', fmtTokens(split.input)],
    ['Cache read', fmtTokens(split.cache_read)],
    ['Cache write', fmtTokens(split.cache_write)],
    ['Output', fmtTokens(split.output)],
  ];
  if (cache.pct !== null) {
    rows.push(['Cache share',
      `${fmtPct(cache.pct)}${cache.prev_pct !== null ? ` (prev ${fmtPct(cache.prev_pct)})` : ''}`]);
  }
  const notes: string[] = [];
  if (context.warning) notes.push(context.warning);
  if (cache.cold) notes.push(`Cache cold${cache.cause_text ? ` — ${cache.cause_text}` : ''}`);
  const summary = [
    known
      ? `Context ${fmtPct(context.pct)} of ${fmtTokens(context.window)}`
      : `Context ${fmtTokens(context.tokens)} tokens, window unknown`,
    cache.pct !== null ? `cache ${cache.cold ? 'cold' : fmtPct(cache.pct)}` : '',
    context.warning,
  ].filter(Boolean).join(', ');
  return {
    contextLabel: known ? fmtPct(context.pct) : fmtTokens(context.tokens),
    barPct: known ? Math.min(100, Math.max(0, context.pct ?? 0)) : null,
    tone: known ? (context.level || 'ok') as GaugeTone : 'unknown',
    cacheLabel: cache.pct === null ? '' : cache.cold ? 'cold' : fmtPct(cache.pct),
    cold: cache.cold,
    summary,
    title: `Last ${unit}${g.model ? ` · ${g.model}` : ''}`,
    rows,
    notes,
  };
}

/** Change detector for polling: equal keys ⇒ nothing to re-render (#833 —
 *  never set state on a poll that brought nothing new). */
export function gaugeKey(g: ContextGauge | null | undefined): string {
  if (!g) return '';
  return `${g.at ?? ''}|${g.model}|${g.context.tokens}|${g.cache.pct ?? ''}|${g.cache.cold}|${g.split.output}`;
}
