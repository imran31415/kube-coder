/**
 * Context-window + prompt-cache gauge (#946). The server derives every number
 * here (charts/workspace/context_gauge.py) so the web dashboard and the mobile
 * app show the same thing; the SPA only formats it. Carried on a Hypervisor
 * thread summary (`thread.context_gauge`) and on a Build's usage ledger
 * (`usage.context_gauge`), null until a measured turn/call exists.
 */
export interface ContextGauge {
  model: string;
  /** What one record is: a Hypervisor `turn`, or a Build's API `call`. */
  unit: 'turn' | 'call';
  at: number | null;
  context: {
    /** Input tokens of the latest API call (fresh + cache read + cache write). */
    tokens: number;
    /** The model's context window, or null when the model is unknown. */
    window: number | null;
    /** tokens / window as a percentage, or null when the window is unknown. */
    pct: number | null;
    level: '' | 'ok' | 'high' | 'critical';
    warning: string;
  };
  cache: {
    /** cache_read / (input + cache_read + cache_write) for the latest record. */
    pct: number | null;
    prev_pct: number | null;
    cold: boolean;
    cause: '' | 'first_turn' | 'model_switch' | 'system_prompt_note' | 'idle';
    cause_text: string;
  };
  split: { input: number; cache_read: number; cache_write: number; output: number };
}

/** 1234 → "1.2k", 1_234_567 → "1.23M". */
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
