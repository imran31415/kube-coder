import { describe, expect, it, afterEach, vi } from 'vitest';
import {
  coerceMemoryTrace,
  getMemoryHistory,
  getMemoryRelations,
  getMemoryUsedBy,
  memoryHref,
  needsReview,
  resolveMemoryReview,
  unlinkRelation,
  upsertMemory,
  exportMemory,
  importMemory,
  type MemoryExport,
  type MemoryRecord,
} from './memory';

const realFetch = globalThis.fetch;
afterEach(() => {
  globalThis.fetch = realFetch;
});

/** Capture the URL + method the api layer hits, returning `body` as JSON. */
function capture(body: unknown) {
  const calls: { url: string; method: string; body?: string }[] = [];
  globalThis.fetch = vi.fn(async (u: string, init?: RequestInit) => {
    calls.push({ url: u, method: init?.method ?? 'GET', body: init?.body as string | undefined });
    return {
      ok: true,
      status: 200,
      statusText: '',
      headers: { get: (k: string) => (k.toLowerCase() === 'content-type' ? 'application/json' : null) },
      json: async () => body,
      text: async () => JSON.stringify(body),
    } as unknown as Response;
  }) as unknown as typeof fetch;
  return calls;
}

describe('memory lifecycle api (#134)', () => {
  it('getMemoryRelations hits the relations endpoint and unwraps the array', async () => {
    const calls = capture({
      relations: [
        { id: 1, kind: 'related-to', weight: 1, created_at: 0, direction: 'out', other_namespace: 'b', other_key: 'y' },
      ],
      count: 1,
    });
    const rels = await getMemoryRelations('a', 'x');
    expect(calls[0].url).toContain('/api/memory/a/x/relations');
    expect(calls[0].method).toBe('GET');
    expect(rels).toHaveLength(1);
    expect(rels[0].id).toBe(1);
  });

  it('getMemoryRelations tolerates a missing array (coerces to [])', async () => {
    capture({ count: 0 });
    expect(await getMemoryRelations('a', 'x')).toEqual([]);
  });

  it('unlinkRelation issues a DELETE to the relation id', async () => {
    const calls = capture({ deleted: 1 });
    await unlinkRelation('a', 'x', 42);
    expect(calls[0].method).toBe('DELETE');
    expect(calls[0].url).toContain('/api/memory/a/x/relations/42');
  });

  it('exportMemory GETs the export endpoint', async () => {
    const calls = capture({ version: 1, exported_at: 0, memories: [], relations: [] });
    const exp = await exportMemory();
    expect(calls[0].url).toContain('/api/memory/export');
    expect(exp.version).toBe(1);
  });

  it('importMemory POSTs payload + mode and unwraps result', async () => {
    const calls = capture({
      status: 'ok',
      result: { imported: 2, skipped: 0, failed: 0, relations_imported: 1, relations_failed: 0, errors: [] },
    });
    const payload: MemoryExport = { version: 1, exported_at: 0, memories: [{}, {}], relations: [{}] };
    const res = await importMemory(payload, 'skip');
    expect(calls[0].method).toBe('POST');
    expect(calls[0].url).toContain('/api/memory/_import');
    expect(JSON.parse(calls[0].body as string).mode).toBe('skip');
    expect(res.imported).toBe(2);
    expect(res.relations_imported).toBe(1);
  });

  it('importMemory defaults to merge mode', async () => {
    const calls = capture({ status: 'ok', result: { imported: 0, skipped: 0, failed: 0, relations_imported: 0, relations_failed: 0, errors: [] } });
    await importMemory({ version: 1, exported_at: 0, memories: [], relations: [] });
    expect(JSON.parse(calls[0].body as string).mode).toBe('merge');
  });
});

describe('memory access trace api (#955)', () => {
  it('getMemoryHistory reads the revisions the server sends', async () => {
    capture({ revisions: [{ version: 2, value: 'new', updated_at: 5 }], count: 1 });
    const r = await getMemoryHistory('user.t', 'k');
    expect(r.versions.map((v) => [v.version, v.value])).toEqual([[2, 'new']]);
  });

  it('getMemoryUsedBy unwraps by_ref and drops malformed entries', async () => {
    const calls = capture({ refs: [], count: 0, by_ref: [
      { ref_kind: 'task', ref_id: 'b-1', label: 'Fix login', linkable: true,
        via: 'recall', uses: { recall: 1 }, last_at: 1 },
      { ref_kind: 'task' },
    ] });
    const users = await getMemoryUsedBy('user.t', 'k');
    expect(calls[0].url).toContain('/api/memory/user.t/k/refs');
    expect(users.map((u) => u.label)).toEqual(['Fix login']);
  });

  it('coerceMemoryTrace keeps only well-formed memories', () => {
    expect(coerceMemoryTrace({ memories: [
      { namespace: 'a', key: 'b', via: 'recall', uses: {}, last_at: 1, deleted: false },
      { key: 'no-namespace', via: 'recall' },
      null,
    ] })).toEqual({ memories: [
      { namespace: 'a', key: 'b', via: 'recall', uses: {}, last_at: 1, deleted: false },
    ], total: 1 });
    expect(coerceMemoryTrace(undefined)).toEqual({ memories: [], total: 0 });
  });

  it('memoryHref links to one memory on the Memory tab', () => {
    expect(memoryHref('project.kc', 'a b')).toBe('/memory?namespace=project.kc&key=a%20b');
  });
});

describe('saving and settling a memory (#956)', () => {
  it('upsertMemory sends tags as one string and an absolute expiry, and unwraps the row', async () => {
    const calls = capture({ memory: { id: 4, namespace: 'user.t', key: 'k', value: 'v',
      review_verdict: null } });
    const before = Date.now() / 1000;
    const row = await upsertMemory({ namespace: 'user.t', key: 'k', value: 'v',
      tags: ['failure', 'ci'], expires_in_days: 2 });
    const body = JSON.parse(calls[0].body as string);
    expect(calls[0].method).toBe('POST');
    expect(body.tags).toBe('failure,ci');
    expect(body.expires_in_days).toBeUndefined();
    expect(body.expires_at).toBeGreaterThanOrEqual(before + 2 * 86400);
    expect(row.id).toBe(4);
    expect(row.review).toBeNull();
  });

  it('upsertMemory without tags or expiry sends an empty tag string and no expiry', async () => {
    const calls = capture({ memory: { id: 5 } });
    await upsertMemory({ namespace: 'user.t', key: 'k', value: 'v' });
    const body = JSON.parse(calls[0].body as string);
    expect(body.tags).toBe('');
    expect('expires_at' in body).toBe(false);
  });

  it('resolveMemoryReview posts the resolve action and returns the updated row', async () => {
    const calls = capture({ memory: { id: 7, namespace: 'p', key: 'k', confidence: 1 } });
    const row = await resolveMemoryReview('p', 'a b');
    expect(calls[0].url).toContain('/api/memory/p/a%20b/review');
    expect(JSON.parse(calls[0].body as string)).toEqual({ action: 'resolve' });
    expect(row.confidence).toBe(1);
  });

  it('needsReview: flagged, or naming missing files', () => {
    const base = { review: null, stale_refs: [] } as unknown as MemoryRecord;
    expect(needsReview(base)).toBe(false);
    expect(needsReview({ ...base, stale_refs: ['/home/dev/x'] })).toBe(true);
    expect(needsReview({ ...base, review: { verdict: 'stale', note: '', at: null, by: '' } }))
      .toBe(true);
  });
});
