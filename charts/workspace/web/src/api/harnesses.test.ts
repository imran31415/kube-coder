import { afterEach, describe, expect, it, vi } from 'vitest';
import { installHarness, listHarnesses } from './harnesses';

describe('harnesses API (#1039)', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('listHarnesses hits GET /api/harnesses and unwraps the array', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      headers: new Headers({ 'content-type': 'application/json' }),
      json: async () => ({
        harnesses: [{ id: 'codex', title: 'Codex', state: 'available', pinned_version: '0.177.4' }],
      }),
    });
    vi.stubGlobal('fetch', fetchMock);

    const rows = await listHarnesses();
    expect(rows).toHaveLength(1);
    expect(rows[0].id).toBe('codex');
    expect(String(fetchMock.mock.calls[0][0])).toContain('/api/harnesses');
  });

  it('installHarness posts to /api/harnesses/:id/install', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 202,
      headers: new Headers({ 'content-type': 'application/json' }),
      json: async () => ({
        ok: true,
        harness: { id: 'dsh', title: 'DeepSeek Harness', state: 'installing', installing: true },
      }),
    });
    vi.stubGlobal('fetch', fetchMock);

    const res = await installHarness('dsh');
    expect(res.ok).toBe(true);
    expect(res.harness.state).toBe('installing');
    const [url, init] = fetchMock.mock.calls[0];
    expect(String(url)).toContain('/api/harnesses/dsh/install');
    expect((init as RequestInit).method).toBe('POST');
  });
});
