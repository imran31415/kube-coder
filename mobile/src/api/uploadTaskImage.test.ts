/**
 * uploadTaskImage tests: storage refusal (#556) and iOS upload resilience (#1110).
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

// The real config store pulls in React Native, which can't load under node.
vi.mock('react-native', () => ({ Platform: { OS: 'ios' } }));
vi.mock('../store/config', () => ({
  getConfig: () => ({ host: 'https://me.example.com', token: 't', mock: false }),
}));

import { ApiError, uploadTaskImage } from './client';

const MSG = 'Upload storage is full: raise files.uploadQuota in the chart values.';

describe('uploadTaskImage', () => {
  beforeEach(() => {
    vi.stubGlobal('fetch', vi.fn(async (url: string) =>
      String(url).startsWith('file:')
        ? { blob: async () => new Blob(['x'], { type: 'image/jpeg' }) }
        : {
            ok: false,
            status: 507,
            json: async () => ({ error: MSG, code: 'upload_quota_exceeded' }),
          },
    ));
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("throws the server's message and the 507 without retrying", async () => {
    const err = await uploadTaskImage('t1', { uri: 'file:///a.jpg', mimeType: 'image/jpeg' }).catch((e) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect(err.message).toBe(MSG);
    expect(err.status).toBe(507);
    // 1 local file fetch + 1 upload POST (no retry on 507)
    expect(vi.mocked(fetch)).toHaveBeenCalledTimes(2);
  });

  it('retries once on a transient network drop (stale iOS socket after picker)', async () => {
    let uploadAttempts = 0;
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      if (String(url).startsWith('file:')) {
        return { blob: async () => new Blob(['img-bytes'], { type: 'image/jpeg' }) };
      }
      uploadAttempts++;
      if (uploadAttempts === 1) {
        throw new TypeError('Network request failed');
      }
      return {
        ok: true,
        status: 201,
        json: async () => ({ absolute_path: '/home/dev/.claude-tasks/t1/attachments/pasted.jpg' }),
      };
    }));

    const path = await uploadTaskImage('t1', { uri: 'file:///a.jpg', mimeType: 'image/jpeg' });
    expect(path).toBe('/home/dev/.claude-tasks/t1/attachments/pasted.jpg');
    expect(uploadAttempts).toBe(2);
  });

  it('retries once on a transient 502 response', async () => {
    let uploadAttempts = 0;
    vi.stubGlobal('fetch', vi.fn(async (url: string) => {
      if (String(url).startsWith('file:')) {
        return { blob: async () => new Blob(['img-bytes'], { type: 'image/png' }) };
      }
      uploadAttempts++;
      if (uploadAttempts === 1) {
        return { ok: false, status: 502, json: async () => null };
      }
      return {
        ok: true,
        status: 201,
        json: async () => ({ absolute_path: '/home/dev/.claude-tasks/t1/attachments/pasted.png' }),
      };
    }));

    const path = await uploadTaskImage('t1', { uri: 'file:///a.png', mimeType: 'image/png' });
    expect(path).toBe('/home/dev/.claude-tasks/t1/attachments/pasted.png');
    expect(uploadAttempts).toBe(2);
  });

  it('rejects empty local blobs with ApiError before hitting the server', async () => {
    const fetchMock = vi.fn(async () => ({ blob: async () => new Blob([]) }));
    vi.stubGlobal('fetch', fetchMock);

    const err = await uploadTaskImage('t1', { uri: 'file:///empty.jpg' }).catch((e) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect(err.message).toMatch(/empty/i);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('wraps local file:// read failures in ApiError without retrying', async () => {
    const fetchMock = vi.fn(async () => {
      throw new TypeError('Network request failed');
    });
    vi.stubGlobal('fetch', fetchMock);

    const err = await uploadTaskImage('t1', { uri: 'file:///missing.jpg' }).catch((e) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect(err.message).toMatch(/Could not read image/);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('uses asset.file directly when available without fetching asset.uri', async () => {
    const fetchMock = vi.fn(async (_url: string, init?: RequestInit) => {
      const headers = init?.headers as Record<string, string>;
      expect(decodeURIComponent(headers['X-Filename'])).toMatch(/\.png$/);
      return {
        ok: true,
        status: 201,
        json: async () => ({ absolute_path: '/home/dev/.claude-tasks/t1/attachments/web.png' }),
      };
    });
    vi.stubGlobal('fetch', fetchMock);

    const file = new Blob(['png-bytes'], { type: 'image/png' });
    const path = await uploadTaskImage('t1', { uri: 'blob:http://localhost/1', file });
    expect(path).toBe('/home/dev/.claude-tasks/t1/attachments/web.png');
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });
});
