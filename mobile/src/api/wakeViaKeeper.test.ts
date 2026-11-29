/**
 * The app's half of the wake path (#926).
 *
 * keeper/bearer_test.go `TestAppWakeEndToEnd` replays the request this file
 * pins — POST, no body, Accept JSON, the bearer — through the keeper's real
 * handlers, and charts/workspace/tests/keeper_app_wake_route_test.py follows
 * it through the rendered ingress. If what the app sends changes, change those
 * two with it.
 *
 * The second half is what comes after a wake that worked: the away error a
 * screen showed must be recognisable, so the screen can drop it when the
 * workspace is back instead of leaving "Your workspace is asleep." up.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';

// The real config store pulls in React Native, which can't load under node.
vi.mock('react-native', () => ({ Platform: { OS: 'ios' } }));
vi.mock('../store/config', () => ({
  getConfig: () => ({ host: 'https://me.example.com', token: 'tok-app', mock: false }),
}));

import { ApiError, getHealth, wakeViaKeeper } from './client';
import { getWorkspaceState, reportAwake, setReach } from '../store/workspaceState';
import { isDownMessage } from '../util/workspaceReach';

function reply(status: number, body: unknown, contentType = 'application/json') {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: '',
    type: 'basic',
    headers: { get: (h: string) => (h.toLowerCase() === 'content-type' ? contentType : null) },
    json: async () => body,
    text: async () => String(body),
  };
}

function stubFetch(res: ReturnType<typeof reply>) {
  const fetch = vi.fn(async (_url: string, _init: RequestInit) => res);
  vi.stubGlobal('fetch', fetch);
  return fetch;
}

afterEach(() => {
  vi.unstubAllGlobals();
  reportAwake();
});

describe('wakeViaKeeper', () => {
  it('sends the bearer POST the keeper and the bearer ingress expect', async () => {
    const fetch = stubFetch(reply(200, { state: 'starting', woken: true, reason: 'app' }));
    await expect(wakeViaKeeper()).resolves.toBe(true);
    expect(fetch).toHaveBeenCalledTimes(1);
    const [url, init] = fetch.mock.calls[0];
    // The bare path: keeper-ingress-api.yaml routes exactly this, unrewritten.
    expect(url).toBe('https://me.example.com/api/keeper/wake');
    expect(init.method).toBe('POST');
    expect(init.body).toBeUndefined();
    expect(init.headers).toEqual({ Accept: 'application/json', Authorization: 'Bearer tok-app' });
    expect(init.redirect).toBe('manual');
  });

  it('a keeper answer says nothing about the pod, so the app is not marked awake', async () => {
    setReach('waking');
    stubFetch(reply(200, { state: 'starting' }));
    await wakeViaKeeper();
    expect(getWorkspaceState().reach).toBe('waking');
  });

  it("shows the keeper's refusal verbatim", async () => {
    const msg = "This app isn't allowed to wake this workspace. Reconnect it in Settings to refresh its access.";
    stubFetch(reply(403, { error: msg }));
    const err = await wakeViaKeeper().catch((e) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect(err.message).toBe(msg);
    expect(err.status).toBe(403);
  });

  it.each([
    ['server.py without the route', reply(404, { error: 'Not found' })],
    ['a method the route does not take', reply(405, { error: 'method not allowed' })],
    ["the bare ingress's own 503", reply(503, '<html>503</html>', 'text/html')],
  ])('reads %s as "no keeper here"', async (_name, res) => {
    stubFetch(res);
    await expect(wakeViaKeeper()).resolves.toBe(false);
  });
});

describe('after a wake', () => {
  it("throws an away error that screens can recognise and drop once it's back", async () => {
    stubFetch(reply(503, { code: 'workspace_sleeping', error: 'Your workspace is asleep.' }));
    const err = await getHealth().catch((e) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect(isDownMessage(err.message)).toBe(true);
  });

  it('the first answer from the workspace itself ends the wake', async () => {
    setReach('waking');
    stubFetch(reply(200, { status: 'healthy', services: {} }));
    await getHealth();
    expect(getWorkspaceState().reach).toBe('awake');
  });
});
