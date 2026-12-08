import { apiGet, apiPost, apiDelete } from './client';
import { coerceMemoryRecord, coerceMemoryRecordList, safeArray } from './shape';

export type MemoryKind = 'semantic' | 'episodic' | 'procedural' | string;

export interface MemoryRecord {
  id: number;
  namespace: string;
  key: string;
  // Optional — server occasionally returns rows with missing `value` or
  // `tags_list` (e.g. soft-deleted records, history snapshots without tags).
  // Treating them as optional prevents `.length`/`.slice` crashes in render.
  value?: string;
  kind: MemoryKind;
  tags?: string;
  tags_list?: string[];
  importance: number;
  confidence: number;
  source: string | null;
  created_at: number;
  updated_at: number;
  last_accessed_at: number | null;
  access_count: number;
  version: number;
  expires_at: number | null;
  deleted_at: number | null;
  /** An agent's open "stale" or "wrong" report (#956); null when none. */
  review: MemoryReview | null;
  /** Files the value names that no longer exist (#956); [] when none. */
  stale_refs: string[];
}

/** An agent reported a memory stale or wrong (#956). It ranks lower until
 *  a person confirms it ("Looks right") or it is rewritten. */
export interface MemoryReview {
  verdict: 'stale' | 'wrong';
  /** The agent's one-line reason; '' when it gave none. */
  note: string;
  at: number | null;
  /** '<ref_kind>:<ref_id>' of the Build or chat that reported it. */
  by: string;
}

/** Whether a memory belongs under "Needs review": flagged by an agent, or
 *  naming files that are gone. */
export const needsReview = (m: MemoryRecord) =>
  m.review != null || (m.stale_refs?.length ?? 0) > 0;

export interface MemoryListQuery {
  namespaces?: string;       // comma-separated glob list, e.g. "user.*,project.*"
  kinds?: string;            // comma-separated kind list
  tags?: string;             // comma-separated AND-filter
  search?: string;           // free-text against value
  limit?: number;
  offset?: number;
  /** Only memories an agent flagged (#956), however old. */
  needs_review?: 1;
}

interface ListResponse {
  memories: MemoryRecord[];
  count: number;
}

export const listMemories = (q: MemoryListQuery = {}) =>
  apiGet<ListResponse>('/api/memory', q as Record<string, string | number | undefined>)
    .then((r) => ({ ...r, memories: coerceMemoryRecordList(r.memories) }));

export const getMemory = (ns: string, key: string) =>
  // Server wraps single-record responses as {memory: row}, matching the
  // {memories: [...]} / {versions: [...]} convention of list endpoints.
  // Unwrap here so callers get a flat MemoryRecord.
  apiGet<{ memory: MemoryRecord }>(`/api/memory/${encodeURIComponent(ns)}/${encodeURIComponent(key)}`)
    .then((r) => coerceMemoryRecord(r.memory));

export const getMemoryHistory = (ns: string, key: string) =>
  // The server sends `revisions`; reading `versions` left History empty.
  apiGet<{ revisions: MemoryRecord[] }>(
    `/api/memory/${encodeURIComponent(ns)}/${encodeURIComponent(key)}/history`,
  ).then((r) => ({ versions: coerceMemoryRecordList(r.revisions) }));

export const getMemoryNeighbors = (ns: string, key: string, depth = 1) =>
  apiGet<{ nodes: MemoryRecord[]; edges: { from_id: number; to_id: number; kind: string; weight: number }[] }>(
    `/api/memory/${encodeURIComponent(ns)}/${encodeURIComponent(key)}/neighbors`,
    { depth },
  ).then((r) => ({
    nodes: coerceMemoryRecordList(r.nodes),
    edges: safeArray(r.edges),
  }));

// ── Access trace (#955) ─────────────────────────────────────────────────────

/** How a memory was used: handed over at the start, looked up by name,
 *  saved, rated by an agent (#956), listed in search results, opened in the
 *  dashboard, or `read` (recorded before the way was tracked). The server
 *  decides; never derive. */
export type MemoryVia =
  'inject' | 'recall' | 'write' | 'feedback' | 'search_hit' | 'view' | 'read';

interface MemoryUses {
  /** The main way it was used, the one to list it under. */
  via: MemoryVia;
  /** Every way it was used, with how many times. */
  uses: Partial<Record<MemoryVia, number>>;
  last_at: number;
}

/** One memory a Build or chat used. */
export interface UsedMemory extends MemoryUses {
  namespace: string;
  key: string;
  deleted: boolean;
}

/** One Build, chat or client that used a memory. */
export interface MemoryUser extends MemoryUses {
  ref_kind: string;
  ref_id: string;
  label: string;
  /** A Build or chat that still exists, so the page can link to it. */
  linkable: boolean;
}

export interface MemoryTrace {
  memories: UsedMemory[];
  total: number;
}

/** In-app path that opens one memory on the Memory tab. */
export const memoryHref = (ns: string, key: string) =>
  `/memory?namespace=${encodeURIComponent(ns)}&key=${encodeURIComponent(key)}`;

/** Keep only well-formed entries, so a bad row can't break a render. */
export function coerceMemoryTrace(raw: unknown): MemoryTrace {
  const r = (raw && typeof raw === 'object') ? raw as { memories?: unknown } : {};
  const memories = safeArray(r.memories as UsedMemory[] | undefined).filter(
    (m) => m && typeof m.namespace === 'string' && typeof m.key === 'string'
      && typeof m.via === 'string',
  );
  return { memories, total: memories.length };
}

export const getMemoryUsedBy = (ns: string, key: string) =>
  apiGet<{ by_ref?: MemoryUser[] }>(
    `/api/memory/${encodeURIComponent(ns)}/${encodeURIComponent(key)}/refs`,
  ).then((r) => safeArray(r.by_ref).filter(
    (u) => u && typeof u.label === 'string' && typeof u.via === 'string',
  ));

export interface MemoryUpsertInput {
  namespace: string;
  key: string;
  value: string;
  kind?: MemoryKind;
  importance?: number;
  tags?: string[];
  expires_in_days?: number;
}

/** Save a memory. The server takes tags as one comma-separated string and
 *  an absolute `expires_at`, and answers {memory: row}. Sending the tag
 *  array failed every save that had tags ("tags must be a string"). */
export const upsertMemory = ({ tags, expires_in_days, ...rest }: MemoryUpsertInput) =>
  apiPost<{ memory: unknown }>('/api/memory', {
    ...rest,
    tags: (tags ?? []).join(','),
    ...(typeof expires_in_days === 'number'
      ? { expires_at: Date.now() / 1000 + expires_in_days * 86400 }
      : {}),
  }).then((r) => coerceMemoryRecord(r.memory));

/** "Looks right": clear an agent's stale/wrong flag and restore full trust
 *  (#956). Answers the updated memory. */
export const resolveMemoryReview = (ns: string, key: string) =>
  apiPost<{ memory: unknown }>(
    `/api/memory/${encodeURIComponent(ns)}/${encodeURIComponent(key)}/review`,
    { action: 'resolve' },
  ).then((r) => coerceMemoryRecord(r.memory));

export const deleteMemory = (ns: string, key: string) =>
  apiDelete<{ ok: true }>(`/api/memory/${encodeURIComponent(ns)}/${encodeURIComponent(key)}`);

// ── Relations (graph edges) — #134 ──────────────────────────────────────────

export interface MemoryRelation {
  id: number;
  kind: string;
  weight: number;
  created_at: number;
  // 'out' = this memory is the relation's source (and so removable from here);
  // 'in'  = this memory is the target (remove it from the other endpoint).
  direction: 'out' | 'in';
  other_namespace: string;
  other_key: string;
  /** The other memory is deleted. Only `supersedes` edges keep showing one
   *  (#956): the memory a newer one replaced is deleted by design. */
  other_deleted?: boolean;
}

export const getMemoryRelations = (ns: string, key: string) =>
  apiGet<{ relations: MemoryRelation[]; count: number }>(
    `/api/memory/${encodeURIComponent(ns)}/${encodeURIComponent(key)}/relations`,
  ).then((r) => safeArray(r.relations) as MemoryRelation[]);

export const unlinkRelation = (ns: string, key: string, relationId: number) =>
  apiDelete<{ deleted: number }>(
    `/api/memory/${encodeURIComponent(ns)}/${encodeURIComponent(key)}/relations/${relationId}`,
  );

// ── Export / import (backup + portability) — #134 ───────────────────────────

export interface MemoryExport {
  version: number;
  exported_at: number;
  memories: unknown[];
  relations: unknown[];
}

export type MemoryImportMode = 'merge' | 'skip';

export interface MemoryImportResult {
  imported: number;
  skipped: number;
  failed: number;
  relations_imported: number;
  relations_failed: number;
  errors: string[];
}

export const exportMemory = () => apiGet<MemoryExport>('/api/memory/export');

export const importMemory = (payload: MemoryExport, mode: MemoryImportMode = 'merge') =>
  apiPost<{ status: string; result: MemoryImportResult }>('/api/memory/_import', {
    ...payload,
    mode,
  }).then((r) => r.result);

export interface MemoryStats {
  total: number;
  by_namespace: Record<string, number>;
  by_kind: Record<string, number>;
  health?: Record<string, unknown>;
}

export const memoryStats = () => apiGet<MemoryStats>('/api/memory/stats');
