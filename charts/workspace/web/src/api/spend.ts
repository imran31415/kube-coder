/**
 * Workspace Agent Spend attribution API (#573, Phase 3).
 *
 * Reads GET /api/spend for per-project, per-task/thread, per-assistant, and
 * per-day token & estimated-cost breakdowns (including the explicit
 * `unattributed` project bucket).
 */
import { apiGet } from './client';
import type { TokenClassCounts, TokenCostBlock, TokenCoverage } from './metrics';

export interface SpendBucketCoverage {
  measured: number;
  not_instrumented: number;
  no_session_id: number;
}

export interface SpendProjectEntry {
  project_id: string;
  project_name: string;
  is_unattributed: boolean;
  threads: number;
  builds: number;
  tokens: TokenClassCounts;
  cost: TokenCostBlock;
  coverage: SpendBucketCoverage;
}

export interface SpendAssistantEntry {
  assistant: string;
  instrumented_builds: boolean;
  instrumented_threads: boolean;
  threads: number;
  builds: number;
  tokens: TokenClassCounts;
  cost: TokenCostBlock;
  coverage: SpendBucketCoverage;
}

export interface SpendDayEntry {
  day: string;
  threads: number;
  builds: number;
  tokens: TokenClassCounts;
  cost: TokenCostBlock;
  coverage: SpendBucketCoverage;
}

export interface SpendItemEntry {
  kind: 'thread' | 'build';
  id: string;
  title: string;
  project_id: string;
  project_name: string;
  is_unattributed: boolean;
  assistant: string;
  coverage: 'measured' | 'not_instrumented' | 'no_session_id';
  day: string;
  timestamp: number | null;
  tokens: TokenClassCounts;
  cost: TokenCostBlock;
}

export interface SpendAttributionResponse {
  is_estimate: true;
  currency: 'USD';
  prices_as_of: string;
  pricing_source: 'values' | 'default';
  filters: {
    days: number | null;
    project_id: string | null;
    assistant: string | null;
  };
  totals: {
    threads: number;
    builds: number;
    tokens: TokenClassCounts;
    cost: TokenCostBlock;
    coverage: TokenCoverage;
  };
  by_project: SpendProjectEntry[];
  by_assistant: SpendAssistantEntry[];
  by_day: SpendDayEntry[];
  items: SpendItemEntry[];
  items_total: number;
}

export interface SpendQuery {
  days?: number;
  project_id?: string;
  assistant?: string;
  limit?: number;
}

export async function getSpendAttribution(query: SpendQuery = {}): Promise<SpendAttributionResponse> {
  const q: Record<string, string | number> = {};
  if (query.days != null && query.days > 0) q.days = query.days;
  if (query.project_id) q.project_id = query.project_id;
  if (query.assistant) q.assistant = query.assistant;
  if (query.limit != null && query.limit > 0) q.limit = query.limit;
  return apiGet<SpendAttributionResponse>('/api/spend', q);
}
