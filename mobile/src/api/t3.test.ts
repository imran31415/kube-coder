/** Unit tests for T3 Code mobile integration (#1005). */
import { afterAll, afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const configState = {
  host: 'https://ws.example.com/',
  token: 'secret-token',
  mock: false,
};

vi.mock('react-native', () => ({ Platform: { OS: 'ios' } }));
vi.mock('../store/config', () => ({
  getConfig: () => configState,
}));

import { getWorkspaceMode, t3BrowserUrl, t3EmbedSource } from './client';
import { demoT3Html } from '../mock/demoApp';

describe('T3 Code client helpers', () => {
  beforeEach(() => {
    configState.host = 'https://ws.example.com/';
    configState.token = 'secret-token';
    configState.mock = false;
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  afterAll(() => {
    vi.unstubAllGlobals();
  });

  it('t3EmbedSource bootstraps /api/t3-proxy/ through /api/claude/apps/session with Bearer auth', () => {
    const src = t3EmbedSource();
    expect(src.uri).toBe('https://ws.example.com/api/claude/apps/session?next=%2Fapi%2Ft3-proxy%2F');
    expect(src.headers).toEqual({ Authorization: 'Bearer secret-token' });
  });

  it('t3BrowserUrl targets the /oauth/api/t3-proxy/ route', () => {
    expect(t3BrowserUrl()).toBe('https://ws.example.com/oauth/api/t3-proxy/');
  });

  it('getWorkspaceMode answers offline in demo mode with t3Enabled=true', async () => {
    configState.mock = true;
    const fetchSpy = vi.fn();
    vi.stubGlobal('fetch', fetchSpy);

    const mode = await getWorkspaceMode();
    expect(mode.t3Enabled).toBe(true);
    expect(mode.readOnly).toBe(false);
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it('getWorkspaceMode reads /api/mode in live mode', async () => {
    const payload = { t3Enabled: true, readOnly: false, authMode: 'oauth2' };
    const fetchSpy = vi.fn(async (_url: string) => ({
      ok: true,
      status: 200,
      headers: new Headers({ 'Content-Type': 'application/json' }),
      json: async () => payload,
      text: async () => JSON.stringify(payload),
    }));
    vi.stubGlobal('fetch', fetchSpy);

    const mode = await getWorkspaceMode();
    expect(mode).toEqual(payload);
    expect(fetchSpy).toHaveBeenCalledTimes(1);
    expect(String(fetchSpy.mock.calls[0][0])).toBe('https://ws.example.com/api/mode');
  });

  it('demoT3Html is self-contained with no external network URLs', () => {
    const html = demoT3Html();
    expect(html).toContain('T3 Code');
    expect(html).not.toMatch(/https?:\/\//i);
  });
});
