import { apiGet } from './client';

/**
 * GET /api/usage-limits (#1164): how much of each provider's limit is used,
 * and when it resets. The server's `usage_limits.py` is the one place that
 * knows how each provider answers; every client shows what it sends.
 */

/** `pending`: another request is reading this provider and there is no
 *  earlier answer yet; the next poll has one. */
export type UsageState = 'ok' | 'not_connected' | 'unsupported' | 'stale' | 'error' | 'pending';

/** Where the numbers came from: the provider itself, the last Codex run's
 *  record, or KubeCoder's own estimate. */
export type UsageSource = 'provider' | 'last_run' | 'kubecoder' | null;

export interface UsageWindow {
  /** '5-hour', 'Weekly', 'Key limit', … */
  name: string;
  /** 'all models', 'Opus', … */
  scope: string;
  /** Null when the provider sent nothing for this window. May exceed 100. */
  used_percent: number | null;
  /** ISO 8601, or null when unknown. */
  resets_at: string | null;
  window_minutes: number | null;
  /** The provider says agents on this account are stopped. */
  locked: boolean;
  /** Why there is no number, e.g. 'No active session'. */
  note: string;
}

export interface UsageBalance {
  label: string;
  /** `remaining`: amount left of limit. `used`: amount spent of limit. */
  kind: 'remaining' | 'used';
  amount: number | null;
  limit: number | null;
  currency: string;
}

export interface OwnSpend {
  /** KubeCoder's estimate in USD; null when nothing it measured has a price. */
  usd: number | null;
  tokens: number;
  days: number;
}

export interface UsageProvider {
  provider: string;
  label: string;
  state: UsageState;
  plan: string | null;
  checked_at: string | null;
  windows: UsageWindow[];
  balances: UsageBalance[];
  own_spend: OwnSpend | null;
  source: UsageSource;
  /** When `source` is `last_run`: when that run recorded the numbers. */
  as_of: string | null;
  message: string;
  locked: boolean;
  /** An assistant on this account ran a Build or chat recently. Never true
   *  for an account that is not connected. */
  in_use: boolean;
  console_url: string | null;
}

export interface UsageLimits {
  providers: UsageProvider[];
  checked_at: string | null;
  /** Seconds until a refresh would re-read any provider. */
  refresh_in: number;
  spend_days: number;
}

/** `refresh` re-reads providers whose answer is a minute old or more. */
export const getUsageLimits = (refresh = false) =>
  apiGet<UsageLimits>('/api/usage-limits', refresh ? { refresh: 1 } : undefined);
