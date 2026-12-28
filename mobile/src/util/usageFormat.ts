/*
 * The Usage screen's words and numbers (#1164). The same rules as the web
 * page's charts/workspace/web/src/routes/usage/format.ts, so the phone and the
 * browser say the same thing about the same account; change both together.
 */
import type { OwnSpend, UsageProvider, UsageWindow } from '../api/usageTypes';

/** At or above this, a window shows the warning colour. */
export const WARN_AT = 80;

export type UsageTone = 'ok' | 'warn' | 'danger' | 'none';

/** '30%', '<1%', or '—' when there is no number. */
export function formatPercent(p: number | null | undefined): string {
  if (p == null || !Number.isFinite(p)) return '—';
  if (p > 0 && p < 1) return '<1%';
  return `${Math.round(p)}%`;
}

/** '2h 14m', '45m', '3d 5h', or 'now' for a time already passed. */
export function formatDuration(ms: number): string {
  if (!Number.isFinite(ms) || ms <= 0) return 'now';
  const mins = Math.max(1, Math.round(ms / 60_000));
  if (mins < 60) return `${mins}m`;
  const hours = Math.floor(mins / 60);
  if (hours < 24) {
    const m = mins % 60;
    return m ? `${hours}h ${m}m` : `${hours}h`;
  }
  const days = Math.floor(hours / 24);
  const h = hours % 24;
  return h ? `${days}d ${h}h` : `${days}d`;
}

/** 'resets in 2h 14m', 'resets now', or '' when the time is unknown. */
export function resetsIn(iso: string | null | undefined, now: number): string {
  const at = iso ? Date.parse(iso) : NaN;
  if (!Number.isFinite(at)) return '';
  return at <= now ? 'resets now' : `resets in ${formatDuration(at - now)}`;
}

/** The exact local time, for a hover title. */
export function exactTime(iso: string | null | undefined): string {
  const at = iso ? Date.parse(iso) : NaN;
  if (!Number.isFinite(at)) return '';
  return new Date(at).toLocaleString(undefined, {
    weekday: 'short',
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });
}

/** '14:02' today, 'Dec 27, 14:02' another day. */
export function clockTime(iso: string | null | undefined, now: number): string {
  const at = iso ? Date.parse(iso) : NaN;
  if (!Number.isFinite(at)) return '';
  const d = new Date(at);
  const time = d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
  if (d.toDateString() === new Date(now).toDateString()) return time;
  return `${d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' })}, ${time}`;
}

/** '$7.42', '¥110.00'; an unknown currency code is written after the number. */
export function formatMoney(amount: number | null | undefined, currency = 'USD'): string {
  if (amount == null || !Number.isFinite(amount)) return '—';
  try {
    return new Intl.NumberFormat('en-US', {
      style: 'currency',
      currency,
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    }).format(amount);
  } catch {
    return `${amount.toFixed(2)} ${currency}`;
  }
}

/** '18.4M tokens', '950 tokens'. */
export function formatTokens(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1).replace(/\.0$/, '')}M tokens`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1).replace(/\.0$/, '')}k tokens`;
  return `${n} tokens`;
}

export function windowTone(w: UsageWindow): UsageTone {
  if (w.locked) return 'danger';
  if (w.used_percent == null) return 'none';
  if (w.used_percent >= 100) return 'danger';
  if (w.used_percent >= WARN_AT) return 'warn';
  return 'ok';
}

/** The fullest window's percent; a locked window counts as full. */
export function peakUsed(p: UsageProvider): number | null {
  let peak: number | null = null;
  for (const w of p.windows) {
    const used = w.locked ? Math.max(100, w.used_percent ?? 0) : w.used_percent;
    if (used != null && (peak == null || used > peak)) peak = used;
  }
  if (p.locked) return Math.max(100, peak ?? 0);
  return peak;
}

/** The colour of the whole card: its fullest window's. */
export function providerTone(p: UsageProvider): UsageTone {
  if (p.state !== 'ok' && p.state !== 'stale') return 'none';
  const peak = peakUsed(p);
  if (peak == null) return 'none';
  if (peak >= 100) return 'danger';
  if (peak >= WARN_AT) return 'warn';
  return 'ok';
}

/** Connected accounts, or ones a Build or chat ran on, get a card of their
 *  own; the rest are listed together, collapsed. */
export function isShown(p: UsageProvider): boolean {
  return p.state !== 'not_connected' || p.in_use;
}

/**
 * Most-used first. Cards with a percentage come before ones with only a
 * balance or a message, which come before not-connected ones. Ties keep the
 * server's order, so the page does not reshuffle on every poll.
 */
export function sortProviders(list: UsageProvider[]): UsageProvider[] {
  const rank = (p: UsageProvider) => (p.state === 'not_connected' ? 2 : peakUsed(p) == null ? 1 : 0);
  return list
    .map((p, i) => ({ p, i }))
    .sort((a, b) => {
      const ra = rank(a.p);
      const rb = rank(b.p);
      if (ra !== rb) return ra - rb;
      if (ra === 0) {
        const diff = (peakUsed(b.p) ?? 0) - (peakUsed(a.p) ?? 0);
        if (diff !== 0) return diff;
      }
      return a.i - b.i;
    })
    .map(({ p }) => p);
}

const SOURCE_NAMES: Record<string, string> = {
  claude: 'Anthropic',
  anthropic_api: 'Anthropic',
  openrouter: 'OpenRouter',
  deepseek: 'DeepSeek',
  codex: 'OpenAI',
};

/** 'from Anthropic', 'from the last Codex run at 14:02', 'KubeCoder estimate'. */
export function sourceLine(p: UsageProvider, now: number): string {
  if (p.source === 'provider') return `from ${SOURCE_NAMES[p.provider] ?? p.label}`;
  if (p.source === 'last_run') {
    const at = clockTime(p.as_of, now);
    return at ? `from the last Codex run at ${at}` : 'from the last Codex run';
  }
  if (p.source === 'kubecoder') return 'KubeCoder estimate';
  return '';
}

/** The earliest reset among the windows that are full: when agents can run
 *  again. Null when no full window says. */
export function unlockAt(p: UsageProvider): string | null {
  let best: number | null = null;
  let iso: string | null = null;
  for (const w of p.windows) {
    if (!(w.locked || (w.used_percent ?? 0) >= 100) || !w.resets_at) continue;
    const at = Date.parse(w.resets_at);
    if (Number.isFinite(at) && (best == null || at < best)) {
      best = at;
      iso = w.resets_at;
    }
  }
  return iso;
}

/** 'Agents on this account will stop until it resets in 52m (Mon 14:02).' */
export function lockedLine(p: UsageProvider, now: number): string {
  const at = unlockAt(p);
  if (!at) return 'Agents on this account will stop until the limit resets.';
  return `Agents on this account will stop until ${exactTime(at)} (${resetsIn(at, now)}).`;
}

/** '$48.12 · 18.4M tokens in the last 7 days'. */
export function spendLine(s: OwnSpend): string {
  const parts = [s.usd != null ? formatMoney(s.usd) : '', s.tokens ? formatTokens(s.tokens) : '']
    .filter(Boolean)
    .join(' · ');
  return `${parts} in the last ${s.days} day${s.days === 1 ? '' : 's'}`;
}
