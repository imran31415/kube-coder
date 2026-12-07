import { describe, expect, it } from 'vitest';
import type { AppEntry } from '../api/types';
import { mockApps } from '../mock/mockData';
import { appSection, groupApps, isOpenable, kindReason } from './appSections';

const row = (over: Partial<AppEntry>): AppEntry => ({
  port: 3000,
  name: '',
  pinned: false,
  status: 'running',
  strip_prefix: false,
  addr: '127.0.0.1',
  ...over,
});

describe('appSection / isOpenable (#998)', () => {
  it("puts an agent's port in the internals and never offers to open it", () => {
    const agent = row({ port: 41873, kind: 'agent', owner: { pid: 1, comm: 'claude' } });
    expect(appSection(agent)).toBe('internal');
    expect(isOpenable(agent)).toBe(false);
  });

  it('opens a running web row and a running pinned row', () => {
    expect(isOpenable(row({ kind: 'web' }))).toBe(true);
    // A pin wins over whatever the probe found.
    const pinnedTcp = row({ name: 'grpc-ui', pinned: true, kind: 'tcp' });
    expect(appSection(pinnedTcp)).toBe('web');
    expect(isOpenable(pinnedTcp)).toBe(true);
    const pinnedAgent = row({ pinned: true, kind: 'agent' });
    expect(appSection(pinnedAgent)).toBe('web');
  });

  it('keeps a stopped pin in web apps but not openable, as before', () => {
    const stopped = row({ name: 'admin-ui', pinned: true, status: 'stopped', kind: null });
    expect(appSection(stopped)).toBe('web');
    expect(isOpenable(stopped)).toBe(false);
  });

  it('puts http and tcp rows under other services, not openable', () => {
    for (const kind of ['http', 'tcp'] as const) {
      const r = row({ kind });
      expect(appSection(r)).toBe('other');
      expect(isOpenable(r)).toBe(false);
    }
  });

  it('treats a row from an older server (no kind) exactly as today', () => {
    const legacy = row({ port: 8080 });
    expect('kind' in legacy).toBe(false);
    expect(appSection(legacy)).toBe('web');
    expect(isOpenable(legacy)).toBe(true);
    expect(isOpenable(row({ status: 'stopped', pinned: true }))).toBe(false);
    expect(isOpenable(row({ status: 'blocked', pinned: true }))).toBe(false);
  });
});

describe('groupApps', () => {
  it('orders web apps running-first then by port, others by port', () => {
    const g = groupApps([
      row({ port: 5173, pinned: true, status: 'stopped' }),
      row({ port: 8080 }),
      row({ port: 3000, kind: 'web' }),
      row({ port: 8000, kind: 'http' }),
      row({ port: 5432, kind: 'tcp' }),
      row({ port: 50000, kind: 'agent' }),
      row({ port: 41000, kind: 'agent' }),
    ]);
    expect(g.web.map((a) => a.port)).toEqual([3000, 8080, 5173]);
    expect(g.other.map((a) => a.port)).toEqual([5432, 8000]);
    expect(g.internal.map((a) => a.port)).toEqual([41000, 50000]);
  });

  it('does not mutate its input', () => {
    const input = [row({ port: 9000 }), row({ port: 1000 })];
    groupApps(input);
    expect(input.map((a) => a.port)).toEqual([9000, 1000]);
  });

  it('leaves Web apps empty when only internals are listening', () => {
    const g = groupApps([row({ kind: 'agent' })]);
    expect(g.web).toEqual([]);
    expect(g.internal).toHaveLength(1);
  });
});

describe('kindReason', () => {
  it('says why each kind is or is not a web app', () => {
    expect(kindReason('web')).toMatch(/web page/);
    expect(kindReason('http')).toMatch(/no page/);
    expect(kindReason('tcp')).toBe('not HTTP');
    expect(kindReason('agent')).toMatch(/agent/);
    expect(kindReason(undefined)).toBe('');
    expect(kindReason(null)).toBe('');
  });
});

describe('demo apps', () => {
  it('cover every section, with the storefront still openable', () => {
    const g = groupApps(mockApps);
    expect(g.web.length).toBeGreaterThan(0);
    expect(g.other.length).toBeGreaterThan(0);
    expect(g.internal.length).toBeGreaterThan(0);
    const kinds = new Set(mockApps.map((a) => a.kind));
    for (const k of ['web', 'http', 'tcp', 'agent']) expect(kinds.has(k as never)).toBe(true);
    const store = mockApps.find((a) => a.name === 'storefront');
    expect(store && isOpenable(store)).toBe(true);
  });
});
