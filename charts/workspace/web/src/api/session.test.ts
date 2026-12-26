import { describe, it, expect, afterEach, beforeEach, vi } from 'vitest';
import { checkSession, _resetAuthRedirectForTest } from './client';

const realFetch = globalThis.fetch;
let hrefSet: string[] = [];

function respond(init: { status?: number; type?: ResponseType }) {
  const status = init.status ?? 200;
  return vi.fn(async () => ({
    ok: status >= 200 && status < 300,
    status,
    type: init.type ?? 'basic',
  })) as unknown as typeof fetch;
}

beforeEach(() => {
  (window as { __KC_AUTH_PREFIX__?: string }).__KC_AUTH_PREFIX__ = '/oauth';
  _resetAuthRedirectForTest();
  hrefSet = [];
  // Capture the sign-in redirect instead of letting happy-dom navigate.
  const loc = window.location;
  vi.spyOn(window, 'location', 'get').mockReturnValue(
    new Proxy(loc, {
      set(_t, prop, value) {
        if (prop === 'href') hrefSet.push(String(value));
        return true;
      },
      get(t, prop) {
        const v = Reflect.get(t, prop, t);
        return typeof v === 'function' ? v.bind(t) : v;
      },
    }),
  );
});

afterEach(() => {
  globalThis.fetch = realFetch;
  vi.restoreAllMocks();
  delete (window as { __KC_AUTH_PREFIX__?: string }).__KC_AUTH_PREFIX__;
});

describe('checkSession (#1141)', () => {
  it('probes /oauth/api/mode without following redirects', async () => {
    const f = respond({ status: 200 });
    globalThis.fetch = f;
    expect(await checkSession()).toBe('ok');
    const [url, init] = (f as unknown as ReturnType<typeof vi.fn>).mock.calls[0];
    expect(url).toBe('/oauth/api/mode');
    expect((init as RequestInit).redirect).toBe('manual');
    expect(hrefSet).toEqual([]);
  });

  it('an oauth2-proxy redirect means expired and sends the tab to sign in', async () => {
    globalThis.fetch = respond({ status: 0, type: 'opaqueredirect' });
    expect(await checkSession()).toBe('expired');
    expect(hrefSet).toHaveLength(1);
    expect(hrefSet[0]).toMatch(/^\/oauth2\/start\?rd=/);
  });

  it('a 401 under /oauth means expired', async () => {
    globalThis.fetch = respond({ status: 401 });
    expect(await checkSession()).toBe('expired');
    expect(hrefSet).toHaveLength(1);
  });

  it('a network failure is offline, not expired', async () => {
    globalThis.fetch = vi.fn(async () => {
      throw new TypeError('Failed to fetch');
    }) as unknown as typeof fetch;
    expect(await checkSession()).toBe('offline');
    expect(hrefSet).toEqual([]);
  });

  it('a 502/503 while the pod restarts is unavailable, not expired', async () => {
    globalThis.fetch = respond({ status: 503 });
    expect(await checkSession()).toBe('unavailable');
    expect(hrefSet).toEqual([]);
  });

  it('skips the request when the browser says it is offline', async () => {
    const f = respond({ status: 200 });
    globalThis.fetch = f;
    vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false);
    expect(await checkSession()).toBe('offline');
    expect(f).not.toHaveBeenCalled();
  });

  it('shares one request between concurrent callers', async () => {
    const f = respond({ status: 200 });
    globalThis.fetch = f;
    const [a, b] = await Promise.all([checkSession(), checkSession()]);
    expect([a, b]).toEqual(['ok', 'ok']);
    expect(f).toHaveBeenCalledTimes(1);
  });
});

describe('api() while the browser is offline (#1141)', () => {
  it('a fetch failure while offline is not treated as an expired session', async () => {
    const { api } = await import('./client');
    globalThis.fetch = vi.fn(async () => {
      throw new TypeError('Failed to fetch');
    }) as unknown as typeof fetch;
    vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false);
    await expect(api('/api/claude/tasks')).rejects.toThrow('Failed to fetch');
    expect(hrefSet).toEqual([]);
  });

  it('a fetch failure while online still sends the tab to sign in', async () => {
    const { api } = await import('./client');
    globalThis.fetch = vi.fn(async () => {
      throw new TypeError('Failed to fetch');
    }) as unknown as typeof fetch;
    await expect(api('/api/claude/tasks')).rejects.toThrow('Session expired');
    expect(hrefSet).toHaveLength(1);
  });
});
